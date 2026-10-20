from fixtures import Fixture
import os
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import Mock, patch
from gmap import sessions, sidebar
from tests.unit.test_row_format import Screen


class FixtureTempdirIsolation(Fixture):
    def test_locks_land_inside_the_test_own_temporary_directory(self):
        self.assertEqual(tempfile.gettempdir(), self.temp.name)
        self.assertEqual(self.env["TMPDIR"], self.temp.name)
        with sessions.controller(self.root):
            lock = (Path(self.temp.name) / f"gmap-{os.getuid()}"
                    / sessions.identity(self.root, "controller"))
            self.assertTrue(lock.exists())

    def test_temporary_directory_is_its_own_real_path(self):
        self.assertEqual(self.temp.name, os.path.realpath(self.temp.name))
        self.assertEqual(self.root, self.root.resolve())


class FixtureTmuxIsolation(TestCase):
    def test_inherited_tmux_environment_is_removed_and_restored(self):
        inherited = {"TMUX": "/tmp/host-tmux,123,0", "TMUX_PANE": "%999",
                     "TMUX_TMPDIR": "/tmp/host-tmux-dir"}
        with patch.dict(os.environ, inherited):
            fixture = Fixture()
            try:
                fixture.setUp()
                for key in inherited:
                    self.assertNotIn(key, fixture.env)
                    self.assertNotIn(key, os.environ)
                self.assertEqual(fixture.env["GMAP_TMUX_SOCKET"],
                                 str(Path(fixture.temp.name) / "tmux.sock"))
            finally:
                fixture.doCleanups()
            for key, value in inherited.items():
                self.assertEqual(os.environ[key], value)


class ScreenInputIsolation(TestCase):
    def test_scripted_keys_record_frames_but_exhaustion_records_nothing(self):
        screen = Screen(["h", "q"])
        self.assertEqual(screen.get_wch(), "h")
        self.assertEqual(screen.getch(), ord("q"))
        self.assertEqual(len(screen.frames), 2)
        for _ in range(3):
            with self.assertRaisesRegex(AssertionError, "Scripted screen input exhausted"):
                screen.get_wch()
        self.assertEqual(len(screen.frames), 2)

    def test_failed_detach_cannot_loop_after_scripted_quit(self):
        bar = sidebar.Sidebar.__new__(sidebar.Sidebar)
        bar.root = Path("/tmp/unused-gmap-fixture")
        bar.draw = Mock()
        bar.agent_choice = None
        bar.confirm = None
        bar.picker_key = Mock(return_value=False)
        screen = Screen(["q"])
        with patch.dict(os.environ, TMUX_PANE="%999"), \
                patch("gmap.sidebar.detach_frontend", side_effect=ValueError("no frontend")) as detach, \
                patch("gmap.sidebar.curses.mousemask"), \
                patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"):
            with self.assertRaisesRegex(AssertionError, "Scripted screen input exhausted"):
                bar.run(screen)
        detach.assert_called_once()
        self.assertEqual(bar.message, "no frontend")
        self.assertEqual(len(screen.frames), 1)
