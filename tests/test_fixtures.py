from fixtures import Fixture
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import TestCase
from unittest.mock import Mock, patch
from gmap import sessions, sidebar
from tests.unit.test_row_format import Screen

USER_MANAGER = (sys.platform == "linux" and shutil.which("systemctl")
                and shutil.which("systemd-run")
                and subprocess.run(["systemctl", "--user", "show", "-p", "Version"],
                                   capture_output=True).returncode == 0)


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


@unittest.skipUnless(USER_MANAGER, "needs a reachable systemd user manager")
class FixtureScopeCleanup(Fixture):
    """gmap-24: teardown stops and unloads the transient scopes a real launch
    created, so runs leave no units in the developer's user manager."""

    def systemd(self, *args):
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)

    def listed(self, unit):
        lines = self.systemd("list-units", "--all", "--no-legend", "--plain", unit).stdout
        return [fields[0] for line in lines.splitlines() for fields in [line.split()] if fields]

    def wait_loaded(self, unit, present):
        deadline = time.monotonic() + 5
        while (unit in self.listed(unit)) != present:
            if time.monotonic() >= deadline:
                self.fail(("scope never loaded: " if present else "scope never unloaded: ") + unit)
            time.sleep(0.05)

    def scope(self, unit):
        """A real transient scope that stays until stopped (the systemd-run
        client lives with the test; the client kill is the test's own)."""
        client = subprocess.Popen(
            ["systemd-run", "--user", "--scope", "--unit=" + unit, "sleep", "60"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(client.kill)
        self.wait_loaded(unit, True)
        return unit

    def test_reset_scopes_stops_and_unloads_this_roots_scope(self):
        # The exact unit name a real launch of this root makes.
        unit = self.scope(sessions.scope_unit(sessions.identity(self.root, "work-a")))
        self.reset_scopes()
        self.wait_loaded(unit, False)

    def test_reset_scopes_leaves_other_identities_running(self):
        unit = self.scope("gmap-24-foreign-" + os.urandom(6).hex() + ".scope")
        self.reset_scopes()
        self.assertIn(unit, self.listed(unit))
        self.systemd("stop", unit)
