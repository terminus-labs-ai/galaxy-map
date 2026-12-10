"""Platform resolution, darwin launch and the close cleanup dispatch (gmap-54).

Boundaries substituted: the platform (GMAP_PLATFORM), the native harness
(a fixture that records its environment), ps, systemd-run and systemctl
(fixtures that record their argv; systemd-run is kept off PATH for darwin),
the tracker (fixture `bd`) and tmux (a private socket server).  tmux argv is
observed by wrapping subprocess.run, never replaced, so the real ownership
checks run."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import Fixture
from gmap import sessions, sidebar

FAKE_LOGGER = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'with Path(os.environ["GMAP_FAKE_LOG"]).open("a") as f:\n'
    '    f.write(json.dumps(dict(prog=Path(sys.argv[0]).name, argv=sys.argv[1:])) + "\\n")\n'
)

HARNESS = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'Path(os.environ["GMAP_HARNESS_ENV"]).write_text(json.dumps(dict(os.environ)))\n'
    'print("NATIVE", os.getcwd(), repr(sys.argv[1:]), flush=True)\n'
    "for line in sys.stdin:\n"
    '    print("USER:" + line.strip(), flush=True)\n'
)

README = Path(__file__).resolve().parents[2] / "README.md"


class PlatformLaunch(Fixture):
    def setUp(self):
        super().setUp()
        self._run = subprocess.run
        self.argv = []
        self.log = Path(self.temp.name) / "fakes.log"
        self.harness_env = Path(self.temp.name) / "harness-env.json"
        self.config_dir = Path(self.temp.name) / "config"
        os.environ.update(GMAP_FAKE_LOG=str(self.log), GMAP_HARNESS_ENV=str(self.harness_env),
                          XDG_CONFIG_HOME=str(self.config_dir))
        # FR 1/23 (gmap-76): the registry has no implicit default, so this
        # suite's own config lists the one harness it starts.
        (self.config_dir / "gmap").mkdir(parents=True)
        (self.config_dir / "gmap" / "config.toml").write_text("[harness.claude]\n")
        self.executable("claude", HARNESS)
        self.executable("ps", FAKE_LOGGER)
        self.executable("systemctl", FAKE_LOGGER)
        # PATH holds the fixture bin plus tmux and sleep only: no systemd-run,
        # no real harness.  Fixture.restore puts the old environment back.
        tools = Path(self.temp.name) / "tools"
        tools.mkdir()
        for tool in ("tmux", "sleep"):
            (tools / tool).symlink_to(Path(shutil.which(tool)).resolve())
        os.environ["PATH"] = str(self.bin) + ":" + str(tools)
        self.platform("darwin")

    # Helpers -------------------------------------------------------------
    def platform(self, value):
        os.environ["GMAP_PLATFORM"] = value

    def spy(self, *args, **kwargs):
        command = args[0] if args else kwargs["args"]
        self.argv.append([str(part) for part in command])
        return self._run(*args, **kwargs)

    def start(self, index=0, warmup=True):
        folder = dict(path=self.root / "a", name="a", label="project:a")
        with patch("subprocess.run", side_effect=self.spy):
            return sessions.start(self.root, self.records[index], folder, "claude",
                                  warmup=warmup)

    def name(self, work_id="work-a"):
        return sessions.identity(self.root, work_id)

    def fake_calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def ran(self, program):
        """Every observed subprocess.run argv or fixture call naming program."""
        spied = [argv for argv in self.argv if Path(argv[0]).name == program]
        return spied + [call for call in self.fake_calls() if call["prog"] == program]

    def panes_for(self, name):
        return [row for row in sessions.list_panes() if row[1] == name]

    def option(self, scope, pane, key):
        return sessions.tmux("show-options", scope, "-t", pane, "-v", key)

    # AC1 -----------------------------------------------------------------
    def test_darwin_launch_starts_harness_in_tagged_new_session(self):  # AC20-r1 (was AC1-r1)
        self.assertIsNone(shutil.which("systemd-run"))
        session = self.start(warmup=False)
        self.wait_output(session, "NATIVE")
        name = self.name()
        self.assertEqual(session["state"], "Alive")
        pane = session["pane"]
        self.assertEqual([row[0] for row in self.panes_for(name)], [pane])
        cwd = str(self.root / "a")
        tmux_calls = [argv for argv in self.argv if Path(argv[0]).name == "tmux"]
        # Exactly one new-session; no tmux call respawns a pane.
        reserves = [i for i, argv in enumerate(tmux_calls) if "new-session" in argv]
        self.assertEqual(len(reserves), 1, tmux_calls)
        self.assertEqual([argv for argv in tmux_calls if "respawn-pane" in argv], [])
        argv = tmux_calls[reserves[0]]
        # Its command is the wrapped harness (no arguments without warmup).
        command = argv[:argv.index(";")] if ";" in argv else argv
        wrapped = ["/usr/bin/env", "GMAP_SESSION=" + name, str(self.bin / "claude")]
        self.assertIn("/usr/bin/env", command, argv)
        at = command.index("/usr/bin/env")
        self.assertEqual(command[at:], wrapped, argv)
        # The same invocation sets the five ownership tags and remain-on-exit.
        tags = {"@gmap-root": json.dumps(str(self.root)), "@gmap-work": json.dumps("work-a"),
                "@gmap-harness": "claude", "@gmap-workspace": json.dumps(cwd),
                "@gmap-ready": "unknown"}
        for key, value in tags.items():
            self.assertIn(key, argv, argv)
            self.assertEqual(argv[argv.index(key) + 1], value, key)
        self.assertIn("remain-on-exit", argv, argv)
        self.assertEqual(argv[argv.index("remain-on-exit") + 1], "on")
        # Then the ready mark, after the reservation.
        ready = [i for i, a in enumerate(tmux_calls) if "@gmap-ready" in a and "yes" in a]
        self.assertTrue(ready, tmux_calls)
        self.assertGreater(min(ready), reserves[0])
        self.assertEqual(self.option("-p", pane, "@gmap-root"), json.dumps(str(self.root)))
        self.assertEqual(self.option("-p", pane, "@gmap-work"), json.dumps("work-a"))
        self.assertEqual(self.option("-p", pane, "@gmap-harness"), "claude")
        self.assertEqual(self.option("-p", pane, "@gmap-workspace"), json.dumps(cwd))
        self.assertEqual(self.option("-p", pane, "@gmap-ready"), "yes")
        self.assertEqual(self.option("-w", pane, "remain-on-exit"), "on")

    def test_darwin_launch_runs_no_systemd_and_marks_harness_env(self):  # AC1-r2
        self.wait_output(self.start(), "NATIVE")
        self.assertEqual(self.ran("systemd-run"), [])
        self.assertEqual(self.ran("systemctl"), [])
        env = json.loads(self.harness_env.read_text())
        self.assertEqual(env.get("GMAP_SESSION"), self.name())
        self.assertNotIn("SR2_SCOPE_UNIT", env)

    def test_darwin_launch_rejects_unparseable_config(self):  # AC1-r3
        # The config file now also holds the harness registry, so a file
        # that cannot be parsed is a hard error naming it on every platform
        # (configurable-harnesses FR 6), not a Linux-only scope concern.
        config = self.config_dir / "gmap" / "config.toml"
        config.write_text("[scope]\nmemory_max = [")
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertEqual(str(caught.exception), f"harness config: cannot parse {config}")
        self.assertEqual(self.panes_for(self.name()), [])

    def test_readme_states_scope_limits_are_linux_only(self):  # AC1-r4
        lines = README.read_text().splitlines()
        self.assertTrue(any("[scope]" in line and "Linux only" in line for line in lines))

    def test_darwin_close_kills_session_without_systemctl(self):  # AC1-r5
        session = self.start()
        self.wait_output(session, "NATIVE")
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        self.argv.clear()
        with patch("subprocess.run", side_effect=self.spy):
            bar.select(0)
            bar.ask_close()
            bar.close()
        self.assertTrue(any(argv[-3:] == ["kill-session", "-t", session["name"]] for argv in self.argv))
        self.assertEqual(self.ran("systemctl"), [])
        self.assertEqual(self.panes_for(self.name()), [])
        self.assertEqual(bar.message, "Closed session for work-a")
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    # gmap-153 --------------------------------------------------------------
    def test_reservation_reads_owned_at_every_tmux_step(self):
        """A concurrent unlocked reader (inspect) must never observe the
        reserved session with missing or partial ownership tags: the session
        and every tag go in one tmux call.  The probe runs the real inspect
        after every tmux call launch makes; inspect's own list-panes read
        goes through subprocess.run, not sessions.tmux, so it cannot
        re-enter the probe."""
        errors = []
        real = sessions.tmux

        def probe(*args, **kwargs):
            result = real(*args, **kwargs)
            try:
                sessions.inspect(self.root, "work-a")
            except ValueError as exc:
                errors.append(str(exc))
            return result

        with patch.object(sessions, "tmux", probe):
            session = self.start(warmup=False)
        self.assertIsNotNone(session)
        self.assertEqual(errors, [])

    # AC2 -----------------------------------------------------------------
    def test_unsupported_platform_fails_before_any_tmux_session(self):  # AC2-r2
        self.platform("plan9")
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertEqual(str(caught.exception), "launch: unsupported platform plan9")
        self.assertEqual(self.panes_for(self.name()), [])
        self.assertFalse(any("new-session" in argv for argv in self.argv))

    def test_unsupported_platform_check_precedes_harness_check(self):  # AC2-r3
        (self.bin / "claude").unlink()
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertEqual(str(caught.exception), "launch: native harness unavailable")
        self.platform("plan9")
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertEqual(str(caught.exception), "launch: unsupported platform plan9")
        self.assertEqual(self.panes_for(self.name()), [])

    def test_platform_defaults_to_sys_platform(self):  # AC2-r4
        os.environ.pop("GMAP_PLATFORM")
        self.assertEqual(sessions.platform(), sys.platform)
        self.platform("darwin")
        self.assertEqual(sessions.platform(), "darwin")

    def test_unsupported_platform_reuses_existing_owned_session(self):  # AC2-r5
        first = self.start()
        self.wait_output(first, "NATIVE")
        self.platform("plan9")
        again = self.start()
        self.assertEqual((again["name"], again["pane"], again["state"]),
                         (first["name"], first["pane"], "Alive"))
        self.assertEqual(len(self.panes_for(self.name())), 1)
