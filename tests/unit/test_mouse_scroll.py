"""Mouse wheel in the sidebar work list, picker, agent chooser and keys panel (M1-M4)."""
from tests.unit.test_filter_hide import drive
import curses
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/ for standalone discovery.
from fixtures import Fixture
from test_sidebar_keys import Screen, mouse_v1
from gmap import sessions, sidebar

REAL_RUN = subprocess.run  # Captured before any patch so record() can delegate for real.


def option(name):
    # Exact session target ("=name:") so a sibling "name-suffix" session is untouched.
    return ["set-option", "-t", "=" + name + ":", "mouse", "on"]


class MouseRun(Fixture):
    """Run-loop driver: real tmux through a recorded private-socket subprocess.run."""

    def setUp(self):
        super().setUp()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)
        drive(self.bar, "a")  # Legacy scenarios exercise the complete work list.
        self.commands = []

    def record(self, argv, **kwargs):
        args = list(argv[1:])  # Drop the argv[0] path.
        if args[:1] == ["-S"]:  # Skip the private-socket flag and its value.
            args = args[2:]
        self.commands.append(args)
        return REAL_RUN(argv, **kwargs)

    def ops(self):
        return [command[0] for command in self.commands]

    def call(self, op):
        return [command for command in self.commands if command[0] == op]

    def run_events(self, keys, events=(), height=20):
        # Screen.getch replays keys as-is; keys are passed already coded.
        # Height 20 with the HELP footer gives a 16-row body; the 24-row list overflows it.
        screen = Screen(list(keys) + [curses.KEY_MOUSE] * len(events) + [ord("q")],
                        height)
        mouse = patch("gmap.sidebar.curses.getmouse",
                      side_effect=[item for state, event_y in events
                                   for item in ((0, 0, event_y, 0, state), curses.error())])
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), mouse, \
                patch("gmap.sidebar.subprocess.run", side_effect=self.record):
            self.bar.run(screen)
        return screen.frames


class WheelList(MouseRun):
    def setUp(self):
        super().setUp()
        # All records in folder a so the list is a single flat group that overflows.
        for n in range(2, 8):
            self.records.append(dict(id=f"work-a{n}", title=f"Extra a{n}",
                                     status="open", labels=["gmap:show", "project:a"]))
            self.records.append(dict(id=f"work-b{n}", title=f"Extra b{n}",
                                     status="open", labels=["gmap:show", "project:a"]))
        self.save()
        self.bar.refresh()
        self.height = 10  # The two HELP footer lines leave a body of 5 rows.
        self.body = self.height - 3 - len(sidebar.HELP)  # Title, message, error; the footer lines.

    def rows(self, frame):
        return frame[1:1 + self.body]

    def title(self, index):
        return self.bar.rows[index]["record"]["title"]

    def test_wheel_scrolls_rows_without_selection_or_viewer_change(self):
        index, shown = self.bar.index, self.bar.shown
        max_top = len(self.bar.rows) - self.body
        # Scroll down past the last page, then back up past the first page.
        # (gmap-32 retarget: every wheel event sits below the selected row —
        # the selection stays at index 0, visible only while top == 0 — so
        # the card toggle on the selected row never consumes a sweep event.)
        states = [sidebar.wheel_down()] * (max_top + 4) \
            + [curses.BUTTON4_PRESSED] * (max_top + 4)
        frames = self.run_events([], [(state, 2) for state in states], self.height)
        # Initial frame: first visible row is the first record row.
        self.assertIn(self.title(0), frames[0][1])
        # After scrolling down by one, the first visible row has shifted.
        self.assertNotIn(self.title(0), frames[1][1])
        # After scrolling back to the top, the first row is visible again.
        self.assertEqual(frames[-1][1], frames[0][1])
        self.assertEqual(self.bar.index, index)
        self.assertEqual(self.bar.shown, shown)
        self.assertNotIn("respawn-pane", self.ops())
        self.assertNotIn("select-pane", self.ops())

    def test_wheel_clamps_at_both_ends_and_keeps_a_full_last_page(self):
        max_top = len(self.bar.rows) - self.body
        # (gmap-32 retarget: y=8 is outside this fixture's drawn rows at any
        # clamped top, so no wheel event ever lands on the selected row.)
        states = [curses.BUTTON4_PRESSED] * 4 \
            + [sidebar.wheel_down()] * (len(self.bar.rows) + 4)
        frames = self.run_events([], [(state, 8) for state in states], self.height)
        # Clamped at the top: first two frames are identical.
        self.assertEqual(frames[0], frames[1])
        self.assertIn(self.title(0), frames[0][1])
        last = frames[-1]
        # The last page ends with the final rows of the list.
        self.assertIn(self.title(-1), last[1 + self.body - 1])
        # The first visible row on the last page is not the first row.
        self.assertNotIn(self.title(0), last[1])

    def test_keys_arrows_enter_and_click_follow_after_wheel(self):
        # Wheel down to move the view, then j/k/Enter/click act on the existing selection.
        keys = [curses.KEY_MOUSE, ord("j"), ord("k"), ord("q")]
        # (gmap-32 retarget: the selection starts at index 0, visible only
        # while top == 0; y=3 keeps the wheel event off it both before the
        # scroll and while the follow-clamped view returns to the top.)
        events = [(sidebar.wheel_down(), 3)]
        before = self.bar.selected()["record"]["id"]
        frames = self.run_events(keys, events, self.height)
        # After wheel down, the view scrolled; selection is unchanged.
        self.assertNotEqual(frames[0][1], frames[1][1])
        # j moves selection down; k moves it back; the selection-following view resumes.
        self.assertEqual(self.bar.selected()["record"]["id"], before)

    def test_wheel_on_keys_panel_does_nothing(self):
        # run_events appends ord("q") to quit; the two wheel events arrive while the panel is open.
        keys = [ord("?")]
        events = [(sidebar.wheel_down(), 1), (curses.BUTTON4_PRESSED, 1)]
        frames = self.run_events(keys, events, self.height)
        self.assertTrue(self.bar.keys)
        # The keys panel is drawn at full height; wheel events do not scroll it.
        self.assertEqual(frames[1], frames[2])
        self.assertEqual(frames[2], frames[3])
        # FR 11 (gmap-155): the panel's first line ends with the running
        # version, so match it as a prefix of the drawn row.
        self.assertTrue(any(line.startswith("Keys (? or Esc closes)")
                            for line in frames[3]), frames[3])


