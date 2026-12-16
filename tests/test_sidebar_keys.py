from tests.unit.test_filter_hide import drive
import curses
import importlib.metadata
from contextlib import ExitStack
from unittest.mock import patch
from fixtures import Fixture
from gmap import sessions, sidebar
from tests.unit.test_row_format import Screen as Cells


def mouse_v1():
    """Simulate ncurses mouse version 1 (the macOS venv's ncurses 6.0): no BUTTON5_*
    constants and the v1 bit layout. On a real v1 curses this changes nothing."""
    stack = ExitStack()
    for name, value in (("BUTTON4_PRESSED", 0x80000), ("REPORT_MOUSE_POSITION", 0x8000000),
                        ("ALL_MOUSE_EVENTS", 0x7ffffff)):
        stack.enter_context(patch.object(curses, name, value))
    for name in [name for name in dir(curses) if name.startswith("BUTTON5_")]:
        stack.enter_context(patch.object(curses, name))
        delattr(curses, name)  # patch.object restores the original on exit.
    return stack


class Screen(Cells):
    """Fake curses window: a cell grid, so rows may be drawn in styled segments.

    Each refresh records the frame as one text line per row (up to the furthest
    column written) and the rows holding any reverse-video cell; keys replay in order."""
    def __init__(self, keys, height=20, width=sidebar.WIDTH):
        super().__init__(keys, height, width)
        self.reversed = []

    def erase(self):
        super().erase()
        self.extent = {}

    clear = erase

    def put(self, y, x, text, attr, advance=True):
        super().put(y, x, text, attr, advance)
        self.extent[y] = max(self.extent.get(y, 0), min(x + len(text), self.width))

    def text(self, y):
        return "".join(ch for ch, _ in self.cells[y][:self.extent.get(y, 0)])

    def refresh(self):
        self.frames.append([self.text(y) for y in range(self.height)])
        self.reversed.append([y for y, row in enumerate(self.cells)
                              if any(attr & curses.A_REVERSE for _, attr in row)])

    def getch(self):
        return self.keys.pop(0)

    get_wch = getch


PANEL = [(f"Keys (? or Esc closes) · gmap {importlib.metadata.version('galaxy-map')}"
          [: sidebar.WIDTH - 1]),
         *sidebar.KEYS[1:]]


