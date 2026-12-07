"""P0 beads show a red ⚑ and P1 a yellow one in the row's first cell; others
leave it blank.  Without color P1 shows ⚐ so the two still differ."""
import curses
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit.test_filter_hide import drive  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402


class PriorityFlag(Fixture):
    def setUp(self):
        super().setUp()
        for record, priority in zip(self.records, (0, 1)):
            record["priority"] = priority
        self.records.append(dict(id="work-c", title="Calm C", status="open", priority=2,
                                 labels=["gmap:show", "project:a"]))
        self.save()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)

    def flags(self, colors):
        with patch("gmap.sidebar.curses.has_colors", return_value=colors), \
                patch("gmap.sidebar.curses.start_color"), \
                patch("gmap.sidebar.curses.use_default_colors"), \
                patch("gmap.sidebar.curses.init_pair"), \
                patch("gmap.sidebar.curses.color_pair", side_effect=lambda n: n << 8), \
                patch.object(curses, "COLORS", 256, create=True):
            screen = drive(self.bar, "a", capture=True)
        ids = {row["record"]["id"]: y + 1 for y, row in enumerate(self.bar.rows)}
        return {i: (screen.text(y)[0], screen.cells[y][0][1]) for i, y in ids.items()}

    def test_flags_by_priority_with_and_without_color(self):
        colored = self.flags(True)
        p0, p1 = (next(r for r in self.records if r.get("priority") == n)["id"] for n in (0, 1))
        self.assertEqual(colored[p0][0], "⚑")
        self.assertEqual(colored[p1][0], "⚑")
        self.assertNotEqual(colored[p0][1], colored[p1][1])  # Red and yellow pairs.
        self.assertEqual(colored["work-c"][0], " ")
        plain = self.flags(False)
        self.assertEqual((plain[p0][0], plain[p1][0], plain["work-c"][0]), ("⚑", "⚐", " "))
