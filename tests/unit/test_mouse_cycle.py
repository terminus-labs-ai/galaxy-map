"""gmap-32: the mouse wheel cycles the selected bead's card.

A wheel event over the sidebar's selected row while the right pane shows the
row's fallback details opens that bead's card (the v path); a wheel event over
that same row while the card shows closes it and puts the fallback back; both
wheel directions do the same thing.  A row whose live session is in the viewer
is untouched: no card, and the wheel stays the list scroll.

Boundaries substituted: the tracker (fixture `bd`), tmux (a private socket
server) and the curses terminal (the scripted Screen).  Expected strings are
spelled out here, never read from gmap.sidebar.
"""
import curses
import json
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/ for standalone discovery.
from fixtures import Fixture
from test_sidebar_keys import Screen, mouse_v1
from gmap import sessions, sidebar

REAL_RUN = subprocess.run  # Captured before any patch so record() can delegate for real.
HINT = "No managed terminal here. Sidebar: c Claude, x Codex, s Spectre"
WORK_B = ["work-b", "Current B", "Status: in_progress", "Assignee: unassigned",
          "Notes: none", "", HINT]


def card_script(respawn):
    """The shell script of a respawn-pane running the card (sh -c <script> ...)."""
    return respawn[respawn.index("sh") + 2]


def tmux_ops(commands):
    """Only the tmux commands: the recorded list can also hold the one-off
    `less --lesskey-content ... --version` capability probe from
    reader_command (gmap.sidebar.subprocess.run covers both)."""
    return [command for command in commands
            if command and command[0] in ("respawn-pane", "select-pane", "set-option")]


class WheelCard(Fixture):
    """Real tmux viewer on a private socket; the wheel event enters through
    the sidebar's own mouse() dispatch (run()'s KEY_MOUSE branch calls it with
    the decoded event; run() keeps an unpatched reference to curses.getmouse,
    so events enter through mouse() directly)."""

    def setUp(self):
        super().setUp()
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        sessions.tmux("set-option", "-w", "-t", self.viewer, "remain-on-exit", "on")
        self.bar = sidebar.Sidebar(self.root, self.viewer)
        self.commands = []
        screen = Screen([ord("a"), ord("q")], height=30)
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), \
                patch("gmap.sidebar.subprocess.run", side_effect=self.record):
            self.bar.run(screen)  # The complete work list; the initial show is recorded.
        self.initial = list(self.commands)

    def record(self, argv, **kwargs):
        args = list(argv[1:])  # Drop the argv[0] path.
        if args[:1] == ["-S"]:  # Skip the private-socket flag and its value.
            args = args[2:]
        self.commands.append(args)
        return REAL_RUN(argv, **kwargs)

    def wheel_events(self, events):
        """One mouse() call per (state, y), recording subprocess traffic."""
        self.commands = []
        with patch("gmap.sidebar.subprocess.run", side_effect=self.record), \
                patch("gmap.sessions.subprocess.run", side_effect=self.record):
            for state, y in events:
                self.bar.mouse(y, state, 0)
        return self.commands

    def ops(self):
        return [command[0] for command in tmux_ops(self.commands)]

    def call(self, op):
        return [command for command in tmux_ops(self.commands) if command[0] == op]

    def first_respawn(self):
        """The pane command the sidebar run started with (the fallback)."""
        return next(command for command in self.initial if command[0] == "respawn-pane")

    def wait_screen(self, lines, matches=None, timeout=8):
        """The viewer pane's screen until `matches(screen, lines)` holds
        (default: its first lines equal lines)."""
        matches = matches or (lambda screen, expected: screen[:len(expected)] == expected)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            screen = [line.rstrip() for line in self.screen()]
            if matches(screen, lines):
                return True
            time.sleep(.05)
        return False

    def screen(self):
        return sessions.tmux("capture-pane", "-p", "-t", self.viewer).splitlines()

    @staticmethod
    def details_at(screen, details):
        """The details block at the screen's top.  Line 0 tolerates a merged
        keystroke echo (the fixture fallback reads stdin: a q sent near it
        echoes into its first line, "qwork-b" over "work-b", its printed
        characters shifting right as the shell buffers the echo).  Later
        lines tolerate at most two leading spaces — never a character from
        the card, which would replace the missing prefix and still "contain"
        the expected text."""
        head = details[0]
        if not screen or screen[0].lstrip("q") != head:
            return False
        for i, line in enumerate(screen[1:len(details)], start=1):
            if line != details[i] and line.lstrip(" ") != details[i]:
                return False
        return True


