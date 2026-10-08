import curses
from unittest.mock import patch
from fixtures import Fixture
from gmap import sessions, sidebar


class Screen:
    """Fake curses window: records each drawn frame and replays scripted keys."""
    def __init__(self, keys, height=20, width=sidebar.WIDTH):
        self.keys, self.height, self.width = list(keys), height, width
        self.lines, self.attrs, self.frames, self.reversed = {}, {}, [], []

    def erase(self):
        self.lines, self.attrs = {}, {}

    def getmaxyx(self):
        return self.height, self.width

    def addnstr(self, y, x, text, n, attr=0):
        self.lines[y], self.attrs[y] = text[:n], attr

    def refresh(self):
        self.frames.append([self.lines.get(y, "") for y in range(self.height)])
        self.reversed.append([y for y, attr in self.attrs.items() if attr == curses.A_REVERSE])

    def getch(self):
        return self.keys.pop(0)


class SidebarKeys(Fixture):
    def setUp(self):
        super().setUp()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)

    def run_keys(self, *keys, mouse_y=2):
        screen = Screen([ord(k) if isinstance(k, str) else k for k in keys])
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), \
                patch("gmap.sidebar.curses.getmouse",
                      return_value=(0, 0, mouse_y, 0, curses.BUTTON1_CLICKED)):
            self.bar.run(screen)
        self.reversed = screen.reversed
        return screen.frames

    def body(self, frame):
        return frame[1:1 + len(sidebar.KEYS)]

    def test_footer_advertises_keys(self):
        self.assertEqual(sidebar.HELP, "Enter open n New c Claude x Codex s Spectre ? Keys q Quit")
        frame = self.run_keys("q")[0]
        self.assertEqual(frame[-1], sidebar.HELP)

    def test_question_mark_toggles_panel_and_escape_closes(self):
        frames = self.run_keys("?", "?", "?", 27, "q")
        rows = self.body(frames[0])
        self.assertEqual(rows[:2], ["a/", "  work-a Current A [open] Not started"])
        self.assertEqual(self.body(frames[1]), sidebar.KEYS)
        self.assertEqual(frames[1][-1], sidebar.HELP)
        self.assertEqual(self.body(frames[2]), rows)
        self.assertEqual(self.body(frames[3]), sidebar.KEYS)
        self.assertEqual(self.body(frames[4]), rows)

    def test_other_keys_and_click_close_panel_and_act(self):
        frames = self.run_keys("?", "j", "?", curses.KEY_MOUSE, "?", "q")
        self.assertEqual(self.body(frames[1]), sidebar.KEYS)
        self.assertNotIn(sidebar.KEYS[0], frames[2])
        self.assertEqual(frames[2][4], "  work-b Current B [in_progress] Not started")
        self.assertEqual(self.reversed[2], [4])  # j moved the selection to work-b.
        self.assertEqual(self.body(frames[3]), sidebar.KEYS)
        self.assertNotIn(sidebar.KEYS[0], frames[4])
        self.assertEqual(self.reversed[4], [2])  # The click on row 2 selected work-a.
        self.assertEqual(self.bar.selected()["record"]["id"], "work-a")
        self.assertEqual(self.body(frames[5]), sidebar.KEYS)  # q quits with the panel open.
        self.assertTrue(self.bar.keys)

    def test_keys_fit_sidebar_without_colour(self):
        self.assertIn("Ctrl-b Ctrl-b       send Ctrl-b to work terminal", sidebar.KEYS)
        self.assertTrue(all(len(line) <= sidebar.WIDTH - 1 for line in sidebar.KEYS))
        self.bar.toggle_keys()
        screen = Screen([])
        self.bar.draw(screen)
        self.assertEqual(screen.lines[0], "Galaxy Map")
        self.assertEqual(screen.attrs[0], curses.A_BOLD)
        self.assertEqual([screen.lines[y] for y in range(1, 1 + len(sidebar.KEYS))], sidebar.KEYS)
        self.assertTrue(all(attr == 0 for y, attr in screen.attrs.items() if y))
