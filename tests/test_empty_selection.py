from tests.unit.test_filter_hide import drive
import subprocess
from fixtures import Fixture
from test_sidebar_keys import Screen
from gmap import errlog, sessions, sidebar, tracker


class EmptySelection(Fixture):
    def run_gmap(self, *args):
        result = subprocess.run([self.gmap, *args], cwd=self.root, env=self.env,
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout, result.stderr

    def test_cli_hint_only_when_nothing_selected(self):
        stdout, stderr = self.run_gmap("list")
        self.assertNotIn(tracker.NONE_SELECTED, stdout + stderr)
        stdout, stderr = self.run_gmap()
        self.assertNotIn(tracker.NONE_SELECTED, stdout + stderr)
        self.data["records"] = []
        self.save()
        stdout, stderr = self.run_gmap("list")
        self.assertEqual(stdout, "")
        self.assertIn(tracker.NONE_SELECTED, stderr)
        stdout, stderr = self.run_gmap()
        self.assertIn(tracker.NONE_SELECTED, stderr)
        self.assertNotIn(tracker.NONE_SELECTED, stdout)
        self.assertIn("usage: gmap", stdout)

    def draw(self, bar, height=12, width=30):
        screen = Screen([], height, width)  # Records the lines Sidebar.draw writes, without curses.initscr.
        bar.draw(screen)
        return [screen.text(y) for y in range(height)]

    def test_sidebar_hint_wraps_below_title(self):
        self.data["records"] = []
        self.save()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        drive(bar, "a")  # Legacy scenarios exercise the complete work list.
        lines = self.draw(bar)
        self.assertRegex(lines[0], r"Galaxy Map.*\bshow\b")
        hint = [line for line in lines[1:9] if line]
        self.assertEqual(lines[1:1 + len(hint)], hint)  # No folder heading rows above the hint.
        self.assertGreater(len(hint), 1)
        self.assertTrue(all(len(line) <= 29 for line in lines))
        self.assertEqual(" ".join(hint), tracker.NONE_SELECTED)
        self.data["fail"] = True
        self.save()
        bar.refresh()
        self.assertTrue(bar.error)
        lines = self.draw(bar)
        # gmap-151 (Wanted 2): the single error line ends with the pointer
        # "see " + the log path; the 29-col pane (draw width 28) is too
        # narrow for the whole line even with the head dropped entirely
        # (the pointer alone is ~50+ cells, so "see " + the path cannot
        # fully fit), so the head is truncated and the surviving fragment
        # starts with "see " (the pane math guarantees no more than that
        # plus part of the path).  The legacy head "Refresh failed" is
        # what the old render pinned; it is gone by design.
        self.assertTrue(any("see " in line for line in lines))
        self.assertFalse(any("Refresh failed" in line for line in lines),
                         "the old head is not drawn on screen")
        self.assertNotIn("No work selected", " ".join(lines))

    def test_sidebar_no_hint_with_records(self):
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        drive(bar, "a")  # Legacy scenarios exercise the complete work list.
        self.assertNotIn("No work selected", " ".join(self.draw(bar, width=80)))
