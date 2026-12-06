"""gmap-92 journey J-argv (AC14): `gmap start <work>` through the installed CLI
hands a fresh `inject = "argv"` harness the warmup briefing as its final argv
element (FR 29); `--no-warmup` and a reused session launch exactly today's
argv (FR 28, FR 31).

Boundaries substituted: the tracker (fixture `bd`), the native harness (a
fixture claude on PATH that records its argv as JSON) and tmux (a private
socket server).  The config is this test's own XDG_CONFIG_HOME (FR 23).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

from tests.fixtures import Fixture
from gmap import sessions

# The claude preset with a command override: inject stays "argv" (FR 3), and
# the extra words show the briefing lands after the normal command.
CONFIG = '[harness.claude]\ncommand = ["claude", "--model", "opus"]\n[harness.codex]\n'
RECORDER = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'Path(os.environ["GMAP_ARGV_LOG"]).write_text(json.dumps(sys.argv[1:]))\n'
    'print("NATIVE", flush=True)\n'
    "for line in sys.stdin:\n"
    '    print("USER:" + line.strip(), flush=True)\n'
)
# FR 25-27: the default template over fixture record work-a (no description,
# no notes, so Body: and Latest notes: drop and the blank lines collapse).
BRIEF = (
    "New gmap session for work-a — status: open, assignee: liara.\n"
    "Current A\n"
    "Labels: gmap:show, project:a\n"
    "\n"
    "State may be stale — run `bd show work-a` to verify, read the area's"
    " source NOW.md, and confirm your plan before acting."
)
STARTED = "Alive; open with: gmap open work-a\n"


class InjectArgvJourney(Fixture):
    def setUp(self):
        super().setUp()
        source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = str(source)
        os.environ["PYTHONPATH"] = str(source)
        imported = subprocess.run([sys.executable, "-c", "import gmap.cli; print(gmap.cli.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), source / "gmap/cli.py")
        config_dir = Path(self.temp.name) / "config"
        (config_dir / "gmap").mkdir(parents=True)
        self.config_file = config_dir / "gmap" / "config.toml"
        self.config_file.write_text(CONFIG)
        self.argv_log = Path(self.temp.name) / "argv.json"
        for env in (os.environ, self.env):
            env.update(XDG_CONFIG_HOME=str(config_dir), GMAP_ARGV_LOG=str(self.argv_log))
        self.executable("claude", RECORDER)

    def start(self, *flags):
        result = subprocess.run([self.gmap, "start", "work-a", "--harness", "claude", *flags],
                                cwd=self.root, env=self.env, capture_output=True, text=True,
                                timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def launched_argv(self):
        session = sessions.inspect(self.root, "work-a")
        self.wait_output(session, "NATIVE")
        return json.loads(self.argv_log.read_text())

    def start_command(self, pane):
        return sessions.tmux("display-message", "-p", "-t", pane, "#{pane_start_command}")

    def todays_start_command(self):
        """AC4-r1's wrapped command line for today's bare claude argv."""
        name = sessions.identity(self.root, "work-a")
        native = str(self.bin / "claude")
        if sessions.platform() == "darwin":
            wrapper = f"/usr/bin/env GMAP_SESSION={name}"
        else:
            unit = name + ".scope"
            runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
            bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path={runtime}/bus"
            wrapper = (f"/usr/bin/env XDG_RUNTIME_DIR={runtime} DBUS_SESSION_BUS_ADDRESS={bus}"
                       f" systemd-run --user --scope --quiet --unit={unit}"
                       f" -p MemoryMax=6G -p MemorySwapMax=0 -- /usr/bin/env SR2_SCOPE_UNIT={unit}")
        return f"{wrapper} {native} --model opus"

    def test_fresh_start_appends_briefing(self):  # AC14-r5
        result = self.start()
        self.assertEqual((result.stdout, result.stderr), (STARTED, ""))
        self.assertEqual(self.launched_argv(), ["--model", "opus", BRIEF])

    def test_no_warmup_launches_todays_argv(self):  # AC14-r6
        result = self.start("--no-warmup")
        self.assertEqual((result.stdout, result.stderr), (STARTED, ""))
        self.assertEqual(self.launched_argv(), ["--model", "opus"])
        pane = sessions.inspect(self.root, "work-a")["pane"]
        self.assertEqual(self.start_command(pane), self.todays_start_command())

    def test_reused_session_gets_no_briefing(self):  # AC14-r7
        self.start("--no-warmup")
        first = sessions.inspect(self.root, "work-a")
        self.assertEqual(self.launched_argv(), ["--model", "opus"])
        # A template with an unknown token: rendering it would print a warning.
        self.config_file.write_text(CONFIG + '[warmup]\nprompt = "Brief {bead_id} {bead_foo}"\n')
        result = self.start()
        self.assertEqual((result.stdout, result.stderr), (STARTED, ""))
        again = sessions.inspect(self.root, "work-a")
        self.assertEqual(again, first)
        self.assertEqual(self.start_command(again["pane"]), self.todays_start_command())
        self.assertEqual(self.launched_argv(), ["--model", "opus"])
