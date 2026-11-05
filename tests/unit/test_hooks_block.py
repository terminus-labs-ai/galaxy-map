"""gmap-98: the `gmap hooks` install block (hook-activity spec increment 1, AC4).

`hook.block()` is pure and is called directly.  `gmap hooks` runs as a real
subprocess of the installed executable, from a directory with no `.beads`,
with HOME pointed at an empty directory, so a file written to the cwd, HOME
(say ~/.claude/settings.json) or the fixture's temp tree is caught.
"""
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from gmap import hook  # noqa: E402

# FR 1 table order; FR 4 gives every one of them an entry.
FR1_EVENTS = ["SessionStart", "UserPromptSubmit", "PostToolUse", "PostToolUseFailure",
              "PermissionRequest", "PreToolUse", "Stop"]
MATCHER = "AskUserQuestion|ask_user_question"


def expected_block(quoted):
    """The FR 4 block, written out by hand for an already shell-quoted path."""
    hooks = {}
    for event in FR1_EVENTS:
        entry = {"hooks": [{"type": "command", "command": quoted + " hook " + event}]}
        if event == "PreToolUse":
            entry["matcher"] = MATCHER
        hooks[event] = [entry]
    return {"hooks": hooks}


class HooksBlock(Fixture):

    # -- AC4: hook.block() -----------------------------------------------------

    def test_ac4_block_has_exactly_the_seven_events_with_their_commands(self):
        block = hook.block("/usr/local/bin/gmap")
        self.assertEqual(list(block), ["hooks"])
        self.assertEqual(list(block["hooks"]), FR1_EVENTS)
        for event in FR1_EVENTS:
            with self.subTest(event=event):
                entries = block["hooks"][event]
                self.assertIsInstance(entries, list)
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["hooks"], [
                    {"type": "command", "command": "/usr/local/bin/gmap hook " + event}])
        self.assertEqual(block, expected_block("/usr/local/bin/gmap"))

    def test_ac4_only_pretooluse_has_the_ask_matcher(self):
        block = hook.block("/usr/local/bin/gmap")
        self.assertEqual(block["hooks"]["PreToolUse"][0]["matcher"], MATCHER)
        for event in FR1_EVENTS:
            if event != "PreToolUse":
                with self.subTest(event=event):
                    self.assertNotIn("matcher", block["hooks"][event][0])
        self.assertEqual(sorted(block["hooks"]["PreToolUse"][0]), ["hooks", "matcher"])

    def test_ac4_path_with_a_space_is_shell_quoted(self):
        block = hook.block("/Users/a b/gmap")
        for event in FR1_EVENTS:
            with self.subTest(event=event):
                command = block["hooks"][event][0]["hooks"][0]["command"]
                self.assertEqual(command, "'/Users/a b/gmap' hook " + event)
                self.assertEqual(shlex.split(command), ["/Users/a b/gmap", "hook", event])

    # -- AC4: `gmap hooks` -----------------------------------------------------

    def test_ac4_gmap_hooks_prints_the_block_with_its_absolute_path(self):
        elsewhere = Path(self.temp.name) / "elsewhere"
        home = Path(self.temp.name) / "home"
        elsewhere.mkdir()
        home.mkdir()
        self.assertFalse((elsewhere / ".beads").exists())
        before = sorted(os.listdir(self.temp.name))
        # A relative invocation: the printed path must still be absolute.
        relative = os.path.relpath(self.gmap, elsewhere)
        self.assertFalse(os.path.isabs(relative))
        result = subprocess.run([relative, "hooks"], cwd=elsewhere,
                                env=dict(self.env, HOME=str(home)),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        printed = json.loads(result.stdout)
        self.assertIsInstance(printed, dict)
        self.assertIn("hooks", printed)
        for event in FR1_EVENTS:
            with self.subTest(event=event):
                command = printed["hooks"][event][0]["hooks"][0]["command"]
                path = shlex.split(command)[0]
                self.assertTrue(os.path.isabs(path), command)
                self.assertEqual(path, self.gmap)
        self.assertEqual(printed, expected_block(shlex.quote(self.gmap)))
        # FR 4: writes no file and needs no tracker root (the fixture `bd`
        # would leave reads.log in the cwd).
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertEqual(os.listdir(home), [])
        self.assertEqual(sorted(os.listdir(self.temp.name)), before)
