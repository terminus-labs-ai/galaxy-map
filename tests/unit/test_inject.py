"""gmap-92 (AC14): the harness `inject` field (FR 28) and the FR 32 fallback
when the warmup briefing cannot be built.

Boundaries substituted: the config (this test's own XDG_CONFIG_HOME, FR 23),
the native harness (a fixture claude that records its argv as JSON), the
tracker (fixture `bd`) and tmux (a private socket server).  The forced
briefing error is a patched gmap.warmup.render; the launch path is real.
"""
import contextlib
import io
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from gmap import harnesses, sessions  # noqa: E402

PRESETS = "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
HERMES = '[harness.hermes]\nkey = "m"\ncommand = ["hermes"]\n'
RECORDER = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'Path(os.environ["GMAP_ARGV_LOG"]).write_text(json.dumps(sys.argv[1:]))\n'
    'print("NATIVE", flush=True)\n'
    "for line in sys.stdin:\n"
    '    print("USER:" + line.strip(), flush=True)\n'
)


class Inject(Fixture):
    def setUp(self):
        super().setUp()
        self.config_dir = Path(self.temp.name) / "config"
        self.config(PRESETS)

    def config(self, text):
        """This test's own gmap config (FR 23)."""
        (self.config_dir / "gmap").mkdir(parents=True, exist_ok=True)
        (self.config_dir / "gmap" / "config.toml").write_text(text)
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)
        self.env["XDG_CONFIG_HOME"] = str(self.config_dir)

    # AC14 ----------------------------------------------------------------
    def test_presets_resolve_inject(self):  # AC14-r1
        _, registry, warnings = harnesses.load()
        self.assertEqual(warnings, [])
        self.assertEqual({name: entry["inject"] for name, entry in registry.items()},
                         {"claude": "argv", "codex": "none", "spectre": "none"})

    def test_new_harness_defaults_to_none(self):  # AC14-r2
        self.config(PRESETS + HERMES)
        _, registry, warnings = harnesses.load()
        self.assertEqual(warnings, [])
        self.assertEqual(registry["hermes"]["inject"], "none")

    def test_unknown_inject_value_skips_entry(self):  # AC14-r3
        self.config(PRESETS + HERMES + 'inject = "maybe"\n')
        _, registry, warnings = harnesses.load()
        self.assertEqual(warnings, ['harness: hermes: inject must be "argv", "paste" or "none"'])
        self.assertNotIn("hermes", registry)
        self.assertEqual(list(registry), ["claude", "codex", "spectre"])

    def test_paste_without_idle_skips_entry(self):  # AC14-r4
        self.config(PRESETS + HERMES + 'inject = "paste"\n')
        _, registry, warnings = harnesses.load()
        self.assertEqual(warnings, ['harness: hermes: inject "paste" requires an idle pattern'])
        self.assertNotIn("hermes", registry)
        self.assertEqual(list(registry), ["claude", "codex", "spectre"])
        # An idle pattern from the config or the preset signatures satisfies it.
        self.config('[harness.codex]\ninject = "paste"\n'
                    + HERMES + "inject = \"paste\"\nidle = '> $'\n")
        _, registry, warnings = harnesses.load()
        self.assertEqual(warnings, [])
        self.assertEqual((registry["codex"]["inject"], registry["hermes"]["inject"]),
                         ("paste", "paste"))

    def test_briefing_error_launches_bare_with_one_warning(self):  # AC14-r8
        argv_log = Path(self.temp.name) / "argv.json"
        os.environ["GMAP_ARGV_LOG"] = str(argv_log)
        self.executable("claude", RECORDER)
        folder = dict(path=self.root / "a", name="a", label="project:a")
        stderr = io.StringIO()
        with patch("gmap.warmup.render", side_effect=RuntimeError("forced render failure")), \
                contextlib.redirect_stderr(stderr):
            session = sessions.start(self.root, self.records[0], folder, "claude")
        self.assertEqual(stderr.getvalue(),
                         "warmup: forced render failure; launched without briefing\n")
        self.assertEqual(session["state"], "Alive")
        self.wait_output(session, "NATIVE")
        self.assertEqual(json.loads(argv_log.read_text()), [])
