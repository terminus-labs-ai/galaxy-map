"""The opencode preset, inject_flag, its screen signatures and its plugin."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gmap import harnesses, hook, sessions

FOOTER = "  /tmp/work                     18.1K (2%) · 99% cache  ctrl+p commands\n"
BUSY = "   ⬝⬝⬝⬝⬝⬝⬝⬝ esc interrupt        18.1K (2%) · 99% cache  ctrl+p commands\n"
PERMISSION = "  ┃\n  ┃  △ Permission required\n  ┃\n  ┃  $ touch x\n  ┃\n"
QUESTION = "  ┃  Red or blue?\n  ┃\n  ┃  1. Red\n  ┃\n  ┃  ↑↓ select  enter submit  esc dismiss\n  ┃\n"


class OpenCode(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        patcher = patch.dict(os.environ, XDG_CONFIG_HOME=temp.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.path = Path(temp.name) / "gmap" / "config.toml"
        self.path.parent.mkdir()

    def load(self, text):
        self.path.write_text(text)
        return harnesses.load()

    def test_preset_passes_the_briefing_through_its_flag(self):
        _, registry, warnings = self.load("[harness.opencode]\n")
        self.assertEqual(warnings, [])
        self.assertEqual((registry["opencode"]["label"], registry["opencode"]["key"]), ("OpenCode", "o"))
        self.assertEqual(sessions.native_command("opencode", {"id": "w"}, brief="hi there"),
                         ["opencode", "--standalone", "--prompt", "hi there"])
        self.assertEqual(sessions.native_command("opencode", {"id": "w"}), ["opencode", "--standalone"])

    def test_inject_flag_is_open_to_any_harness_and_validated(self):
        table = '[harness.devin]\nkey = "d"\ncommand = ["devin"]\ninject = "argv"\ninject_flag = '
        self.load(table + '"-i"\n')
        self.assertEqual(sessions.native_command("devin", {"id": "w"}, brief="hi"), ["devin", "-i", "hi"])
        _, registry, warnings = self.load(table + '""\n')
        self.assertEqual((registry, warnings),
                         ({}, ["harness: devin: inject_flag must be a non-empty string"]))

    def test_screen_states(self):
        _, registry, _ = self.load("[harness.opencode]\n")
        for screen, state in ((FOOTER, "idle"), (BUSY, "running"), (PERMISSION, "blocked"),
                              (QUESTION, "blocked"), ("booting\n", "running"),
                              ("we said Permission required earlier\n" + FOOTER, "idle")):
            self.assertEqual(sessions.classify_activity("opencode", screen, registry), state, screen)

    def test_plugin_carries_the_quoted_executable(self):
        path = '/opt/my "tools"/gmap'
        source = hook.opencode_plugin(path)
        self.assertIn(f"const GMAP = {json.dumps(path)}\n", source)
        self.assertNotIn("@GMAP@", source)

    def test_hooks_command_prints_each_block(self):
        def run(*args):
            return subprocess.run([sys.executable, "-m", "gmap.cli", "hooks", *args],
                                  capture_output=True, text=True, check=True).stdout
        self.assertIn('id: "gmap.activity"', run("opencode"))
        self.assertEqual(run(), run("claude"))
        self.assertIn("SessionStart", json.loads(run())["hooks"])


if __name__ == "__main__":
    unittest.main()
