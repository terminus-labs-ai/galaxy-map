"""gmap-76 (AC3, AC4, AC5): launch and the CLI through the harness registry,
and owned sessions whose harness is no longer configured.

Boundaries substituted: the tracker (fixture `bd`), the native harnesses
(fixture executables in the fixture bin) and tmux (a private socket server).
The CLI is the installed `gmap` run as a subprocess, so every FR 9 message is
asserted as the `gmap: <message>` stderr line with exit 1.  A case that needs
a config other than the suite's pinned presets writes its own XDG_CONFIG_HOME
after Fixture.setUp, so it wins over the pin (FR 23); the child env follows.
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit.test_filter_hide import drive  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402

PRESETS = "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
DEVIN = '[harness.devin]\nkey = "d"\ncommand = ["devin", "--session", "{work_id}"]\n'
NATIVE = (
    "import os, sys\n"
    'print("NATIVE", os.getcwd(), repr(sys.argv[1:]), flush=True)\n'
    "for line in sys.stdin:\n"
    '    print("USER:" + line.strip(), flush=True)\n'
)
UNKNOWN = "gmap: launch: unknown harness {}"
UNAVAILABLE = "gmap: launch: native harness unavailable"
AGENT = "launch: agent must be supported and used with a harness that has an agent roster"
FOREIGN = "tmux: foreign or unverifiable session; launch disabled"


class RegistryLaunch(Fixture):
    def setUp(self):
        super().setUp()
        self.config_dir = Path(self.temp.name) / "config"
        self.config(PRESETS)

    # Helpers -------------------------------------------------------------
    def config(self, text):
        """This test's own gmap config (FR 23), for the process and the CLI child."""
        (self.config_dir / "gmap").mkdir(parents=True, exist_ok=True)
        (self.config_dir / "gmap" / "config.toml").write_text(text)
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)
        self.env["XDG_CONFIG_HOME"] = str(self.config_dir)

    def run_cli(self, *args):
        return subprocess.run([self.gmap, *args], cwd=self.root, env=self.env,
                              capture_output=True, text=True, timeout=10)

    def refused(self, *args):
        """The whole stderr of a start that must exit 1 (FR 9's `gmap: <message>`)."""
        result = self.run_cli("start", *args)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        return result.stderr.strip()

    def option(self, pane, key):
        return sessions.tmux("show-options", "-p", "-t", pane, "-v", key)

    def start_command(self, pane):
        return sessions.tmux("display-message", "-p", "-t", pane, "#{pane_start_command}")

    def orphan_devin(self):
        """An Alive devin session for work-a, then devin removed from the config."""
        self.config(PRESETS + DEVIN)
        self.executable("devin", NATIVE)
        self.assertIn("Alive", self.cli("start", "work-a", "--harness", "devin"))
        session = sessions.inspect(self.root, "work-a")
        self.wait_output(session, "NATIVE")
        self.config(PRESETS)
        return session

    # AC3 -----------------------------------------------------------------
    def test_unknown_harness_is_refused(self):  # AC3-r1
        self.assertEqual(self.refused("work-a", "--harness", "hermes"), UNKNOWN.format("hermes"))
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_registered_harness_off_path_is_unavailable(self):  # AC3-r2
        self.config(PRESETS + DEVIN)
        # No devin fixture; hide any real devin as well, keeping bd and tmux.
        tmux_only = Path(self.temp.name) / "tmux-only"
        tmux_only.mkdir()
        (tmux_only / "tmux").symlink_to(shutil.which("tmux"))
        self.env["PATH"] = str(self.bin) + ":" + str(tmux_only) + ":/usr/bin:/bin"
        self.assertEqual(self.refused("work-a", "--harness", "devin"), UNAVAILABLE)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_agent_on_harness_without_roster_is_refused(self):  # AC3-r3
        self.assertEqual(self.refused("work-a", "--harness", "claude", "--agent", "edi"),
                         "gmap: " + AGENT)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_empty_registry_knows_no_harness(self):  # AC3-r4
        self.config('[scope]\nmemory_max = "6G"\n')
        for harness in ("claude", "codex", "spectre"):
            with self.subTest(harness=harness):
                self.assertEqual(self.refused("work-a", "--harness", harness),
                                 UNKNOWN.format(harness))
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_unknown_name_with_agent_reports_unknown_harness(self):  # AC3-r5
        self.assertEqual(self.refused("work-a", "--harness", "hermes", "--agent", "edi"),
                         UNKNOWN.format("hermes"))

    # AC4 -----------------------------------------------------------------
    def test_configured_harness_launches_with_substituted_argv(self):  # AC4-r1
        self.config(PRESETS + DEVIN)
        self.executable("devin", NATIVE)
        self.assertIn("Alive", self.cli("start", "work-a", "--harness", "devin"))
        session = sessions.inspect(self.root, "work-a")
        self.assertEqual(session["harness"], "devin")
        self.assertEqual(self.option(session["pane"], "@gmap-harness"), "devin")
        output = self.wait_output(session, "NATIVE")
        cwd = str(self.root / "a")
        self.assertIn(cwd + " " + repr(["--session", "work-a"]),
                      sessions.tmux("capture-pane", "-p", "-J", "-S", "-", "-t", session["pane"]))
        self.assertIn("NATIVE", output)
        # The argv runs inside the platform wrapper, unchanged (FR 10).
        name = sessions.identity(self.root, "work-a")
        native = str(self.bin / "devin")
        if sessions.platform() == "darwin":
            wrapper = f"/usr/bin/env GMAP_SESSION={name}"
        else:
            unit = name + ".scope"
            runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
            bus = os.environ.get("DBUS_SESSION_BUS_ADDRESS") or f"unix:path={runtime}/bus"
            wrapper = (f"/usr/bin/env XDG_RUNTIME_DIR={runtime} DBUS_SESSION_BUS_ADDRESS={bus}"
                       f" systemd-run --user --scope --quiet --unit={unit}"
                       f" -p MemoryMax=6G -p MemorySwapMax=0 -- /usr/bin/env SR2_SCOPE_UNIT={unit}")
        self.assertEqual(self.start_command(session["pane"]),
                         f"{wrapper} {native} --session work-a")

    def test_preset_argv_equals_todays(self):  # AC4-r2
        os.environ.pop("GMAP_DEFAULT_AGENT", None)
        record = self.records[0]
        self.assertEqual(sessions.native_command("spectre", record, "edi"),
                         ["sr2-spectre", "--agent", "edi", "--session-id", "work-a"])
        self.assertEqual(sessions.native_command("spectre", record),
                         ["sr2-spectre", "--agent", "miranda", "--session-id", "work-a"])
        self.assertEqual(sessions.native_command("claude", record), ["claude"])
        self.assertEqual(sessions.native_command("codex", record), ["codex"])
        with self.assertRaises(ValueError) as caught:
            sessions.native_command("spectre", record, "diego")
        self.assertEqual(str(caught.exception), AGENT)

    # AC5 -----------------------------------------------------------------
    def test_status_reports_session_of_removed_harness(self):  # AC5-r1
        session = self.orphan_devin()
        result = self.run_cli("status", "work-a")
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr), (0, "Alive", ""))
        self.assertEqual(sessions.inspect(self.root, "work-a"), session)
        self.assertEqual(sessions.inspect(self.root, "work-a")["harness"], "devin")

    def test_sidebar_shows_and_opens_session_of_removed_harness(self):  # AC5-r2
        session = self.orphan_devin()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        row = next(row for row in bar.rows if row["record"]["id"] == "work-a")
        self.assertEqual((row["state"], row["session"]["harness"]), ("Alive", "devin"))
        shown = [text for text in drive(bar)[0] if "Current A" in text]
        self.assertEqual(len(shown), 1, shown)
        self.assertIn("▶", shown[0])  # The Alive glyph on the row of the removed harness.
        bar.select(bar.rows.index(row))
        bar.open()
        self.assertEqual(bar.shown, session["name"])
        self.assertNotEqual(bar.message, "No managed terminal to open")
        # tmux quotes the "$N" session id when it records the viewer's command.
        self.assertTrue(self.start_command(viewer).endswith(
            f' attach-session -t "{session["name"]}"'), self.start_command(viewer))

    def test_tag_failing_the_name_rule_is_foreign(self):  # AC5-r3
        self.cli("start", "work-a", "--harness", "claude")
        pane = sessions.inspect(self.root, "work-a")["pane"]
        sessions.tmux("set-option", "-p", "-t", pane, "@gmap-harness", "Bad Name!")
        with self.assertRaises(ValueError) as caught:
            sessions.inspect(self.root, "work-a")
        self.assertEqual(str(caught.exception), FOREIGN)
        result = self.run_cli("status", "work-a")
        self.assertEqual((result.returncode, result.stdout.strip(), result.stderr.strip()),
                         (0, "Unknown", FOREIGN))
        self.assertEqual(self.refused("work-a", "--harness", "claude"), "gmap: " + FOREIGN)
        self.assertEqual(self.option(pane, "@gmap-harness"), "Bad Name!")  # Preserved.

    def test_orphan_session_is_reused_by_a_configured_start(self):  # AC5-r4
        session = self.orphan_devin()
        self.assertIn("Alive", self.cli("start", "work-a", "--harness", "claude"))
        again = sessions.inspect(self.root, "work-a")
        self.assertEqual((again["pane"], again["harness"]), (session["pane"], "devin"))
        owned = [row[0] for row in sessions.list_panes() if row[3] == json.dumps("work-a")]
        self.assertEqual(owned, [session["pane"]])  # No second session was reserved.
        # FR 13: a new launch of the removed harness is refused for a record without a session.
        self.assertEqual(self.refused("work-b", "--harness", "devin"), UNKNOWN.format("devin"))
        self.assertIsNone(sessions.inspect(self.root, "work-b"))