class WheelCyclesTheCard(WheelCard):
    def test_wheel_up_opens_the_card_and_wheel_up_again_returns_the_fallback(self):
        # AC1-r1: wheel-up respawns the pane with the selected record's card
        # command; wheel-up again respawns the fallback command.
        self.assertEqual(self.first_respawn()[-len(WORK_B):], WORK_B)  # Fallback showing.
        self.assertIsNone(self.bar.shown)
        opened = []
        real_card = sidebar.Sidebar.wheel_card
        def watch_card(bar):
            result = real_card(bar)
            opened.append((result, bar._bead_view))  # State after each toggle.
            return result
        with patch.object(sidebar.Sidebar, "wheel_card", watch_card):
            self.wheel_events([(curses.BUTTON4_PRESSED, 1), (curses.BUTTON4_PRESSED, 1)])
        respawns = self.call("respawn-pane")
        self.assertEqual(len(respawns), 2, respawns)
        card, back = respawns
        self.assertIn("--mouse --wheel-lines=3", card_script(card))
        self.assertIn("-- work-b", card_script(card))  # The selected record's card.
        self.assertEqual(opened, [(True, ("work-b", "work-b")), (True, None)])
        self.assertEqual(self.bar._viewing[-len(WORK_B):], WORK_B)
        self.assertEqual(back[-len(WORK_B):], WORK_B)  # The fallback command is back.
        self.assertIsNone(self.bar._bead_view)
        self.assertIsNone(self.bar.shown)

    def test_wheel_down_on_a_closed_card_opens_it(self):
        # AC1-r2: the mirror — wheel-down from the fallback opens the same card.
        self.wheel_events([(sidebar.wheel_down(), 1)])
        self.assertEqual(len(self.call("respawn-pane")), 1)
        self.assertIn("-- work-b", card_script(self.call("respawn-pane")[0]))
        self.assertEqual(self.bar._bead_view, ("work-b", "work-b"))

    def test_wheel_down_on_an_open_card_closes_it(self):
        self.wheel_events([(curses.BUTTON4_PRESSED, 1), (sidebar.wheel_down(), 1)])
        self.assertEqual(len(self.call("respawn-pane")), 2)
        self.assertEqual(self.call("respawn-pane")[1][-len(WORK_B):], WORK_B)
        self.assertIsNone(self.bar._bead_view)

    def test_wheel_on_the_selected_row_does_not_scroll_the_list(self):
        top = self.bar.top
        self.wheel_events([(curses.BUTTON4_PRESSED, 1), (sidebar.wheel_down(), 1)])
        self.assertEqual(self.bar.top, top)

    def test_a_wheel_opened_card_closes_with_q_like_a_v_opened_one(self):
        # What q execs inside the pane: a wheel-opened card's script is
        # byte-equal to a v-opened card's of the same record, so q leaves the
        # same fallback for both.
        self.wheel_events([(curses.BUTTON4_PRESSED, 1)])
        wheel = card_script(self.call("respawn-pane")[0])
        # The wheel's own close branch (state only — see AC1-r1 for its
        # respawned command, pinned equal to WORK_B there).
        self.bar._bead_view = None
        self.commands = []
        with patch("gmap.sidebar.subprocess.run", side_effect=self.record):
            self.bar.read()  # v on the same row.
        read = card_script(self.call("respawn-pane")[-1])
        self.assertEqual(wheel, read)
        self.assertIn('exec "$@"', wheel)  # q execs the fallback arguments.
        # In the real pane too: q after the wheel leaves the fallback details
        # on screen (the same leave test_bead_reader pins for a v-opened
        # card).  Wait for the card's render to land first (closing mid-
        # render leaves this less waiting on its dead pipe), and tolerate
        # the fallback's stdin echo above its printed lines.
        self.assertTrue(self.wait_screen(WORK_B, lambda s, e: s[:len(e)] != e),
                        "the wheel opened the card")
        reads = self.root / "reads.log"
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if len(reads.read_text().splitlines()) >= 3:
                break
            time.sleep(.05)
        sessions.tmux("send-keys", "-t", self.viewer, "q")
        self.assertTrue(self.wait_screen(WORK_B, self.details_at, 8), self.screen())

    def test_wheel_elsewhere_on_the_list_still_scrolls_without_a_card(self):
        # A wheel row that is not the selected row: today's list scroll.
        self.wheel_events([(sidebar.wheel_down(), 5)])
        self.assertEqual(self.bar.top, 1)
        self.assertIsNone(getattr(self.bar, "_bead_view", None))
        self.assertEqual(self.call("respawn-pane"), [])

    def test_wheel_down_detection_goes_through_wheel_down_not_button5(self):
        # ncurses v1 (no BUTTON5_PRESSED): wheel-down arrives as
        # REPORT_MOUSE_POSITION and still toggles the card.
        with mouse_v1():
            self.wheel_events([(sidebar.wheel_down(), 1)])
        self.assertEqual(self.bar._bead_view, ("work-b", "work-b"))
        self.assertEqual(len(self.call("respawn-pane")), 1)


