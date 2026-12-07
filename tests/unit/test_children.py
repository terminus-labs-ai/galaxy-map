"""A row whose bead has children shows ▸; → or a click on it lists the
children under it (▾), ← hides them, from a child too.  Children sort by
status then ID, closed ones gray, and a child with a session shows its state.

Boundaries substituted: the tracker (fixture `bd`), tmux (a private socket
server) and the curses terminal (the scripted Screen).
"""
import curses
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit.test_filter_hide import drive  # noqa: E402
from gmap import sessions, sidebar, tracker  # noqa: E402

KIDS = [("work-a.3", "Third", "closed"), ("work-a.10", "Tenth", "open"),
        ("work-a.2", "Second", "in_progress"), ("work-a.1", "First", "open")]


class Children(Fixture):
    def setUp(self):
        super().setUp()
        self.records.extend(dict(id=i, title=t, status=s, parent="work-a", labels=["project:a"])
                            for i, t, s in KIDS)
        self.save()
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, self.viewer)
        drive(self.bar, "a")  # show: work-b (in progress) then work-a.

    def ids(self):
        return [row["record"]["id"] for row in self.bar.rows]

    def line(self, frame, work_id):
        return next(text for text in frame if work_id in text)

    def test_children_map_reads_every_status(self):
        kids = tracker.children(self.root)
        self.assertEqual(sorted(r["id"] for r in kids["work-a"]), sorted(i for i, _, _ in KIDS))
        self.assertNotIn("work-b", kids)

    def test_right_opens_and_left_closes_from_a_child(self):
        frames = drive(self.bar, "j")  # Select work-a.
        self.assertEqual(self.line(frames[-1], "work-a")[9], "▸")
        self.assertEqual(self.line(frames[-1], "work-b")[9], " ")  # No children, no marker.
        frames = drive(self.bar, curses.KEY_RIGHT)
        # In progress, then open by ID with numbers as numbers, closed last.
        self.assertEqual(self.ids(), ["work-b", "work-a", "work-a.2", "work-a.1", "work-a.10",
                                      "work-a.3"])
        frame = frames[-1]
        self.assertEqual(self.line(frame, "Current A")[9], "▾")
        self.assertEqual(self.line(frame, "Second")[9], "├")
        self.assertEqual(self.line(frame, "Third")[9], "└")
        self.assertEqual(self.line(frame, "Second")[13], "◐")
        drive(self.bar, "j", "j")  # Down to a child.
        self.assertEqual(self.bar.selected()["record"]["id"], "work-a.1")
        drive(self.bar, curses.KEY_LEFT)
        self.assertEqual(self.ids(), ["work-b", "work-a"])
        self.assertEqual(self.bar.selected()["record"]["id"], "work-a")

    def test_click_on_the_marker_toggles_and_elsewhere_only_selects(self):
        def click(x, y):
            screen_keys = [curses.KEY_MOUSE, ord("q")]
            from test_sidebar_keys import Screen
            events = [(0, x, y, 0, curses.BUTTON1_PRESSED), curses.error()]
            with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                    patch("gmap.sidebar.curses.curs_set"), \
                    patch("gmap.sidebar.curses.getmouse", side_effect=events):
                self.bar.run(Screen(screen_keys, 24))
        click(20, 2)  # The title of work-a: select only.
        self.assertEqual(self.ids(), ["work-b", "work-a"])
        self.assertEqual(self.bar.selected()["record"]["id"], "work-a")
        click(sidebar.TOPIC_CELLS - 1, 2)  # Its ▸.
        self.assertEqual(len(self.ids()), 6)
        click(sidebar.TOPIC_CELLS - 1, 2)  # Its ▾.
        self.assertEqual(self.ids(), ["work-b", "work-a"])

    def test_closed_child_title_is_gray_and_a_child_session_shows(self):
        next(r for r in self.records if r["id"] == "work-a.1")["labels"].append("gmap:show")
        self.save()
        self.cli("start", "work-a.1", "--harness", "claude")
        self.bar = sidebar.Sidebar(self.root, self.viewer)
        drive(self.bar, "a")
        index = self.ids().index("work-a")
        self.bar.select(index)
        screen = drive(self.bar, curses.KEY_RIGHT, capture=True)
        rows = {row["record"]["id"]: (y, row) for y, row in enumerate(self.bar.rows)
                if row.get("child")}
        self.assertEqual(rows["work-a.1"][1]["state"], "Alive")  # Its held row's session.
        y = rows["work-a.3"][0] + 1  # Row 0 is the title.
        x = screen.text(y).index("Third")
        self.assertNotIn(curses.A_BOLD, {attr & curses.A_BOLD for _, attr in screen.cells[y][x:x + 5]})
