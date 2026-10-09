"""H2-H4 hide contract through rooted tracker and Sidebar.run."""
import copy
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))
from fixtures import Fixture
from tests.unit.test_row_format import Screen, line
from gmap import sessions, sidebar, tracker


def drive(bar, *keys):
    screen = Screen([*keys, "q"], height=30)
    with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
            patch("gmap.sidebar.curses.curs_set"):
        bar.run(screen)
    return ["\n".join(line(frame, y) for y in range(screen.height))
            for frame in screen.frames]


class HideRow(Fixture):
    def setUp(self):
        super().setUp()
        bd = self.bin / "bd"
        source = bd.read_text().replace("import json, pathlib, sys",
                                       "import json, os, pathlib, sys")
        source = source.replace('root = pathlib.Path.cwd()', '''
if any(k.startswith(("BD_", "BEADS_")) for k in os.environ):
    print("tracker overrides leaked", file=sys.stderr)
    sys.exit(9)
root = pathlib.Path.cwd()''')
        source = source.replace('label = sys.argv[sys.argv.index("--add-label") + 1]',
                                '''if "--remove-label" in sys.argv:
        record["labels"].remove(sys.argv[sys.argv.index("--remove-label") + 1])
        (root / "data.json").write_text(json.dumps(data))
        print(json.dumps(record))
        sys.exit(0)
    label = sys.argv[sys.argv.index("--add-label") + 1]''')
        bd.write_text(source)
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")

    def calls(self):
        log = self.root / "reads.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def writes(self):
        return [call for call in self.calls() if "--readonly" not in call]

    def reset_log(self):
        (self.root / "reads.log").write_text("")

    def stored(self):
        return json.loads((self.root / "data.json").read_text())["records"]

    def bar(self, work_id="work-a"):
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "a")
        bar.select(next(i for i, row in enumerate(bar.rows) if row["record"]["id"] == work_id))
        self.reset_log()
        return bar

    def state(self, state):
        if state == sessions.NOT_STARTED:
            return
        self.cli("start", "work-a", "--harness", "claude")
        native = sessions.inspect(self.root, "work-a")
        self.wait_output(native, "NATIVE")
        if state == sessions.UNKNOWN:
            sessions.tmux("set-option", "-p", "-t", native["pane"], "@gmap-ready", "unknown")
        elif state == "Exited":
            sessions.tmux("send-keys", "-t", native["pane"], "quit", "Enter")
            deadline = time.monotonic() + 3
            while sessions.status(self.root, "work-a")[1] != "Exited" and time.monotonic() < deadline:
                time.sleep(.03)
        self.assertEqual(sessions.status(self.root, "work-a")[1], state)

    def assert_hide_write(self, work_id="work-a"):
        self.assertEqual(self.writes(), [
            ["--sandbox", "--db", str(self.root / ".beads"), "--json",
             "update", work_id, "--remove-label", "gmap:show"]])

    def test_h_hides_not_started_exited_and_unknown_with_one_write_and_immediate_refresh(self):
        for state in (sessions.NOT_STARTED, "Exited", sessions.UNKNOWN):
            with self.subTest(state=state):
                self.data["records"] = copy.deepcopy(self.records)
                self.save()
                self.state(state)
                bar = self.bar()
                self.assertEqual(bar.selected()["state"], state)
                before = self.stored()
                frames = drive(bar, "h")
                self.assert_hide_write()
                self.assertNotIn("work-a", [row["record"]["id"] for row in bar.rows])
                self.assertNotIn("Current A", frames[1])
                self.assertEqual(bar.selected()["record"]["id"], bar.rows[0]["record"]["id"])
                before[0]["labels"].remove("gmap:show")
                self.assertEqual(self.stored(), before)
                self.assertTrue(any("list" in call and "--label" in call
                                    for call in self.calls()[self.calls().index(self.writes()[0]) + 1:]))
                if state == "Exited":
                    sessions.tmux("kill-session", "-t", sessions.inspect(self.root, "work-a")["name"])

    def test_alive_refuses_without_tracker_write_and_keeps_selection(self):
        self.state("Alive")
        bar = self.bar()
        before = self.stored()
        frames = drive(bar, "h")
        self.assertEqual(self.writes(), [])
        self.assertEqual(bar.selected()["record"]["id"], "work-a")
        self.assertEqual(self.stored(), before)
        self.assertTrue(bar.message or bar.error)
        self.assertIn((bar.message or bar.error)[:40], frames[1])
        for text in (bar.message or bar.error, frames[1]):
            self.assertRegex(text, r"(?i)\b(hid(e|ing|den)|remov(e|ing|al))\b")
            self.assertRegex(text, r"(?i)\b(alive|running)\b")
            self.assertRegex(text, r"(?i)(cannot|can't|can not|refus|disabled|not allowed|"
                             r"won't|may not|unable|must.*(stop|exit)|wait.*(stop|exit))")

    def test_failed_write_reports_error_and_preserves_row_and_selection(self):
        bar = self.bar()
        before = self.stored()
        self.data["fail_update"] = True
        self.save()
        frames = drive(bar, "h")
        self.assert_hide_write()
        self.assertEqual(self.stored(), before)
        self.assertEqual(bar.selected()["record"]["id"], "work-a")
        self.assertIn("Current A", frames[1])
        self.assertIn("fixture tracker rejected write", bar.message + bar.error)
        self.assertIn("fixture tracker rejected", frames[1])

    def test_tracker_hide_strips_overrides_and_returns_only_label_changed_record(self):
        before = self.stored()[0]
        self.reset_log()
        with patch.dict(os.environ, {"BD_DB": "/wrong", "BEADS_DIR": "/wrong",
                                     "BD_READONLY": "1"}):
            result = tracker.hide(self.root, "work-a")
        self.assert_hide_write()
        self.assertEqual(self.calls()[0],
                         ["--readonly", "--sandbox", "--db", str(self.root / ".beads"),
                          "--json", "context"])
        before["labels"].remove("gmap:show")
        self.assertEqual(result, before)

    def test_tracker_hide_rejects_wrong_context_before_any_write(self):
        self.data["context"] = "/foreign/.beads"
        self.save()
        self.reset_log()
        with self.assertRaisesRegex(ValueError, "direct root tracker"):
            tracker.hide(self.root, "work-a")
        self.assertEqual(self.writes(), [])

    def test_tracker_hide_surfaces_write_error(self):
        self.data["fail_update"] = True
        self.save()
        self.reset_log()
        with self.assertRaisesRegex(ValueError, "live write failed.*fixture tracker rejected write"):
            tracker.hide(self.root, "work-a")
        self.assert_hide_write()

    def test_h_on_empty_list_is_noop_and_modal_h_remains_text(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        self.reset_log()
        drive(bar, "h")
        self.assertIsNone(bar.selected())
        self.assertEqual(self.writes(), [])
        frames = drive(bar, "n", 10, "h", 127, "+", "h", 27, 27, 27)
        self.assertIn("New: record h", frames[3])
        self.assertIn("Title: h", frames[6])
        self.assertEqual(self.writes(), [])

    def test_tracker_hide_rejects_symlink_database_without_write(self):
        database = self.root / ".beads"
        database.rmdir()
        database.symlink_to(self.root / "a", target_is_directory=True)
        self.reset_log()
        with self.assertRaisesRegex(ValueError, "direct real directory"):
            tracker.hide(self.root, "work-a")
        self.assertEqual(self.calls(), [])
