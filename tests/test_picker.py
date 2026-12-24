from tests.unit.test_filter_hide import drive
import curses
import json
import os
import shutil
from unittest.mock import patch
from fixtures import Fixture
from test_sidebar_keys import Screen
from gmap import sessions, sidebar, tracker


class Picker(Fixture):
    def setUp(self):
        super().setUp()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)
        drive(self.bar, "a")  # Legacy scenarios exercise the complete work list.

    def run_keys(self, *keys):
        screen = Screen([ord(k) if isinstance(k, str) else k for k in keys])
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"):
            self.bar.run(screen)
        return screen.frames

    def calls(self):
        return [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]

    def logged_calls(self):
        # gmap-157: same as calls() without caching, so a snapshot taken before
        # a read can be compared against the full log afterwards.
        return self.calls()

    def candidate_calls(self, before):
        """The candidate-read invocations appended to reads.log after the
        snapshot index `before`.  gmap-157: "--label" + "project:a" is the
        candidates signature — neither the context verify, the open_records /
        children list reads, nor any write call carries both."""
        return [call for call in self.logged_calls()[before:]
                if "--label" in call and "project:a" in call]

    def only_candidates_call(self, calls):
        """Exactly one candidates invocation from `calls` or a loud failure —
        never a silent fallback to the raw last line of the shared log."""
        if len(calls) != 1:
            self.fail(f"expected exactly one candidate read after the snapshot, "
                      f"got {len(calls)}: {calls}")
        return calls[0]

    def assert_candidates_argv(self, call):
        self.assertIn("--readonly", call)
        self.assertIn("--sandbox", call)
        self.assertEqual(call[call.index("--db") + 1], str(self.root / ".beads"))
        self.assertEqual(call[call.index("list"):], ["list", "--flat", "--limit", "0", "--label",
                                                   "project:a", "--exclude-type", "decision",
                                                   "--status",
                                                   "open,in_progress,blocked,deferred,pinned", "--sort", "updated"])

    def test_candidate_read_survives_interloping_background_read(self):
        # gmap-157 regression (Requirement 1.2): trailing reads logged by
        # unrelated reads after the candidates "list" line — the verify
        # "context" shape seen in the CI failures plus list reads without the
        # candidates signature — must not affect the assertion. The fixed
        # selection passes; the old raw-last-call selection is demonstrated to
        # fail under the identical noise (non-vacuity). Deterministic on
        # Linux: the noise is authored through the real fake-bd child, not
        # raced or slept on.
        self.records.append(dict(id="solo", title="solo", status="open",
                                 labels=["project:z"], updated_at="2026-10-09"))
        self.save()
        before = len(self.logged_calls())
        with patch.dict(os.environ, {"BEADS_DB": "/foreign", "BD_TEST": "foreign"}):
            tracker.candidates(self.root, "project:a")  # The read under test.
            for _ in range(3):  # Noise: real sidebar-shaped background reads,
                tracker.read(self.root, "list", "--all")  # logged, never matching "--label".
            tracker.verify(self.root)  # The exact CI interloper: a trailing
                                       # "--json context" verify line.
        calls = self.candidate_calls(before)
        self.assertEqual(len(calls), 1)  # Exactly the read under test; every noise line filtered out.
        trailing = self.logged_calls()[-1]
        # The fixed selection ignores the trailing noise and inspects THIS read.
        call = self.only_candidates_call(calls)
        self.assert_candidates_argv(call)
        # Non-vacuity: under the same noise the OLD shape, self.calls()[-1],
        # was this unrelated trailing verify line, and its call.index("list")
        # raised exactly the CI failure: ValueError: 'list' is not in list.
        self.assertEqual(self.logged_calls()[-1], trailing)
        self.assertIn("context", trailing)
        self.assertNotIn("list", trailing)
        with self.assertRaises(ValueError):
            trailing.index("list")  # The old line 59 blow-up, reproduced.

    def test_topics_sorted_escape_and_records_marked(self):
        before = self.bar.selected()["record"]["id"]
        frames = self.run_keys("n", 27, "n", 10, 27, 27, "q")
        self.assertEqual(frames[1][1:3], ["a/", "b/"])
        self.assertEqual(frames[2], frames[0])
        self.assertIn("record", frames[4][0])
        self.assertTrue(any("* work-a" in line for line in frames[4]))
        self.assertTrue(any("work-c" in line for line in frames[4]))
        self.assertEqual(frames[5][1:3], ["a/", "b/"])
        self.assertEqual(self.bar.selected()["record"]["id"], before)
        self.assertFalse(any("update" in call for call in self.calls()))

    def test_candidates_are_rooted_readonly_filtered_and_ordered(self):
        for status in ("open", "in_progress", "blocked", "closed"):
            self.records.append(dict(id=status, title=status, status=status,
                                     labels=["project:a"], updated_at="2026-10-09"))
        self.records.append(dict(id="dec", title="dec", status="open", issue_type="decision",
                                 labels=["project:a"], updated_at="2026-10-10"))
        self.save()
        before = len(self.logged_calls())  # Snapshot: ignore lines any background read appends.
        with patch.dict(os.environ, {"BEADS_DB": "/foreign", "BD_TEST": "foreign"}):
            found = tracker.candidates(self.root, "project:a")
        self.assertEqual(found[0]["updated_at"], "2026-10-09")
        self.assertEqual({r["status"] for r in found}, {"open", "in_progress", "blocked", "deferred"})
        self.assertNotIn("work-b", {r["id"] for r in found})
        self.assertNotIn("dec", {r["id"] for r in found})
        # gmap-157: never assert on the last line of the shared reads.log — an
        # interloping read (e.g. this setUp's sidebar background runner firing
        # a trailing "context" verify on a slow runner) lands there and blew up
        # call.index("list") on macOS CI. Select THIS read's invocation from the
        # lines appended after the snapshot by its candidates signature: only
        # tracker.candidates emits "--label" in this test.
        call = self.only_candidates_call(self.candidate_calls(before))
        self.assert_candidates_argv(call)
        self.records.append(dict(id="bad", title=7, status="open", labels=["project:a"]))
        self.save()
        with self.assertRaisesRegex(ValueError, "malformed record"):
            tracker.candidates(self.root, "project:a")

    def test_filter_backspace_navigation_and_harness_escape(self):
        frames = self.run_keys("n", 10, "H", "I", "D", "!", curses.KEY_BACKSPACE,
                               10, 27, 27, 10, "j", "k", curses.KEY_DOWN, curses.KEY_UP,
                               127, "q")
        self.assertIn("HID", frames[5][0])
        self.assertFalse(any("work-a" in line for line in frames[5]))
        self.assertTrue(any("work-c" in line for line in frames[5]))
        self.assertTrue(any("No matching records" in line for line in frames[6]))
        self.assertIn("harness", frames[8][0])
        self.assertIn("record", frames[9][0])
        self.assertIn("topic", frames[10][0])
        self.assertEqual(self.bar.picker["index"], 0)
        self.assertFalse(any("update" in call for call in self.calls()))

    def test_each_record_navigation_key_changes_selection(self):
        self.run_keys("n", 10, "q")
        self.assertEqual(self.bar.picker["index"], 0)
        for key, index, work_id in (("j", 1, "work-a"), ("k", 0, "work-c"),
                                    (curses.KEY_DOWN, 1, "work-a"),
                                    (curses.KEY_UP, 0, "work-c")):
            with self.subTest(key=key):
                self.run_keys(key, "q")
                self.assertEqual(self.bar.picker["index"], index)
                self.run_keys(10, "q")
                self.assertEqual(self.bar.picker["step"], "harness")
                self.assertEqual(self.bar.picker["record"]["id"], work_id)
                self.run_keys(27, "q")
        self.assertFalse(any("update" in call for call in self.calls()))

    def test_filter_matches_case_insensitive_id_only_substring(self):
        query = "ORK-C"
        self.assertTrue(all(query.lower() not in r["title"].lower() for r in self.records))
        frames = self.run_keys("n", 10, *query, "q")
        self.assertEqual(self.bar.picker["filter"], query)
        self.assertEqual([r["id"] for r in self.bar.picker_choices()], ["work-c"])
        self.assertTrue(any("work-c" in line for line in frames[-1]))
        self.assertFalse(any("work-a" in line for line in frames[-1]))
        self.run_keys(10, "q")
        self.assertEqual(self.bar.picker["step"], "harness")
        self.assertEqual(self.bar.picker["record"]["id"], "work-c")
        self.assertFalse(any("update" in call for call in self.calls()))

    def test_empty_topics_and_empty_records_can_cancel(self):
        for topic in ("a", "b"):
            (self.root / topic / ".gmap.yaml").unlink()
        frames = self.run_keys("n", 10, 27, "q")
        self.assertTrue(any("No mapped topics" in line for line in frames[1]))
        self.assertIsNone(self.bar.picker)
        (self.root / "a/.gmap.yaml").write_text("label: project:absent\n")
        frames = self.run_keys("n", 10, 10, 27, 27, "q")
        self.assertTrue(any("No matching records" in line for line in frames[2]))

    def test_write_then_refresh_then_native_launch_and_reuse(self):
        self.run_keys("n", 10, "H", 10, "c", "q")
        record = self.bar.selected()["record"]
        self.assertEqual(record["id"], "work-c")
        self.assertIn("gmap:show", record["labels"])
        session = sessions.inspect(self.root, "work-c")
        self.assertIn(str(self.root / "a"), self.wait_output(session, "NATIVE").replace("\n", ""))  # Long paths wrap.
        self.bar.start("codex")
        self.assertEqual(sessions.inspect(self.root, "work-c"), session)
        self.assertEqual(len([c for c in self.calls() if "update" in c]), 1)
        self.run_keys("n", 10, "H", 10, "s", 10, "q")
        self.assertEqual(sessions.inspect(self.root, "work-c"), session)
        self.assertEqual(len([c for c in self.calls() if "update" in c]), 1)

    def test_all_harness_keys_use_delivered_launch_path(self):
        tools = self.bin / "system"
        tools.mkdir()
        (tools / "tmux").symlink_to(shutil.which("tmux"))
        with patch.dict(os.environ, {"PATH": os.pathsep.join((str(self.bin), str(tools)))}):
            for key, harness in (("c", "claude"), ("x", "codex"), ("s", "spectre")):
                with self.subTest(harness=harness):
                    executable = "sr2-spectre" if harness == "spectre" else harness
                    (self.bin / executable).unlink()
                    keys = (key, 10) if key == "s" else (key,)
                    self.run_keys("n", 10, "H", 10, *keys, "q")
                    self.assertIsNone(sessions.inspect(self.root, "work-c"))
                    self.assertIn("native harness unavailable", self.bar.message)
                    self.assertEqual(self.bar.selected()["record"]["id"], "work-c")
        self.assertEqual(len([c for c in self.calls() if "update" in c]), 1)

    def test_write_failure_no_terminal_and_launch_failure_plain_retry(self):
        self.data["fail_update"] = True
        self.save()
        frames = self.run_keys("n", 10, "H", 10, "c", "q")
        self.assertTrue(any("tracker:" in line for line in frames[-1]))
        self.assertIsNone(sessions.inspect(self.root, "work-c"))
        self.assertNotIn("gmap:show", json.loads((self.root / "data.json").read_text())["records"][2]["labels"])
        self.data.pop("fail_update")
        self.save()
        (self.bin / "claude").unlink()
        with patch("gmap.sessions.shutil.which", return_value=None):
            frames = self.run_keys("c", "q")
        self.assertIsNone(self.bar.picker)
        self.assertTrue(any("native harness unavailable" in line for line in frames[-1]))
        self.assertEqual(self.bar.selected()["record"]["id"], "work-c")
        self.assertIn("gmap:show", self.bar.selected()["record"]["labels"])
        writes = len([c for c in self.calls() if "update" in c])
        self.run_keys("x", "q")
        self.wait_output(sessions.inspect(self.root, "work-c"), "NATIVE")
        self.assertEqual(len([c for c in self.calls() if "update" in c]), writes)

    def test_candidate_read_failure_visible_without_changing_work(self):
        self.data["fail"] = True
        self.save()
        before = self.bar.selected()["record"]["id"]
        frames = self.run_keys("n", 10, "q")
        self.assertTrue(any("tracker:" in line for line in frames[-1]))
        self.assertEqual(self.bar.selected()["record"]["id"], before)
        self.assertFalse(any("update" in call for call in self.calls()))

    def test_conflicting_mapping_is_selected_but_cannot_launch(self):
        (self.root / "b/.gmap.yaml").write_text("label: project:a\n")
        frames = self.run_keys("n", 10, "H", 10, "c", "q")
        self.assertIn("gmap:show", self.bar.selected()["record"]["labels"])
        self.assertIsNone(sessions.inspect(self.root, "work-c"))
        self.assertTrue(any("Unfiled" in line for line in frames[-1]))
        self.assertIsNone(self.bar.selected()["folder"])

    def test_write_strips_overrides_and_rejects_foreign_context(self):
        real_run = tracker.subprocess.run
        observed = []
        def run(*args, **kwargs):
            observed.append(kwargs)
            return real_run(*args, **kwargs)
        with patch.dict(os.environ, {"BEADS_DB": "/foreign", "BD_TEST": "foreign"}), \
                patch("gmap.tracker.subprocess.run", side_effect=run):
            tracker.select(self.root, "work-c")
        self.assertTrue(all(not any(k.startswith(("BD_", "BEADS_")) for k in call["env"])
                            for call in observed))
        self.assertTrue(all(call["cwd"] == self.root for call in observed))
        self.assertTrue(all(call["timeout"] == 30 for call in observed))
        writes = len([c for c in self.calls() if "update" in c])
        self.data["context"] = "/foreign/.beads"
        self.save()
        with self.assertRaisesRegex(ValueError, "effective database"):
            tracker.select(self.root, "work-c")
        self.assertEqual(len([c for c in self.calls() if "update" in c]), writes)

    def test_unicode_printable_filter_input(self):
        self.bar.open_picker()
        self.bar.picker_key(10)
        self.bar.picker_key("é")
        self.assertEqual(self.bar.picker["filter"], "é")
        self.bar.picker_key(curses.KEY_BACKSPACE)
        self.assertEqual(self.bar.picker["filter"], "")
