"""gmap-73 / FR 23 (AC0-r3): the E2E layer also runs on the pinned fixture.

The unit layer proves the same rows in tests/unit/test_config_pin.py; this
file repeats them under `discover -s tests/e2e`, whose import shape differs
(tests.fixtures arrives as tests.fixtures while the module itself loads
top-level), so the pin must be proven per layer, not assumed from one.
Unconditional: the FR 23 pin never skips."""
import subprocess
import sys
from pathlib import Path
from unittest import TestCase

from gmap import sessions
from tests.fixtures import FIXTURE_CONFIG_HOME, Fixture

PROBE = ("import sys; sys.path.insert(0, "
         + repr(str(Path(__file__).resolve().parents[2] / "src"))
         + "); from gmap import sessions; print(sessions.config_path())")


class ConfigPinE2EInProcess(TestCase):
    """AC0-r3 for AC0-r1: in-process under the e2e discovery command."""

    def test_config_path_is_the_fixture_file(self):
        expected = FIXTURE_CONFIG_HOME / "gmap" / "config.toml"
        self.assertEqual(sessions.config_path(), expected)


class ConfigPinE2ESubprocess(Fixture):
    """AC0-r3 for AC0-r2: a fixture child under the e2e layer."""

    def test_child_with_fixture_env_prints_the_pinned_path(self):
        result = subprocess.run([sys.executable, "-c", PROBE], cwd=self.root,
                                env=self.env, capture_output=True, text=True,
                                timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        expected = FIXTURE_CONFIG_HOME / "gmap" / "config.toml"
        self.assertEqual(result.stdout.strip(), str(expected))
