"""Executable readiness checks, not cockpit acceptance tests."""
import importlib
import pathlib
import subprocess
import tempfile
import time
import unittest


class EnvironmentReadiness(unittest.TestCase):
    def test_package_and_required_libraries_import(self):
        for module in ("gmap", "yaml", "curses"):
            with self.subTest(module=module):
                importlib.import_module(module)

    def test_private_tmux_retains_exited_output(self):
        with tempfile.TemporaryDirectory(prefix="gmap-readiness-") as tmp:
            socket = str(pathlib.Path(tmp) / "tmux.sock")

            def tmux(*args, check=True):
                return subprocess.run(
                    ["tmux", "-f", "/dev/null", "-S", socket, *args], check=check,
                    capture_output=True, text=True, timeout=5,
                )

            try:
                tmux("new-session", "-d", "-s", "fixture", "sleep 30")
                tmux("set-option", "-w", "-t", "fixture:0", "remain-on-exit", "on")
                tmux("respawn-pane", "-k", "-t", "fixture:0.0",
                     "echo GMAP_READINESS_OUTPUT; read fixture_input; exit 0")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    output = tmux("capture-pane", "-p", "-t", "fixture:0.0").stdout
                    if "GMAP_READINESS_OUTPUT" in output:
                        break
                    time.sleep(0.05)
                self.assertIn("GMAP_READINESS_OUTPUT", output, "fixture did not become ready")
                tmux("send-keys", "-t", "fixture:0.0", "Enter")
                deadline = time.monotonic() + 3
                while time.monotonic() < deadline:
                    dead = tmux("display-message", "-p", "-t", "fixture:0.0",
                                "#{pane_dead}").stdout.strip()
                    if dead == "1":
                        break
                    time.sleep(0.05)
                self.assertEqual(dead, "1", "fixture process did not exit")
                # The exit banner can move retained output into pane history.
                output = tmux("capture-pane", "-p", "-S", "-", "-t", "fixture:0.0").stdout
                self.assertIn("GMAP_READINESS_OUTPUT", output)
            finally:
                tmux("kill-server", check=False)
            result = tmux("list-sessions", check=False)
            self.assertNotEqual(result.returncode, 0, "fixture server remained alive")
