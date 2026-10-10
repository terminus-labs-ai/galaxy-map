"""Scoped launch: systemd-run wrapper, fresh config, stop-on-leftover and on close.

Boundaries substituted: systemd-run and systemctl (fake scripts on PATH that
record argv and exec the wrapped command), the tracker (fixture `bd`), the
native harness (fixture) and tmux (a private socket server). tmux argv is
observed by wrapping subprocess.run, never replaced, so the real ownership
checks run."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from tests.fixtures import Fixture
from gmap import sessions, sidebar
from unittest.mock import patch

FAKE_SYSTEMD_RUN = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'log = Path(os.environ["GMAP_FAKE_LOG"])\n'
    'with log.open("a") as f:\n'
    '    f.write(json.dumps(dict(prog="systemd-run", argv=sys.argv[1:], env=dict(os.environ))) + "\\n")\n'
    'env = {k: v for k, v in os.environ.items() if k != "GMAP_FAKE_LOG"}\n'
    'rest = sys.argv[sys.argv.index("--") + 1:]\n'
    "sys.exit(os.execvpe(rest[0], rest, env))\n"
)

FAKE_SYSTEMCTL = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'log = Path(os.environ["GMAP_FAKE_LOG"])\n'
    'with log.open("a") as f:\n'
    '    f.write(json.dumps(dict(prog="systemctl", argv=sys.argv[1:], env=dict(os.environ))) + "\\n")\n'
    'state_file = Path(os.environ["GMAP_STATE_FILE"])\n'
    'active = set(state_file.read_text().split()) if state_file.exists() else set()\n'
    'if sys.argv[1:3] == ["--user", "stop"]:\n'
    "    unit = sys.argv[3]\n"
    "    if unit in active:\n"
    '        state_file.write_text(" ".join(u for u in active if u != unit))\n'
    '    elif os.environ.get("GMAP_SYSTEMCTL_STOP_FAILS") == "1":\n'
    '        print(f"Failed to stop {unit}.", file=sys.stderr)\n'
    "        sys.exit(1)\n"
    "    else:\n"
    '        print(f"Failed to stop {unit}. Unit not loaded.", file=sys.stderr)\n'
    "        sys.exit(1)\n"
    'elif sys.argv[1:3] == ["--user", "show"] and sys.argv[-1].endswith(".scope"):\n'
    '    state = "active" if sys.argv[-1] in active else "inactive"\n'
    '    if "--value" in sys.argv:\n'
    '        print(state)\n'
    '    else:\n'
    '        print("ActiveState=" + state)\n'
    "else:\n"
    '    print("unexpected systemctl argv " + repr(sys.argv[1:]), file=sys.stderr)\n'
    "    sys.exit(66)\n"
)


class SessionScope(Fixture):
    def setUp(self):
        super().setUp()
        self._run = subprocess.run
        os.environ.pop("XDG_CONFIG_HOME", None)
        self.config_dir = Path(self.temp.name) / "config"
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)
        self.addCleanup(os.environ.pop, "XDG_CONFIG_HOME")
        self.log = Path(self.temp.name) / "fakes.log"
        self.state = Path(self.temp.name) / "state.txt"
        os.environ["GMAP_FAKE_LOG"] = str(self.log)
        os.environ["GMAP_STATE_FILE"] = str(self.state)
        for key in ("GMAP_FAKE_LOG", "GMAP_STATE_FILE"):
            self.addCleanup(os.environ.pop, key)
        self.executable("systemd-run", FAKE_SYSTEMD_RUN)
        self.executable("systemctl", FAKE_SYSTEMCTL)
        self.tmux_argv = []
        self.tmux_order = []

    # Helpers -------------------------------------------------------------
    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def fake_calls(self, prog):
        return [c for c in self.calls() if c.get("prog") == prog]

    def config(self, text):
        (self.config_dir / "gmap").mkdir(parents=True, exist_ok=True)
        (self.config_dir / "gmap" / "config.toml").write_text(text)

    def config_limits(self, memory_max="6G", memory_swap_max="0"):
        self.config(f'[scope]\nmemory_max = "{memory_max}"\n'
                    f'memory_swap_max = "{memory_swap_max}"\n')

    def folder(self):
        return dict(path=self.root / "a", name="a", label="project:a")

    def start(self, index=0):
        return sessions.start(self.root, self.records[index], self.folder(), "claude")

    def session_names(self):
        try:
            return set(sessions.tmux("list-sessions", "-F", "#{session_name}").splitlines())
        except ValueError:
            return set()

    def unit(self, work_id="work-a"):
        return sessions.scope_unit(sessions.identity(self.root, work_id))

    def spy(self, *args, **kwargs):
        command = args[0] if args else kwargs["args"]
        if str(command[0]).endswith("tmux"):
            self.tmux_argv.append([str(part) for part in command])
            self.tmux_order.append(len(self.calls()))
        return self._run(*args, **kwargs)

    # AC 1 ----------------------------------------------------------------
    def test_launch_wraps_harness_in_named_scope_with_unit_env(self):
        self.config_limits()
        session = self.start()
        self.assertIsNotNone(session)
        self.wait_output(session, "NATIVE")
        unit = self.unit()
        self.assertTrue(unit.endswith(".scope"))
        self.assertNotRegex(unit[:-len(".scope")], r"[^A-Za-z0-9:_.-]")
        runs = self.fake_calls("systemd-run")
        self.assertEqual(len(runs), 1)
        native = str(self.bin / "claude")
        argv = runs[0]["argv"]
        self.assertEqual(argv[:10], [
            "--user", "--scope", "--quiet", "--unit=" + unit,
            "-p", "MemoryMax=6G", "-p", "MemorySwapMax=0",
            "--", "/usr/bin/env",
        ])
        self.assertIn("SR2_SCOPE_UNIT=" + unit, argv)
        self.assertEqual(argv[argv.index("SR2_SCOPE_UNIT=" + unit) + 1], native)

    # AC 2 ----------------------------------------------------------------
    def test_limits_are_reread_on_every_launch_and_default_when_missing(self):
        self.config_limits("2G", "512M")
        self.start(0)
        self.config_limits("10G", "0")
        self.start(1)
        runs = self.fake_calls("systemd-run")
        self.assertIn("MemoryMax=2G", runs[0]["argv"])
        self.assertIn("MemorySwapMax=512M", runs[0]["argv"])
        self.assertIn("MemoryMax=10G", runs[1]["argv"])
        self.assertIn("MemorySwapMax=0", runs[1]["argv"])
        (self.config_dir / "gmap" / "config.toml").unlink()
        self.start(2)
        runs = self.fake_calls("systemd-run")
        self.assertIn("MemoryMax=6G", runs[2]["argv"])
        self.assertIn("MemorySwapMax=0", runs[2]["argv"])

    # AC 3 ----------------------------------------------------------------
    def test_invalid_config_fails_launch_without_tmux_session(self):
        for text in ("[scope\nmemory_max = 6G\n", '[scope]\nmemory_max = true\n',
                     '[scope]\nmemory_max = ["6G"]\n'):
            with self.subTest(config=text):
                self.config(text)
                before = self.session_names()
                with self.assertRaises(ValueError) as caught:
                    self.start()
                self.assertIn(str(self.config_dir / "gmap" / "config.toml"), str(caught.exception))
                self.assertEqual(self.session_names(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    # AC 4 ----------------------------------------------------------------
    def test_launch_fails_when_systemd_run_is_not_on_path(self):
        (self.bin / "systemd-run").unlink()
        # Build a PATH that has the fixture bin (claude, bd) and tmux,
        # but no systemd-run.
        clean = Path(self.temp.name) / "clean"
        clean.mkdir()
        (clean / "tmux").symlink_to("/usr/bin/tmux")
        old_path = os.environ["PATH"]
        os.environ["PATH"] = str(self.bin) + ":" + str(clean)
        self.addCleanup(lambda: os.environ.__setitem__("PATH", old_path))
        before = self.session_names()
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertEqual(str(caught.exception), "launch: systemd-run unavailable")
        self.assertEqual(self.session_names(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    # AC 5 ----------------------------------------------------------------
    def test_active_leftover_unit_is_stopped_before_tmux_session(self):
        self.config_limits()
        unit = self.unit()
        self.state.write_text(unit + "\n")
        with patch("subprocess.run", side_effect=self.spy):
            self.start()
        stops = [c for c in self.calls() if c.get("prog") == "systemctl"
                 and c["argv"] == ["--user", "stop", unit]]
        self.assertEqual(len(stops), 1, "expected exactly one stop call")
        # The stop must precede the new-session tmux command.
        # tmux_order records the index into self.calls() at the time each tmux
        # command ran. The stop is also in self.calls(), so compare positions.
        stop_pos = self.calls().index(stops[0])
        # Find the new-session command's position in the fake log.
        new_session_argv_idx = next(i for i, a in enumerate(self.tmux_argv) if "new-session" in a)
        new_session_pos = self.tmux_order[new_session_argv_idx]
        self.assertLess(stop_pos, new_session_pos,
                        "the leftover scope must be stopped before the tmux session is reserved")
        self.assertNotIn(unit, self.state.read_text().split())
        self.wait_output(sessions.inspect(self.root, "work-a"), "NATIVE")

    # AC 6 ----------------------------------------------------------------
    def run_close(self, index):
        native = self.start(index)
        self.wait_output(native, "NATIVE")
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        bar = sidebar.Sidebar(self.root, self.viewer)
        with patch("subprocess.run", side_effect=self.spy):
            bar.select(index)
            bar.ask_close()
            bar.close()
        return bar

    def test_close_stops_unit_after_kill_session(self):
        self.config_limits()
        unit = self.unit()
        bar = self.run_close(0)
        calls = self.calls()
        # The kill-session must have happened.
        self.assertTrue(any("kill-session" in a for a in self.tmux_argv),
                        "kill-session was not called")
        # The stop from the close must be in the fake log.
        close_stops = [c for c in calls
                       if c.get("prog") == "systemctl" and c["argv"] == ["--user", "stop", unit]]
        self.assertEqual(len(close_stops), 1, "expected exactly one stop for the unit")
        self.assertIn("Closed session for work-a", bar.message)
        self.assertNotIn("scope stop failed", bar.message)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_close_not_loaded_unit_is_no_error(self):
        self.config_limits()
        bar = self.run_close(0)
        self.assertIn("Closed session for work-a", bar.message)
        self.assertNotIn("scope stop failed", bar.message)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_close_other_stop_failure_appears_in_status_message(self):
        self.config_limits()
        os.environ["GMAP_SYSTEMCTL_STOP_FAILS"] = "1"
        self.addCleanup(os.environ.pop, "GMAP_SYSTEMCTL_STOP_FAILS")
        bar = self.run_close(0)
        self.assertIn("Closed session for work-a", bar.message)
        self.assertIn("scope stop failed", bar.message)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
