"""The default harness of [quick.*] entries that name none: [defaults], the
sidebar's saved choice, the chooser and the launch it leads to."""
import os
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from gmap import harnesses, sessions, sidebar  # noqa: E402

BASE = "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
QUICK = '[quick.new]\nkey = "+"\ntopic = "a"\ntitle = "New problem"\n'


class DefaultHarness(Fixture):
    def setUp(self):
        super().setUp()
        for name in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
            old = os.environ.get(name)
            os.environ[name] = self.env[name] = tempfile.mkdtemp(dir=self.temp.name)
            self.addCleanup(lambda name=name, old=old: os.environ.pop(name, None) if old is None
                            else os.environ.__setitem__(name, old))
        self.config(BASE + QUICK)

    def config(self, text):
        path = Path(os.environ["XDG_CONFIG_HOME"]) / "gmap" / "config.toml"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)

    def default(self):
        return harnesses.load_default(harnesses.load()[1])

    def bar(self, runner=None):
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}", "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer, runner=runner)
        if runner:
            bar.refresh()
        return bar

    def test_saved_choice_then_config_then_first(self):
        self.assertEqual(self.default(), ("claude", []))
        self.config(BASE + '[defaults]\nharness = "codex"\n')
        self.assertEqual(self.default(), ("codex", []))
        harnesses.save_default("claude")
        self.assertEqual(self.default(), ("claude", []))
        harnesses.save_default("gone")  # No longer configured: ignored.
        self.assertEqual(self.default(), ("codex", []))

    def test_invalid_defaults_warn_and_fall_back(self):
        for line, warning in (
            ('harness = "devin"', "defaults: harness 'devin' is not configured"),
            ('harness = "spectre"', "defaults: harness 'spectre' needs an agent choice"),
            ("harness = 1", "defaults: harness 1 is not configured"),
            ('other = "x"', "defaults: unknown field other"),
        ):
            self.config(BASE + "[defaults]\n" + line + "\n")
            self.assertEqual(self.default(), ("claude", [warning]))

    def test_entry_without_a_possible_default_is_skipped(self):
        self.config("[harness.spectre]\n" + QUICK)
        self.assertEqual(harnesses.load_quick(*harnesses.load()[:2]),
                         ({}, ["quick: new: no harness can be the default; skipped"]))
        self.assertEqual(self.default(), (None, []))

    def test_chooser_marks_saves_and_survives_a_restart(self):
        bar = self.bar()
        self.assertIn("c Claude* x Codex s Spectre", bar.help)
        self.assertIn("D                   default harness (*): Claude", bar.key_lines)
        bar.actions[ord("D")]()
        self.assertTrue(bar.modal())
        self.assertEqual(bar.default_choice["choices"], ["claude", "codex"])
        self.assertTrue(bar.default_key(ord("j")))
        self.assertTrue(bar.default_key(10))
        self.assertFalse(bar.modal())
        self.assertIn("c Claude x Codex* s Spectre", bar.help)
        bar.toggle_warmup()  # Rebuilds the overlay: the quick lines stay.
        self.assertIn("+                   New (a)", bar.key_lines)
        self.assertEqual(self.default(), ("codex", []))

    def test_chooser_takes_a_harness_key_and_esc_keeps_the_choice(self):
        bar = self.bar()
        bar.open_default()
        bar.default_key(27)
        self.assertFalse(bar.modal())
        self.assertFalse(harnesses.default_path().exists())
        bar.open_default()
        bar.default_key(ord("s"))  # Needs an agent: not offered.
        self.assertTrue(bar.modal())
        bar.default_key(ord("x"))
        self.assertEqual(bar.default_harness, "codex")

    def test_a_fixed_harness_keeps_the_footer_and_ignores_the_default(self):
        self.config(BASE + QUICK + 'harness = "claude"\n')
        bar = self.bar()
        self.assertIn("c Claude x Codex s Spectre", bar.help)
        bar.open_default()
        self.assertFalse(bar.modal())
        self.assertEqual(bar.message, "Every [quick.*] entry names its harness")

    def test_quick_start_launches_the_default(self):
        harnesses.save_default("codex")
        with ThreadPoolExecutor(2) as pool:
            bar = self.bar(pool)
            bar.actions[ord("+")]()
            row = bar.selected()
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and not row.get("session"):
                bar.collect()
                time.sleep(.05)
            self.assertEqual(row["session"]["harness"], "codex")
