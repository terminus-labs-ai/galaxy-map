import subprocess
from fixtures import Fixture
from gmap import sessions, sidebar, tracker


class Screen:
    """Records the lines Sidebar.draw writes, without curses.initscr."""
    def __init__(self, height, width):
        self.height, self.width, self.lines = height, width, {}

    def erase(self):
        self.lines = {}

    def getmaxyx(self):
        return self.height, self.width

    def addnstr(self, y, x, text, n, attr=0):
        self.lines[y] = text[:n]

    def refresh(self):
        pass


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
        screen = Screen(height, width)
        bar.draw(screen)
        return [screen.lines.get(y, "") for y in range(height)]

    def test_sidebar_hint_wraps_below_folders(self):
        self.data["records"] = []
        self.save()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        lines = self.draw(bar)
        self.assertEqual(lines[:3], ["Galaxy Map", "a/", "b/"])
        hint = [line for line in lines[3:9] if line]
        self.assertGreater(len(hint), 1)
        self.assertTrue(all(len(line) <= 29 for line in lines))
        self.assertEqual(" ".join(hint), tracker.NONE_SELECTED)
        self.data["fail"] = True
        self.save()
        bar.refresh()
        self.assertTrue(bar.error)
        lines = self.draw(bar)
        self.assertTrue(any(line.startswith("Refresh failed") for line in lines))
        self.assertNotIn("No work selected", " ".join(lines))

    def test_sidebar_no_hint_with_records(self):
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        self.assertNotIn("No work selected", " ".join(self.draw(bar, width=80)))