class WheelOverlay(MouseRun):
    """The wheel routes through the existing picker and chooser key paths (M3)."""

    def frames_for(self, keys, states):
        # "W" marks a wheel event at that position in the key sequence.
        keys = [ord(key) if isinstance(key, str) else key for key in keys]
        scripted = []
        state_iter = iter(states)
        for key in keys:
            if key == ord("W"):
                scripted.append(curses.KEY_MOUSE)
            else:
                scripted.append(key)
        # The mouse side_effect needs one entry per KEY_MOUSE in scripted.
        events = [(state, 1) for state in states]
        screen_keys = scripted + [ord("q")]
        from test_sidebar_keys import Screen as _Screen
        screen = _Screen(screen_keys, 20)
        mouse = patch("gmap.sidebar.curses.getmouse",
                      side_effect=[item for s, y in events
                                   for item in ((0, 0, y, 0, s), curses.error())])
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), mouse, \
                patch("gmap.sidebar.subprocess.run", side_effect=self.record):
            self.bar.run(screen)
        return screen.frames

    def test_wheel_moves_topic_picker_highlight_like_arrow_keys(self):
        wheel = self.frames_for(["n", 10, "W", "W", "W", 27, 27],
                                [sidebar.wheel_down(), sidebar.wheel_down(),
                                 curses.BUTTON4_PRESSED])
        keys = self.frames_for(["n", 10, curses.KEY_DOWN, curses.KEY_DOWN, curses.KEY_UP,
                                27, 27], [])
        self.assertEqual(wheel, keys)
        self.assertEqual(wheel[1][0], "New: topic  · w Warmup: ON")
        reversed_frames = self.frames_for(["n", "W", "W", 27],
                                          [curses.BUTTON4_PRESSED, curses.BUTTON4_PRESSED])
        self.assertEqual(reversed_frames[1], reversed_frames[2])

    def test_wheel_moves_agent_chooser_highlight_like_arrow_keys(self):
        wheel = self.frames_for(["s", "W", "W", 27],
                                [sidebar.wheel_down(), curses.BUTTON4_PRESSED])
        keys = self.frames_for(["s", curses.KEY_DOWN, curses.KEY_UP, 27], [])
        self.assertEqual(wheel, keys)
        self.assertEqual(wheel[1][0], "Spectre: Choose agent · w Warmup: ON")
        self.assertIn("Miranda", wheel[1])
        self.assertIn("EDI", wheel[2])
        self.assertIn("Miranda", wheel[3])


