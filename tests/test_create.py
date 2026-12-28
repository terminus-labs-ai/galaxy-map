from tests.unit.test_filter_hide import drive
import curses
import json
import os
from unittest.mock import patch
from fixtures import Fixture
from test_sidebar_keys import Screen
from gmap import sessions, sidebar, tracker


class Creation(Fixture):
    def setUp(self):
        super().setUp()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)
        drive(self.bar, "a")  # Legacy scenarios exercise the complete work list.

    def run_keys(self, *keys):
        screen = Screen(keys)
        screen.get_wch = screen.getch
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"):
            self.bar.run(screen)
        return screen.frames

    def calls(self):
        return [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]

    def created(self):
        return [r for r in json.loads((self.root / "data.json").read_text())["records"]
                if r["id"].startswith("new-")]

    def writes(self):
        return [c for c in self.calls() if "create" in c or "update" in c]

    def test_title_edit_create_exact_durable_write_and_native_launch(self):
        frames = self.run_keys("n", 10, "+", *"quick café!", curses.KEY_BACKSPACE, 10, "x", "q")
        self.assertTrue(any("Title: quick café" in line for line in frames[15]))
        self.assertTrue(any("harness" in frame[0] for frame in frames))
        record, = self.created()
        self.assertEqual(record["title"], "quick café")
        self.assertEqual(record["issue_type"], "task")
        self.assertNotIn("assignee", record)
        self.assertEqual(record["status"], "open")
        self.assertEqual(record["labels"], ["project:a", "gmap:show", "gmap:session"])
        self.assertEqual(self.writes(), [["--sandbox", "--db", str(self.root / ".beads"),
                                         "--json", "create", "quick café", "--id", "a-1",
                                         "-t", "task",
                                         "-l", "project:a,gmap:show,gmap:session"]])
        self.assertEqual(self.bar.selected()["record"]["id"], record["id"])
        self.assertIn(record["id"], [r["id"] for r in tracker.selected(self.root)])
        session = sessions.inspect(self.root, record["id"])
        self.assertIn(str(self.root / "a"), self.wait_output(session, "NATIVE").replace("\n", ""))  # Long paths wrap.

    def test_empty_cancel_and_whitespace_return_to_records_without_write(self):
        for keys in ((10,), ("x", 27), (127, 8, curses.KEY_BACKSPACE, 10), (" ", 10)):
            with self.subTest(keys=keys):
                self.bar.picker = None
                frames = self.run_keys("n", 10, "+", *keys, "q")
                self.assertEqual(self.bar.picker["step"], "record")
                self.assertIn("record", frames[-1][0])
                self.assertEqual(self.created(), [])
                self.assertEqual(self.writes(), [])

    def test_create_failure_shows_error_and_never_launches(self):
        self.data["fail_create"] = True
        self.save()
        with patch("gmap.sidebar.sessions.launch") as launch:
            frames = self.run_keys("n", 10, "+", *"failed", 10, 27, "q")
        launch.assert_not_called()
        self.assertTrue(any("tracker: live write failed: fixture tracker rejected" in line
                            for frame in frames for line in frame))
        self.assertEqual(self.created(), [])
        self.assertIsNone(sessions.inspect(self.root, "new-1"))

    def test_launch_failure_retains_record_and_plain_retry_creates_nothing(self):
        with patch("gmap.sessions.shutil.which", return_value=None):
            frames = self.run_keys("n", 10, "+", *"retry", 10, "c", "q")
        self.assertTrue(any("native harness unavailable" in line for line in frames[-1]))
        record, = self.created()
        self.assertEqual(self.bar.selected()["record"]["id"], record["id"])
        self.assertIsNone(sessions.inspect(self.root, record["id"]))
        writes = self.writes()
        self.run_keys("x", "q")
        self.wait_output(sessions.inspect(self.root, record["id"]), "NATIVE")
        self.assertEqual(self.writes(), writes)
        self.assertEqual(len(self.created()), 1)

    def test_list_response_and_harness_back_preserve_created_record(self):
        self.data["create_list"] = True
        self.save()
        self.run_keys("n", 10, "+", *"back", 10, 27, 27, 27, "r", "q")
        record, = self.created()
        self.assertIn(record["id"], [r["record"]["id"] for r in self.bar.rows if r["record"]])
        self.assertIsNone(sessions.inspect(self.root, record["id"]))
        self.assertEqual(len(self.writes()), 1)

    def test_create_is_rooted_strips_overrides_and_rejects_foreign_context(self):
        real_run = tracker.subprocess.run
        observed = []
        def run(*args, **kwargs):
            observed.append(kwargs)
            return real_run(*args, **kwargs)
        with patch.dict(os.environ, {"BEADS_DB": "/foreign", "BD_TEST": "foreign"}), \
                patch("gmap.tracker.subprocess.run", side_effect=run):
            tracker.create(self.root, "rooted", "project:a")
        self.assertTrue(all(not any(k.startswith(("BD_", "BEADS_")) for k in c["env"])
                            for c in observed))
        self.assertTrue(all(c["cwd"] == self.root and c["timeout"] == 30 for c in observed))
        self.data = json.loads((self.root / "data.json").read_text())
        self.data["context"] = "/foreign/.beads"
        self.save()
        with self.assertRaisesRegex(ValueError, "effective database"):
            tracker.create(self.root, "foreign", "project:a")
        self.assertEqual(len(self.writes()), 1)

    def test_create_response_validation_matches_selected_record_contract(self):
        good = dict(id="new-1", title="title", status="open", labels=["gmap:show"])
        for response in (good, [good]):
            with patch("gmap.tracker.verify"), patch("gmap.tracker.invoke", return_value=response):
                self.assertEqual(tracker.create(self.root, "title", "project:a"), good)
        for response in ([], [good, good], None, dict(good, id=""),
                         dict(good, title=7), dict(good, status=""), dict(good, labels=[3])):
            with self.subTest(response=response), patch("gmap.tracker.verify"), \
                    patch("gmap.tracker.invoke", return_value=response):
                with self.assertRaises(ValueError):
                    tracker.create(self.root, "title", "project:a")