class WheelLeavesALiveSession(WheelCard):
    def setUp(self):
        super().setUp()
        self.row = self.bar.rows[self.bar.index]
        self.name = sessions.identity(self.root, self.row["record"]["id"])
        self.row["session"], self.row["state"] = dict(name=self.name), "Alive"
        with patch("gmap.sessions.tmux", wraps=sessions.tmux) as tmux:
            self.bar.show()  # The session is in the viewer (recorded separately).
        self.attached = [list(call.args) for call in tmux.call_args_list]

    def test_wheel_on_a_session_row_sets_no_card_and_still_scrolls(self):
        # AC3-r1 unit half: the live session keeps the pane (attach + its
        # session-scoped mouse option, set once by the show above) and the
        # wheel stays the list scroll: both directions mirror, so the view
        # lands where it started.
        top = self.bar.top
        self.assertEqual(self.bar.shown, self.name)
        self.wheel_events([(curses.BUTTON4_PRESSED, 1), (sidebar.wheel_down(), 1)])
        self.assertIsNone(getattr(self.bar, "_bead_view", None))
        self.assertEqual(self.bar.shown, self.name)  # No card replaced the session.
        self.assertEqual(self.bar.top, top)  # The mirroring wheel never moved the view.
        self.assertEqual(self.call("respawn-pane"), [])  # No card command ever ran.
        respawn = [command for command in self.attached if command[0] == "respawn-pane"]
        self.assertEqual(len(respawn), 1, self.attached)
        self.assertEqual(respawn[0][-3:], ["attach-session", "-t", self.name])
        self.assertEqual([c for c in self.attached if c[0] == "set-option"],
                         [["set-option", "-t", "=" + self.name + ":", "mouse", "on"]])

    def test_unknown_state_still_cycles(self):
        # An Owned-but-Unknown row shows the details, not the terminal (show's
        # rule), so the wheel cycles its card like any session-less row.
        self.row["state"] = sessions.UNKNOWN
        self.bar.shown = None
        self.wheel_events([(curses.BUTTON4_PRESSED, 1)])
        self.assertEqual(self.bar._bead_view, (self.row["record"]["id"],
                                               self.row["record"]["id"]))
        self.assertEqual(self.call("set-option"), [])


@unittest.skipIf(shutil.which("less") is None, "the reader needs less")
class WheelCycleInRealPane(WheelCard):
    def test_a_wheel_cycle_closes_the_card_to_the_fallback_command(self):
        # The full open/close cycle through the real viewer pane: `less`
        # paints the card, the mirrored wheel respawns the viewer with the
        # fallback command (recorded, `less` gone from its script, card
        # state cleared), and the wheel opens the card again afterwards.
        # The pane SCREEN after a close is not pinned here: with this
        # runner's less 668, `respawn-pane -k` over a live alternate-screen
        # `less` runs the new command (the pane's start command switches)
        # yet does not repaint — environment, not gmap.  What a close
        # leaves on screen is the fallback, settled the way a user's q
        # settles it (the script's own exec): pinned byte-equal for the
        # wheel-opened script in WheelCyclesTheCard, and on screen in
        # tests/unit/test_bead_reader.py and this bead's e2e.
        self.wheel_events([(curses.BUTTON4_PRESSED, 1)])
        prompt = "work-b \u00b7 q or Esc Esc back \u00b7 / search \u00b7 wheel scrolls"
        shown = lambda s, e: any(line.strip() == e[0] for line in s)
        self.assertTrue(self.wait_screen([prompt], shown), self.screen())
        self.wheel_events([(sidebar.wheel_down(), 1)])  # The wheel closes the card.
        closed = self.call("respawn-pane")[-1]
        self.assertNotIn("less", closed[-1])  # The close respawned the fallback.
        self.assertEqual(closed[-len(WORK_B):], WORK_B)
        self.assertIsNone(self.bar._bead_view)  # The card state is cleared.
        self.wheel_events([(curses.BUTTON4_PRESSED, 1)])  # Open again from there…
        self.assertTrue(self.wait_screen([prompt], shown), self.screen())
        self.wheel_events([(sidebar.wheel_down(), 1)])  # …and closed once more.
        self.assertIsNone(self.bar._bead_view)
        # (Respawn counts are per wheel_events() batch; this batch is one.)

    def test_a_wheel_cycle_runs_no_tracker_or_tmux_call_beyond_read_and_show(self):
        # AC4-r1: across one open+close cycle the sidebar runs no bd call of
        # its own (the pane's card render is the only tracker reader) and no
        # tmux call beyond respawn-pane / select-pane.
        (self.root / "reads.log").write_text("")
        self.wheel_events([(curses.BUTTON4_PRESSED, 1), (sidebar.wheel_down(), 1)])
        self.assertEqual(self.ops(), ["respawn-pane", "select-pane", "respawn-pane"])
        prompt = "work-b \u00b7 q or Esc Esc back \u00b7 / search \u00b7 wheel scrolls"
        self.assertTrue(self.wait_screen(WORK_B, lambda s, e: any(line.strip() == prompt
                                                                  for line in s)))
        # One card render (gmap.card's three bd calls) lands from the pane;
        # none of the sidebar's own cycle calls touch the tracker log.
        calls = [json.loads(line) for line in
                 (self.root / "reads.log").read_text().splitlines()]
        # Pin each call by everything after its --db value: the three reads
        # of one gmap.card render, and nothing else rode the wheel cycle.
        tails = sorted(tuple(str(part) for part in call[call.index("--json") + 1:])
                       for call in calls)
        self.assertEqual(tails, [("comments", "work-b"),
                                 ("history", "work-b", "--events"),
                                 ("show", "work-b")], calls)


if __name__ == "__main__":
    unittest.main()
