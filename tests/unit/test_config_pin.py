"""gmap-73 / FR 23: the suite pins its own gmap config (XDG_CONFIG_HOME).

AC0-r1: in-process code sees the fixture config path, never the real home.
AC0-r2: a Fixture spawns a child with self.env and the child sees it too.
AC0-r4: a test that sets its own XDG_CONFIG_HOME keeps it over the pin."""
import os
import subprocess
import sys
from pathlib import Path
from unittest import TestCase

from gmap import sessions
from tests.fixtures import FIXTURE_CONFIG_HOME, Fixture


class ConfigPinInProcess(TestCase):
    """AC0-r1: a plain unit test, no Fixture base, sees the pinned path."""

    def test_config_path_is_the_fixture_file(self):
        expected = FIXTURE_CONFIG_HOME / "gmap" / "config.toml"
        self.assertEqual(sessions.config_path(), expected)

    def test_config_path_is_not_the_real_home(self):
        real_home_config = Path.home() / ".config" / "gmap" / "config.toml"
        self.assertNotEqual(sessions.config_path(), real_home_config)


class ConfigPinSubprocess(Fixture):
    """AC0-r2: a child spawned with self.env prints the fixture path."""

    def test_child_with_fixture_env_prints_the_pinned_path(self):
        probe = ("import sys; sys.path.insert(0, "
                 + repr(str(Path(__file__).resolve().parents[2] / "src"))
                 + "); from gmap import sessions; print(sessions.config_path())")
        result = subprocess.run([sys.executable, "-c", probe], cwd=self.root,
                                env=self.env, capture_output=True, text=True,
                                timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = FIXTURE_CONFIG_HOME / "gmap" / "config.toml"
        self.assertEqual(result.stdout.strip(), str(expected))


class ConfigPinYieldsToOwnDir(Fixture):
    """AC0-r4: a test that sets its own XDG_CONFIG_HOME wins over the pin."""

    def setUp(self):
        super().setUp()
        # The pin is in force while this test's own setUp runs, exactly as in
        # test_session_scope.py / test_platform_launch.py, which override it
        # right after super().setUp().
        self.assertEqual(os.environ["XDG_CONFIG_HOME"], str(FIXTURE_CONFIG_HOME))
        # Act as a test of that shape: its own dir is in the environment
        # while it runs (Fixture.restore is a cleanup, so it runs after us).
        self.own = Path(self.temp.name) / "own-config-home"
        os.environ["XDG_CONFIG_HOME"] = str(self.own)

    def test_own_dir_survives_the_re_pin(self):
        # While this test's body runs no re-pin fires (the re-pin belongs to
        # setUp, which has finished), so the in-process config is the own dir.
        self.assertEqual(sessions.config_path(), self.own / "gmap" / "config.toml")

    def test_own_dir_reaches_subprocess_env(self):
        # Fixture snapshots self.env before its re-pin, so the child env is
        # rebuilt from the environment the test has set (this is how
        # test_platform_launch.py:48 gets its dir into children).
        self.env["XDG_CONFIG_HOME"] = os.environ["XDG_CONFIG_HOME"]
        self.assertEqual(self.env["XDG_CONFIG_HOME"], str(self.own))
        probe = ("import sys; sys.path.insert(0, "
                 + repr(str(Path(__file__).resolve().parents[2] / "src"))
                 + "); from gmap import sessions; print(sessions.config_path())")
        result = subprocess.run([sys.executable, "-c", probe], cwd=self.root,
                                env=self.env, capture_output=True, text=True,
                                timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(),
                         str(self.own / "gmap" / "config.toml"))