class SidebarKeys(Fixture):
    def setUp(self):
        super().setUp()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)
        drive(self.bar, "a")  # Legacy scenarios exercise the complete work list.

    def height(self):
        # The keys panel grows with the icon legend; leave room for all of it plus the footer.
        return max(20, len(sidebar.KEYS) + 6)

    def run_keys(self, *keys, mouse_y=1, state=curses.BUTTON1_CLICKED):
        screen = Screen([ord(k) if isinstance(k, str) else k for k in keys], self.height())
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), \
                patch("gmap.sidebar.curses.getmouse",
                      return_value=(0, 0, mouse_y, 0, state)):
            self.bar.run(screen)
        self.reversed = screen.reversed
        return screen.frames

    def body(self, frame):
        return frame[1:1 + len(sidebar.KEYS)]

    def test_footer_advertises_keys(self):
        self.assertEqual(sidebar.HELP, ["Enter Select n Open v Details ? Keys q Quit", "c Claude x Codex s Spectre"])
        frame = self.run_keys("q")[0]
        self.assertEqual(frame[-2:], sidebar.HELP)

    def test_question_mark_toggles_panel_and_escape_closes(self):
        frames = self.run_keys("?", "?", "?", 27, "q")
        rows = self.body(frames[0])
        # One flat list, no folder heading: in_progress work-b sorts ahead of open work-a.
        self.assertIn("Current B", rows[0])
        self.assertIn("Current A", rows[1])
        self.assertEqual(self.body(frames[1]), PANEL)
        self.assertEqual(frames[1][-2:], sidebar.HELP)
        self.assertEqual(self.body(frames[2]), rows)
        self.assertEqual(self.body(frames[3]), PANEL)
        self.assertEqual(self.body(frames[4]), rows)

    def test_other_keys_and_click_close_panel_and_act(self):
        frames = self.run_keys("?", "j", "?", curses.KEY_MOUSE, "?", "q")
        self.assertEqual(self.body(frames[1]), PANEL)
        self.assertNotIn(sidebar.KEYS[0], frames[2])
        self.assertIn("Current A", frames[2][2])
        self.assertEqual(self.reversed[2], [2])  # j moved the selection to work-a.
        self.assertEqual(self.body(frames[3]), PANEL)
        self.assertNotIn(sidebar.KEYS[0], frames[4])
        self.assertEqual(self.reversed[4], [1])  # The click on row 1 selected work-b.
        self.assertEqual(self.bar.selected()["record"]["id"], "work-b")
        self.assertEqual(self.body(frames[5]), PANEL)  # q quits with the panel open.
        self.assertTrue(self.bar.keys)

    def test_click_selects_row_on_mouse_v1_as_on_v2(self):
        # AC9: without BUTTON5_PRESSED a left click still selects the clicked row.
        for state in (curses.BUTTON1_CLICKED, curses.BUTTON1_PRESSED):
            with self.subTest(state=state):
                self.bar.select(0)
                v2 = self.run_keys(curses.KEY_MOUSE, "q", mouse_y=2, state=state)
                self.bar.select(0)
                with mouse_v1():
                    v1 = self.run_keys(curses.KEY_MOUSE, "q", mouse_y=2, state=state)
                self.assertEqual(self.reversed[1], [2])
                self.assertEqual(self.bar.selected()["record"]["id"], "work-a")
                self.assertEqual(v1, v2)

    def test_keys_fit_sidebar_without_colour(self):
        self.assertIn("Ctrl-b Ctrl-b       send Ctrl-b to work terminal", sidebar.KEYS)
        self.assertTrue(all(len(line) <= sidebar.WIDTH - 1 for line in sidebar.KEYS))
        self.bar.toggle_keys()
        screen = Screen([], self.height())
        self.bar.draw(screen)
        self.assertRegex(screen.text(0), r"Galaxy Map.*\bshow\b")
        self.assertEqual({attr for ch, attr in screen.cells[0] if ch != " "}, {curses.A_BOLD})
        self.assertEqual([screen.text(y) for y in range(1, 1 + len(sidebar.KEYS))], PANEL)
        # Without colour support no colour pair is used anywhere below the title (FR 7).
        self.assertFalse(any(attr & curses.A_COLOR for row in screen.cells[1:] for _, attr in row))
        # Labels stay default, not bold: the label half of each base keys line and the footer words.
        for label in ("select work", "focus its terminal", "back to this sidebar",
                      "send Ctrl-b to work terminal", "recover sidebar window",
                      "start Claude / Codex / Spectre", "pick topic and work to start", "refresh",
                      "quit sidebar; work runs"):
            with self.subTest(label=label):
                rows = [y for y in range(1, screen.height) if screen.text(y)[20:] == label]
                self.assertEqual(len(rows), 1, label)
                self.assertEqual({attr for _, attr in screen.cells[rows[0]][20:]}, {0}, label)
        for word in ("Select", "Open", "Details", "Keys", "Quit", "Claude", "Codex", "Spectre"):
            with self.subTest(footer=word):
                y = next(y for y in (screen.height - 2, screen.height - 1) if word in screen.text(y))
                x = screen.text(y).index(word)
                self.assertEqual({attr for _, attr in screen.cells[y][x:x + len(word)]}, {0}, word)

    def test_click_in_picker_selects_topic(self):
        """Clicking a topic row in the picker selects it and advances to record step."""
        frames = self.run_keys("n", curses.KEY_MOUSE, 27, "q", mouse_y=2)
        self.assertIn("topic", frames[1][0])
        self.assertIn("record", frames[2][0])
        self.assertEqual(self.bar.picker["topic"]["label"], "project:b")

    def test_click_in_picker_selects_record(self):
        """Clicking a record row in the picker selects it and advances to harness step."""
        frames = self.run_keys("n", 10, curses.KEY_MOUSE, "q", mouse_y=2)
        self.assertIn("record", frames[2][0])
        self.assertIn("harness", frames[3][0])
        self.assertEqual(self.bar.picker["record"]["id"], "work-a")

    def test_click_in_agent_chooser_selects_agent(self):
        """Clicking an agent row in the Spectre chooser selects and launches it."""
        frames = self.run_keys("s", curses.KEY_MOUSE, "q", mouse_y=2)
        self.assertIsNone(self.bar.agent_choice)
        self.assertIn("EDI", frames[1][2])

    def test_one_key_mouse_takes_every_queued_event(self):
        """A click's press and release arrive in one read: ncurses returns one
        KEY_MOUSE for both.  Each queued event acts now, not a click late."""
        queue = [(0, 0, 1, 0, curses.BUTTON1_PRESSED), (0, 0, 2, 0, curses.BUTTON1_PRESSED)]
        def getmouse():
            if not queue:
                raise curses.error("no event")
            return queue.pop(0)
        screen = Screen([curses.KEY_MOUSE, ord("q")], self.height())
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), \
                patch("gmap.sidebar.curses.getmouse", side_effect=getmouse):
            self.bar.run(screen)
        self.assertEqual(queue, [])
        self.assertEqual(self.bar.selected()["record"]["id"], "work-a")  # Row 2, the second event.
