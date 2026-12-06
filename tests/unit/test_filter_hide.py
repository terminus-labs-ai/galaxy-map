"""H1 active-only work display and public run-loop/modal behavior."""
import curses
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))
from fixtures import Fixture
from gmap import sessions, sidebar


def drive(bar, *keys, capture=False):
    """Replay actual sidebar input, substituting only the curses terminal."""
    from test_sidebar_keys import Screen
    screen = Screen([*keys, "q"], height=30)
    with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
            patch("gmap.sidebar.curses.curs_set"):
        bar.run(screen)
    return screen if capture else screen.frames


class ActiveFilter(Fixture):
    def setUp(self):
        super().setUp()
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        sessions.tmux("set-option", "-w", "-t", self.viewer, "remain-on-exit", "on")

    def bar(self):
        return sidebar.Sidebar(self.root, self.viewer)

    def ids(self, bar):
        return [row["record"]["id"] for row in bar.rows]

    def frame(self, bar):
        return drive(bar)[0]

    def writes(self):
        return [call for call in
                (json.loads(line) for line in (self.root / "reads.log").read_text().splitlines())
                if "update" in call or "create" in call]

    def mixed(self):
        self.records.extend([
            dict(id="work-unknown", title="Uncertain", status="open",
                 labels=["project:a", "gmap:show"]),
            dict(id="work-inactive", title="Inactive hooked", status="hooked",
                 labels=["project:a", "gmap:show"])])
        self.save()
        self.cli("start", "work-a", "--harness", "claude")
        self.cli("start", "work-b", "--harness", "codex")
        exited = sessions.inspect(self.root, "work-b")
        self.wait_output(exited, "NATIVE")
        sessions.tmux("send-keys", "-t", exited["pane"], "quit", "Enter")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if sessions.status(self.root, "work-b")[1] == "Exited":
                break
            time.sleep(.03)
        self.assertEqual(sessions.status(self.root, "work-b")[1], "Exited")
        self.cli("start", "work-unknown", "--harness", "claude")
        unknown = sessions.inspect(self.root, "work-unknown")
        sessions.tmux("set-option", "-p", "-t", unknown["pane"], "@gmap-ready", "unknown")
        self.assertEqual(sessions.status(self.root, "work-unknown")[1], sessions.UNKNOWN)

    def test_start_keeps_alive_exited_unknown_and_omits_inactive_workflow_states(self):
        self.mixed()
        bar = self.bar()
        self.assertEqual(set(self.ids(bar)), {"work-a", "work-b", "work-unknown"})
        self.assertEqual({row["state"] for row in bar.rows}, {"Alive", "Exited", sessions.UNKNOWN})
        self.assertRegex(self.frame(bar)[0], r"\bactive\b")
        self.assertEqual(self.writes(), [])

    def test_a_toggles_visible_rows_and_header_then_restart_restores_active(self):
        self.mixed()
        bar = self.bar()
        chosen = bar.selected()["record"]["id"]
        drive(bar, "a")
        self.assertEqual(set(self.ids(bar)), {"work-a", "work-b", "work-unknown", "work-inactive"})
        self.assertRegex(self.frame(bar)[0], r"\bshow\b")
        self.assertEqual(bar.selected()["record"]["id"], chosen)
        drive(bar, "a", "a")  # all -> open -> active
        self.assertEqual(set(self.ids(bar)), {"work-a", "work-b", "work-unknown"})
        self.assertEqual(bar.selected()["record"]["id"], chosen)
        drive(bar, "a")
        restarted = self.bar()
        self.assertEqual(set(self.ids(restarted)), {"work-a", "work-b", "work-unknown"})
        self.assertRegex(self.frame(restarted)[0], r"\bactive\b")
        self.assertEqual(self.writes(), [])

    def test_all_mode_omits_closed_work_without_a_session(self):
        self.records.append(dict(id="work-done", title="Done", status="closed",
                                 labels=["project:a", "gmap:show"]))
        self.save()
        self.cli("start", "work-a", "--harness", "claude")
        self.records[0]["status"] = "closed"
        self.save()
        bar = self.bar()
        self.assertEqual(set(self.ids(bar)), {"work-a"})
        drive(bar, "a")
        self.assertEqual(set(self.ids(bar)), {"work-a", "work-b"})
        self.assertEqual(self.writes(), [])

    def test_empty_active_message_and_toggle_preserve_authoritative_records(self):
        bar = self.bar()
        self.assertEqual(bar.rows, [])
        self.assertIsNone(bar.selected())
        frame = self.frame(bar)
        self.assertRegex(frame[0], r"\bactive\b")
        self.assertIn("No active work. a: show / open", frame)
        self.assertFalse(any("Current A" in line or "Current B" in line for line in frame))
        drive(bar, "a")
        self.assertEqual(set(self.ids(bar)), {"work-a", "work-b"})
        self.assertRegex(self.frame(bar)[0], r"\bshow\b")
        drive(bar, "a", "a")  # all -> open -> active
        self.assertEqual(bar.rows, [])
        self.assertIsNone(bar.selected())
        self.assertIn("No active work. a: show / open", self.frame(bar))
        self.assertEqual(self.writes(), [])

    def test_selection_survives_refresh_and_falls_back_when_filtered_out(self):
        self.mixed()
        bar = self.bar()
        bar.select(self.ids(bar).index("work-a"))
        bar.refresh()
        self.assertEqual(bar.selected()["record"]["id"], "work-a")
        sessions.tmux("kill-session", "-t", sessions.inspect(self.root, "work-a")["name"])
        bar.refresh()
        self.assertNotIn("work-a", self.ids(bar))
        self.assertEqual(bar.selected()["record"]["id"], self.ids(bar)[0])
        drive(bar, "a")
        bar.select(self.ids(bar).index("work-inactive"))
        drive(bar, "a")
        self.assertEqual(bar.selected()["record"]["id"], self.ids(bar)[0])

    def test_picker_launch_from_empty_active_list_survives_filtered_refresh(self):
        bar = self.bar()
        self.assertEqual(bar.rows, [])
        drive(bar, "n", 10, "H", 10, "c")
        session = sessions.inspect(self.root, "work-c")
        self.assertIsNotNone(session)
        self.wait_output(session, "NATIVE")
        self.assertEqual(bar.selected()["record"]["id"], "work-c")
        self.assertEqual(bar.selected()["state"], "Alive")
        self.assertIn("Hidden idea", " ".join(self.frame(bar)))
        self.assertRegex(self.frame(bar)[0], r"\bactive\b")
        self.assertEqual(len(self.writes()), 1)
        self.assertEqual(self.writes()[0][-3:], ["work-c", "--add-label", "gmap:show"])

    def test_a_h_are_text_in_record_filter_and_title_and_ignored_in_chooser(self):
        bar = self.bar()
        entry = drive(bar, "n", 10, "a", "h", 127, 127, "+", "a", "h",
                      27, 27, 27, capture=True)
        self.assertEqual(entry.frames[3][0], "New: record a · w Warmup: ON")
        self.assertEqual(entry.frames[4][0], "New: record ah · w Warmup: ON")
        self.assertIn("No matching records", entry.frames[4])
        self.assertIn("Title: a", entry.frames[8])
        self.assertIn("Title: ah", entry.frames[9])
        self.assertEqual(self.writes(), [])

        chooser = drive(bar, "n", 10, 10, "s", curses.KEY_DOWN, "a", "h",
                        27, 27, 27, 27, capture=True)
        highlighted = [[chooser.frames[i][y] for y in chooser.reversed[i]]
                       for i in (4, 5, 6, 7)]
        self.assertEqual(len(highlighted[1]), 1)
        self.assertTrue(highlighted[1][0])
        self.assertNotEqual(highlighted[0], highlighted[1])
        for i, selected in zip((5, 6, 7), highlighted[1:]):
            self.assertIn("Spectre: Choose agent · w Warmup: ON", chooser.frames[i])
            self.assertEqual(selected, highlighted[1])
        self.assertEqual(self.writes(), [])
        for frame in (entry.frames[-1], chooser.frames[-1]):
            self.assertRegex(frame[0], r"\bactive\b")
            self.assertIn("No active work. a: show / open", frame)
        self.assertEqual(bar.rows, [])