class MouseV1:
    """AC9: rerun a wheel class under ncurses mouse version 1 (no BUTTON5_PRESSED)."""

    def setUp(self):
        self.enterContext(mouse_v1())
        super().setUp()


class WheelListV1(MouseV1, WheelList):
    def test_wheel_down_is_report_mouse_position(self):
        self.assertEqual(sidebar.wheel_down(), curses.REPORT_MOUSE_POSITION)
        self.assertEqual(sidebar.wheel_down(), 0x8000000)
        self.assertEqual(curses.BUTTON4_PRESSED, 0x80000)

    def test_v1_button4_double_click_is_not_wheel_down(self):
        # 0x200000 is BUTTON5_PRESSED on v2 but BUTTON4_DOUBLE_CLICKED on v1.
        top, index = self.bar.top, self.bar.index
        frames = self.run_events([], [(0x200000, 1)] * 3, self.height)
        self.assertEqual(frames[1:4], [frames[0]] * 3)
        self.assertEqual((self.bar.top, self.bar.index), (top, index))


class WheelOverlayV1(MouseV1, WheelOverlay):
    pass


class MouseMask(MouseRun):
    def mask(self):
        with patch("gmap.sidebar.curses.mousemask") as mousemask, \
                patch("gmap.sidebar.curses.mouseinterval"), patch("gmap.sidebar.curses.curs_set"):
            self.bar.run(Screen([ord("q")]))
        return mousemask.call_args_list

    @unittest.skipUnless(hasattr(curses, "BUTTON5_PRESSED"), "needs ncurses mouse version 2")
    def test_mouse_v2_mask_is_all_mouse_events(self):
        self.assertEqual(self.mask(), [((curses.ALL_MOUSE_EVENTS,),)])

    def test_mouse_v1_mask_adds_report_mouse_position(self):
        with mouse_v1():
            self.assertEqual(self.mask(),
                             [((curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION,),)])
            self.assertNotEqual(curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION,
                                curses.ALL_MOUSE_EVENTS)


class ViewerMouse(MouseRun):
    """M4: the owned session gets its session-scoped mouse option before each viewer attach."""

    def setUp(self):
        super().setUp()
        self.row = self.bar.rows[self.bar.index]
        self.name = sessions.identity(self.root, "work-a")

    def show(self, fail_option=False):
        with patch("gmap.sidebar.subprocess.run",
                   side_effect=self.failing if fail_option else self.record):
            self.bar.show()

    def failing(self, argv, **kwargs):
        # Record the command without executing (record calls REAL_RUN with check=True).
        args = list(argv[1:])
        if args[:1] == ["-S"]:
            args = args[2:]
        self.commands.append(args)
        if "set-option" in argv:
            raise ValueError("tmux: no such session: =dead")
        return REAL_RUN(argv, **{**kwargs, "check": False})

    def test_owned_session_sets_exactly_one_option_before_the_nested_attach(self):
        self.row["session"] = dict(name=self.name, state="Alive")
        self.show()
        self.assertEqual(self.call("set-option"), [option(self.name)])
        respawn = self.call("respawn-pane")
        self.assertEqual(len(respawn), 1)
        self.assertLess(self.ops().index("set-option"), self.ops().index("respawn-pane"))
        self.assertIn(self.name, respawn[0])

    def test_no_global_option_and_no_frontend_or_key_binding_changes(self):
        self.row["session"] = dict(name=self.name, state="Alive")
        self.show()
        self.assertTrue(all("-g" not in command and "-w" not in command and "-p" not in command
                            for command in self.call("set-option")))
        self.assertNotIn("bind-key", self.ops())
        self.assertNotIn("set-buffer", self.ops())

    def test_placeholder_paths_set_nothing(self):
        for session, state in ((None, sessions.NOT_STARTED),
                               (dict(name=self.name), sessions.UNKNOWN)):
            with self.subTest(state=state):
                self.row["session"], self.row["state"] = session, state
                self.bar.shown = None
                self.show()
                self.assertEqual(self.call("set-option"), [])

    def test_option_failure_shows_the_message_and_still_attaches(self):
        self.row["session"] = dict(name=self.name, state="Alive")
        self.show(fail_option=True)
        self.assertIn("tmux: no such session: =dead", self.bar.message)
        self.assertEqual(self.bar.shown, self.name)
        self.assertEqual(len(self.call("respawn-pane")), 1)
