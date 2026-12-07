"""A refresh that keeps the selected row keeps the view the wheel scrolled to;
one that loses it follows the new selection again."""
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit.test_filter_hide import drive  # noqa: E402
from test_sidebar_keys import Screen  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402


class KeepScroll(Fixture):
    def setUp(self):
        super().setUp()
        self.records.extend(dict(id=f"work-x{n:02}", title=f"Extra {n:02}", status="open",
                                 labels=["gmap:show", "project:a"]) for n in range(1, 31))
        self.save()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)
        drive(self.bar, "a")

    def first_row(self):
        screen = Screen([], 14)
        self.bar.draw(screen)
        return screen.text(1)

    def test_refresh_keeps_the_wheel_scroll(self):
        top = self.first_row()
        self.bar.wheel(5)
        scrolled = self.first_row()
        self.assertNotEqual(scrolled, top)
        self.bar.filter_rows(self.bar.selected())  # What every tracker re-read ends with.
        self.assertEqual(self.first_row(), scrolled)
        self.bar.wheel(3)
        self.bar.filter_rows(None)  # The selection is gone: follow the new one.
        self.assertEqual(self.first_row(), top)

    def test_selecting_a_visible_row_does_not_scroll(self):
        self.bar.wheel(5)
        scrolled = self.first_row()
        self.bar.select(self.bar.top + 2)  # A click on the third visible row.
        self.assertEqual(self.first_row(), scrolled)
        self.bar.select(len(self.bar.rows) - 1)  # Off screen: scroll just enough.
        self.first_row()
        self.assertEqual(self.bar.top, len(self.bar.rows) - 9)  # 14 lines: 9 rows of body, the last at the bottom.
