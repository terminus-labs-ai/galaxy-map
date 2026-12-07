"""[quick.<name>]: one key on the work list creates a record in a topic and
starts a harness on it with warmup and a prompt; the row shows at once,
selected, and the session takes the focus.

Boundaries substituted: the tracker (fixture `bd`), the native harnesses
(fixture executables), tmux (a private socket server) and the gmap config
(a per-test XDG_CONFIG_HOME).
"""
import json
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from gmap import harnesses, sessions, sidebar  # noqa: E402

QUICK = '''
[harness.claude]

[harness.codex]

[quick.new]
key = "+"
topic = "a"
harness = "claude"
title = "New problem"
type = "bug"
assignee = "shepard"
labels = ["triage-me"]
prompt = "Ask what the problem is."
'''


class QuickStart(Fixture):
    def setUp(self):
        super().setUp()
        self.config(QUICK)
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")

    def config(self, text):
        home = Path(tempfile.mkdtemp())
        (home / "gmap").mkdir()
        (home / "gmap" / "config.toml").write_text(text)
        old = os.environ["XDG_CONFIG_HOME"]
        os.environ["XDG_CONFIG_HOME"] = self.env["XDG_CONFIG_HOME"] = str(home)
        self.addCleanup(os.environ.__setitem__, "XDG_CONFIG_HOME", old)

    def durable(self):
        return json.loads((self.root / "data.json").read_text())["records"]

    def test_entries_are_validated_and_plus_is_free_on_the_work_list(self):
        keys, registry, _ = harnesses.load()
        quick, warnings = harnesses.load_quick(keys, registry)
        self.assertEqual(list(quick), ["new"])
        self.assertEqual((quick["new"]["key"], quick["new"]["label"]), ("+", "New"))
        self.assertEqual(warnings, [])
        self.config(QUICK + '''
[quick.clash]
key = "c"
topic = "a"
harness = "claude"

[quick.nameless]
key = "z"
harness = "claude"

[quick.ghost]
key = "g"
topic = "a"
harness = "devin"
''')
        quick, warnings = harnesses.load_quick(*harnesses.load()[:2])
        self.assertEqual(list(quick), ["new"])
        self.assertEqual(warnings, ['quick: clash: key "c" is already bound; skipped',
                                    "quick: nameless: topic is required; skipped",
                                    "quick: ghost: harness 'devin' is not configured; skipped"])

    def test_key_creates_in_the_topic_and_launches_with_the_prompt(self):
        with ThreadPoolExecutor(2) as pool:
            bar = sidebar.Sidebar(self.root, self.viewer, runner=pool)
            bar.refresh()
            self.assertIn("+                   New (a)", bar.key_lines)
            bar.actions[ord("+")]()
            self.assertEqual(bar.selected()["reason"], "starting…")  # At once, selected.
            deadline = time.monotonic() + 15
            created = None
            while time.monotonic() < deadline:
                bar.collect()
                created = next((r for r in self.durable() if r["title"] == "New problem"), None)
                if created:
                    launched = sessions.inspect(self.root, created["id"])
                    # The launch reserves the pane with a sleep placeholder and
                    # pauses before the respawn; wait until the pane actually
                    # carries the launch prompt, not merely until it exists.
                    if launched and "Ask what the problem is." in sessions.tmux(
                        "display", "-p", "-t", launched["pane"], "#{pane_start_command}"
                    ):
                        break
                time.sleep(.05)
            self.assertIsNotNone(created)
            self.assertEqual(created["issue_type"], "bug")
            self.assertEqual(created["assignee"], "shepard")
            self.assertEqual(set(created["labels"]),
                             {"project:a", "gmap:show", "gmap:session", "triage-me"})
            session = sessions.inspect(self.root, created["id"])
            self.assertIsNotNone(session)
            pane = sessions.tmux("display", "-p", "-t", session["pane"], "#{pane_start_command}")
            self.assertIn("Ask what the problem is.", pane)

    def test_c_start_takes_the_focus_unless_a_paste_is_pending(self):
        from unittest.mock import patch
        from tests.unit.test_filter_hide import drive
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "a")  # The show view: the fixture's work, no sessions yet.
        bar.select(0)
        with patch.object(bar, "open") as opened:
            bar.actions[ord("c")]()
        self.assertIsNotNone(bar.selected()["session"])
        opened.assert_called_once_with()
        row = bar.selected()
        bar._pastes = [dict(session=row["session"]["name"])]
        with patch.object(bar, "open") as opened:
            bar.focus_started(row)
        opened.assert_not_called()  # Focusing would cancel the briefing paste.
