"""gmap-41: the right pane shows the selected bead when its row has no active
session (its card, gmap.card, with the plain details as the pane's fallback
command); an active session still wins; selection changes update it.

Boundaries substituted: the tracker (fixture `bd`), the native harnesses
(fixture executables), tmux (a private socket server) and the curses terminal
(the scripted Screen).  Expected strings are spelled out here, never read from
gmap.sidebar.
"""
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit.test_filter_hide import drive  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402

# The bare presets' start hint (the fixture config holds the three presets).
HINT = "No managed terminal here. Sidebar: c Claude, x Codex, s Spectre"
LATEST = "Second note: waiting on review."
WORK_B = ["work-b", "Current B", "Status: in_progress", "Assignee: unassigned",
          "Notes: none", "", HINT]
WORK_D = ["work-d", "Spare D", "Status: blocked", "Assignee: tali",
          "Notes: " + LATEST, "", HINT]


class RightPaneDetails(Fixture):
    def setUp(self):
        super().setUp()
        self.records.append(dict(id="work-d", title="Spare D", status="blocked",
                                 labels=["gmap:show", "project:a"], assignee="tali",
                                 notes="First note: started.\nsecond line\n\n" + LATEST + "\n"))
        self.save()
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        sessions.tmux("set-option", "-w", "-t", self.viewer, "remain-on-exit", "on")

    def bar(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "a")  # The complete work list: session-less rows are listed.
        return bar

    def select(self, bar, work_id):
        """Select work_id; return the respawn-pane argument lists it issued."""
        ids = [row["record"]["id"] for row in bar.rows]
        with patch("gmap.sessions.tmux", wraps=sessions.tmux) as tmux:
            bar.select(ids.index(work_id))
        return [list(call.args) for call in tmux.call_args_list if call.args[0] == "respawn-pane"]

    def pane(self, expected):
        """The card for expected's work ID once the viewer shows it: its band
        line, then whether the no-session hint is on screen."""
        deadline, band = time.monotonic() + 5, f"{expected[0]} ▏"
        while True:
            lines = sessions.tmux("capture-pane", "-p", "-t", self.viewer).splitlines()
            top = lines[0].lstrip() if lines else ""
            if top.startswith(band) or time.monotonic() >= deadline:
                return top[:len(band)], any(
                    "No agent session · start one: c Claude · x Codex · s Spectre" in line for line in lines)
            time.sleep(.03)

    def shows(self, expected):
        self.assertEqual(self.pane(expected), (f"{expected[0]} ▏", True))

    def reads(self):
        return (self.root / "reads.log").read_text().splitlines()

    def test_session_less_row_renders_its_full_details_in_the_pane(self):
        bar = self.bar()
        respawns = self.select(bar, "work-d")
        self.assertEqual(len(respawns), 1, respawns)
        self.assertEqual(respawns[0][-len(WORK_D):], WORK_D)
        # The real viewer command prints every line, start hint last.
        self.shows(WORK_D)
        self.assertIsNone(bar.shown)  # Details are not a terminal Enter can focus.
        bar.open()
        self.assertEqual(bar.message, "No managed terminal to open")

    def test_active_session_still_renders_the_session(self):
        self.cli("start", "work-a", "--harness", "claude")
        bar = self.bar()
        self.select(bar, "work-b")
        respawns = self.select(bar, "work-a")
        name = sessions.inspect(self.root, "work-a")["name"]  # The tmux session ID.
        self.assertRegex(name, r"^\$\d+$")
        self.assertEqual(len(respawns), 1, respawns)
        self.assertEqual(respawns[0][-3:], ["attach-session", "-t", name])
        self.assertFalse(any(arg.startswith(("Status:", "Assignee:", "Notes:"))
                             for arg in respawns[0]), respawns[0])
        self.assertEqual(bar.shown, name)

    def test_moving_from_a_session_to_a_session_less_row_keeps_the_hint_last(self):
        self.cli("start", "work-a", "--harness", "claude")
        bar = self.bar()
        self.select(bar, "work-a")
        respawns = self.select(bar, "work-b")
        self.assertEqual(len(respawns), 1, respawns)
        self.assertEqual(respawns[0][-1], HINT)
        self.assertEqual(respawns[0][-len(WORK_B):], WORK_B)

    def test_switching_between_session_less_rows_updates_the_pane(self):
        bar = self.bar()
        self.select(bar, "work-b")
        self.shows(WORK_B)
        respawns = self.select(bar, "work-d")
        self.assertEqual(len(respawns), 1, respawns)
        self.shows(WORK_D)
        respawns = self.select(bar, "work-b")
        self.assertEqual(len(respawns), 1, respawns)
        self.shows(WORK_B)
        # Re-selecting the row already shown does not respawn the pane.
        self.assertEqual(self.select(bar, "work-b"), [])

    def test_unknown_session_state_counts_as_session_less(self):
        bar = self.bar()
        self.select(bar, "work-d")
        row = next(row for row in bar.rows if row["record"]["id"] == "work-b")
        row["session"] = dict(name=sessions.identity(self.root, "work-b"))
        row["state"] = sessions.UNKNOWN
        respawns = self.select(bar, "work-b")
        self.assertEqual(len(respawns), 1, respawns)
        self.assertNotIn("attach-session", respawns[0])
        self.assertEqual(respawns[0][-len(WORK_B):], WORK_B)
        self.shows(WORK_B)

    def test_details_read_the_tracker_only_read_only_from_the_pane(self):
        bar = self.bar()
        before = len(self.reads())
        with patch("gmap.tracker.invoke", wraps=sidebar.tracker.invoke) as invoke:
            for work_id in ("work-b", "work-d", "work-b", "work-a", "work-d"):
                self.select(bar, work_id)
        self.assertEqual(invoke.call_count, 0)  # The sidebar itself reads nothing.
        self.shows(WORK_D)
        reads = [json.loads(line) for line in self.reads()[before:]]
        self.assertTrue(reads)
        self.assertTrue(all(r[:2] == ["--readonly", "--sandbox"] for r in reads), reads)
        self.assertEqual({r[r.index("--json") + 1] for r in reads}, {"show", "comments", "history"})

    def test_notes_summary_is_the_latest_paragraph_cut_to_300_characters(self):
        self.records[-1]["notes"] = "Old paragraph.\n\n" + "x" * 400
        self.save()
        bar = self.bar()
        respawns = self.select(bar, "work-d")
        self.assertEqual(respawns[0][-3], "Notes: " + "x" * 299 + "…")
        self.records[-1]["notes"] = ""
        self.save()
        bar = self.bar()
        self.select(bar, "work-b")
        respawns = self.select(bar, "work-d")
        self.assertEqual(respawns[0][-3], "Notes: none")

    def test_opened_and_updated_dates_follow_the_status_when_known(self):
        self.records[-1].update(created_at="2026-11-02T09:15:00Z", updated_at="2026-12-06T21:00:00Z")
        self.save()
        bar = self.bar()
        respawns = self.select(bar, "work-d")
        lines = respawns[0][-len(WORK_D) - 1:]
        expected = [sidebar.card.local(t) for t in ("2026-11-02T09:15:00Z", "2026-12-06T21:00:00Z")]
        self.assertEqual(lines[2:4], ["Status: blocked", "Opened: {} · Updated: {}".format(*expected)])
        self.assertRegex(expected[0], r"^2026-11-0[12] \d\d:\d\d$")  # Local time, to the minute.

