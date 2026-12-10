"""Scoped launch: systemd-run wrapper, fresh config, stop-on-leftover and on close.

Boundaries substituted: systemd-run and systemctl (fake scripts on PATH that
record argv and exec the wrapped command), the tracker (fixture `bd`), the
native harness (fixture) and tmux (a private socket server). tmux argv is
observed by wrapping subprocess.run, never replaced, so the real ownership
checks run."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unittest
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
    # Entries are bare "unit" (active) or "unit:failed" (loaded+failed, the
    # state an OOM-killed scope stays in until reset-failed unloads it).
    'entries = state_file.read_text().split() if state_file.exists() else []\n'
    'live = {e for e in entries if not e.endswith(":failed")}\n'
    'def save(units):\n'
    '    state_file.write_text(" ".join(units))\n'
    'if sys.argv[1:3] == ["--user", "stop"]:\n'
    "    unit = sys.argv[3]\n"
    "    if unit + ':failed' in entries:\n"
    "        # Real systemd: stop of a failed unit returns 0 but leaves it\n"
    "        # loaded+failed; only reset-failed unloads it.\n"
    "        pass\n"
    "    elif unit in live:\n"
    "        save([e for e in entries if e != unit])\n"
    '    elif os.environ.get("GMAP_SYSTEMCTL_STOP_FAILS") == "1":\n'
    '        print(f"Failed to stop {unit}.", file=sys.stderr)\n'
    "        sys.exit(1)\n"
    "    else:\n"
    '        print(f"Failed to stop {unit}. Unit not loaded.", file=sys.stderr)\n'
    "        sys.exit(1)\n"
    'elif sys.argv[1:3] == ["--user", "reset-failed"]:\n'
    "    unit = sys.argv[3]\n"
    "    if unit + ':failed' in entries:\n"
    "        save([e for e in entries if e != unit + ':failed'])\n"
    '    elif os.environ.get("GMAP_SYSTEMCTL_RESET_FAILS") == "1":\n'
    '        print(f"Failed to reset failed state of {unit}.", file=sys.stderr)\n'
    "        sys.exit(1)\n"
    "    # Anything else (unit not loaded) is a no-op, like real systemd.\n"
    'elif sys.argv[1:3] == ["--user", "show"] and sys.argv[-1].endswith(".scope"):\n'
    '    unit = sys.argv[-1]\n'
    '    state = "failed" if unit + ":failed" in entries else (\n'
    '        "active" if unit in live else "inactive")\n'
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
        prior = os.environ.get("GMAP_PLATFORM")
        os.environ["GMAP_PLATFORM"] = "linux"
        self.addCleanup(lambda: os.environ.pop("GMAP_PLATFORM", None) if prior is None
                        else os.environ.__setitem__("GMAP_PLATFORM", prior))
        self._run = subprocess.run
        os.environ.pop("XDG_CONFIG_HOME", None)
        self.config_dir = Path(self.temp.name) / "config"
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)
        self.addCleanup(os.environ.pop, "XDG_CONFIG_HOME")
        # FR 1/23 (gmap-76): the registry has no implicit default, so this
        # suite's own config always lists the one harness it starts; config()
        # keeps that table in front of each [scope] text it writes.
        self.config("")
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
        # Combined, real-time-ordered event log (tmux calls and systemctl
        # calls interleaved), recorded by the subprocess.run spy. This is what
        # lets us prove that the close's stop runs AFTER the kill-session,
        # because both are subprocess.run calls the spy observes in order.
        self.events = []

    # Helpers -------------------------------------------------------------
    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def fake_calls(self, prog):
        return [c for c in self.calls() if c.get("prog") == prog]

    def config(self, text):
        (self.config_dir / "gmap").mkdir(parents=True, exist_ok=True)
        (self.config_dir / "gmap" / "config.toml").write_text("[harness.claude]\n" + text)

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

    # FR 2, computed literally in the test so the assertion does not depend on
    # sessions.scope_unit's own definition: identity = "gmap-" +
    # quote(work_id, safe="-").replace(".", "%2E") + "-" + sha256(str(root))[:12];
    # the unit is that name with every character outside [A-Za-z0-9:_.-]
    # replaced by "_" (so the identity's "%2E" becomes "_2E") plus ".scope".
    def fr2_unit(self, work_id):
        import urllib.parse
        bead = urllib.parse.quote(work_id, safe="-").replace(".", "%2E")
        root_hash = hashlib.sha256(str(self.root).encode()).hexdigest()[:12]
        name = "gmap-" + bead + "-" + root_hash
        return re.sub(r"[^A-Za-z0-9:_.-]", "_", name) + ".scope"

    def spy(self, *args, **kwargs):
        command = args[0] if args else kwargs["args"]
        argv = [str(part) for part in command]
        if str(command[0]).endswith("tmux"):
            self.tmux_argv.append(argv)
            self.tmux_order.append(len(self.calls()))
        # Record every tmux and systemctl call, in the order the spy sees
        # them, so ordering assertions (stop after kill-session) are exact.
        if str(command[0]).endswith("tmux") or str(command[0]).endswith("systemctl"):
            self.events.append((str(command[0]).rsplit("/", 1)[-1], argv))
        return self._run(*args, **kwargs)

    # AC 1 ----------------------------------------------------------------
    def test_launch_wraps_harness_in_named_scope_with_unit_env(self):
        self.config_limits()
        session = self.start()
        self.assertIsNotNone(session)
        self.wait_output(session, "NATIVE")
        # The unit name must follow FR 2, checked against a literal
        # computation in this test (not against sessions.scope_unit's output).
        expected_unit = self.fr2_unit("work-a")
        self.assertEqual(self.unit("work-a"), expected_unit,
                         "sessions.scope_unit does not follow FR 2 for a plain work ID")
        self.assertTrue(expected_unit.endswith(".scope"))
        self.assertNotRegex(expected_unit[:-len(".scope")], r"[^A-Za-z0-9:_.-]")
        runs = self.fake_calls("systemd-run")
        self.assertEqual(len(runs), 1)
        native = str(self.bin / "claude")
        argv = runs[0]["argv"]
        self.assertEqual(argv[:10], [
            "--user", "--scope", "--quiet", "--unit=" + expected_unit,
            "-p", "MemoryMax=6G", "-p", "MemorySwapMax=0",
            "--", "/usr/bin/env",
        ])
        self.assertIn("SR2_SCOPE_UNIT=" + expected_unit, argv)
        self.assertEqual(argv[argv.index("SR2_SCOPE_UNIT=" + expected_unit) + 1], native)

    def test_scope_wrapper_is_the_new_session_command(self):  # gmap-159 AC20-r2
        with patch("subprocess.run", side_effect=self.spy):  # No briefing argument.
            session = sessions.start(self.root, self.records[0], self.folder(), "claude",
                                     warmup=False)
        self.wait_output(session, "NATIVE")
        unit = self.fr2_unit("work-a")
        reserves = [argv for argv in self.tmux_argv if "new-session" in argv]
        self.assertEqual(len(reserves), 1, self.tmux_argv)
        self.assertEqual([argv for argv in self.tmux_argv if "respawn-pane" in argv], [])
        argv = reserves[0]
        command = argv[:argv.index(";")] if ";" in argv else argv
        self.assertIn("systemd-run", command, argv)
        wrapper = command[command.index("systemd-run"):]
        self.assertEqual(wrapper[:3], ["systemd-run", "--user", "--scope"], argv)
        self.assertEqual(wrapper[-4:], ["--", "/usr/bin/env", "SR2_SCOPE_UNIT=" + unit,
                                        str(self.bin / "claude")], argv)
        self.assertIn("/usr/bin/env", command[:command.index("systemd-run")], argv)
        # The command tmux ran is the one systemd-run received.
        self.assertEqual(wrapper[1:], self.fake_calls("systemd-run")[0]["argv"])

    def test_launch_and_probe_reach_the_user_bus_without_a_login_environment(self):
        # A gmap started by a system service or a web terminal has no
        # XDG_RUNTIME_DIR / DBUS_SESSION_BUS_ADDRESS, and the pane inherits the
        # tmux server's environment anyway: both are passed explicitly.
        self.config_limits()
        runtime = f"/run/user/{os.getuid()}"
        for key in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
            if key in os.environ:
                self.addCleanup(os.environ.__setitem__, key, os.environ.pop(key))
        self.wait_output(self.start(), "NATIVE")
        for call in (self.fake_calls("systemd-run")[0], self.fake_calls("systemctl")[0]):
            self.assertEqual(call["env"]["XDG_RUNTIME_DIR"], runtime, call["prog"])
            self.assertEqual(call["env"]["DBUS_SESSION_BUS_ADDRESS"],
                             f"unix:path={runtime}/bus", call["prog"])

    def test_a_set_user_bus_environment_wins(self):
        self.config_limits()
        for key, value in (("XDG_RUNTIME_DIR", "/tmp/rt"),
                           ("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/rt/custom")):
            old = os.environ.get(key)
            os.environ[key] = value
            self.addCleanup(lambda k=key, o=old: os.environ.pop(k) if o is None
                            else os.environ.__setitem__(k, o))
        self.wait_output(self.start(), "NATIVE")
        env = self.fake_calls("systemd-run")[0]["env"]
        self.assertEqual((env["XDG_RUNTIME_DIR"], env["DBUS_SESSION_BUS_ADDRESS"]),
                         ("/tmp/rt", "unix:path=/tmp/rt/custom"))

    def test_unit_name_follows_fr2_for_dotted_work_id(self):
        # A real identity for a dotted work ID contains "%2E" (see
        # sessions.identity); FR 2 must escape that to "_2E". Derive the
        # expected unit literally from FR 2, without sessions.scope_unit.
        self.config_limits()
        # Sanity: the identity really does carry the %2E escape, so this test
        # exercises the escaping branch rather than a no-op passthrough.
        self.assertIn("%2E", sessions.identity(self.root, "work.b"))
        expected_unit = self.fr2_unit("work.b")
        self.assertEqual(expected_unit, "gmap-work_2Eb-" +
                         hashlib.sha256(str(self.root).encode()).hexdigest()[:12] + ".scope")
        # Launch a session whose record id is dotted so launch builds the unit
        # from a real dotted identity and passes it to systemd-run.
        self.records.append(dict(id="work.b", title="Dotted", status="open",
                                 labels=["gmap:show", "project:b"]))
        self.save()
        folder_b = dict(path=self.root / "b", name="b", label="project:b")
        session = sessions.start(self.root, self.records[-1], folder_b, "claude")
        self.wait_output(session, "NATIVE")
        runs = self.fake_calls("systemd-run")
        self.assertEqual(len(runs), 1)
        argv = runs[0]["argv"]
        self.assertIn("--unit=" + expected_unit, argv)
        self.assertIn("SR2_SCOPE_UNIT=" + expected_unit, argv)
        # The raw identity escape must not leak into the unit name.
        self.assertNotIn("work%2Eb", " ".join(argv))

    # AC 2 ----------------------------------------------------------------
    def test_limits_are_reread_on_every_launch_and_default_when_missing(self):
        self.config_limits("2G", "512M")
        self.wait_output(self.start(0), "NATIVE")
        self.config_limits("10G", "0")
        self.wait_output(self.start(1), "NATIVE")
        runs = self.fake_calls("systemd-run")
        self.assertIn("MemoryMax=2G", runs[0]["argv"])
        self.assertIn("MemorySwapMax=512M", runs[0]["argv"])
        self.assertIn("MemoryMax=10G", runs[1]["argv"])
        self.assertIn("MemorySwapMax=0", runs[1]["argv"])
        self.config("")  # No [scope] table: the limits default.
        self.wait_output(self.start(2), "NATIVE")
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

    # FR 3/4, direct on scope_limits --------------------------------------
    # The launch-level test above marks one config; these pin each read
    # error against sessions.scope_limits() itself, because the old code
    # treated every OSError as a missing file and defaulted silently.
    def test_scope_limits_missing_file_uses_defaults(self):
        # FR 3: only a genuinely absent file may default.
        (self.config_dir / "gmap" / "config.toml").unlink()
        self.assertFalse((self.config_dir / "gmap" / "config.toml").exists())
        self.assertEqual(sessions.scope_limits(), ("6G", "0"))

    def test_scope_limits_valid_file_returns_configured_values(self):
        self.config_limits("7G", "1G")
        self.assertEqual(sessions.scope_limits(), ("7G", "1G"))

    def test_scope_limits_directory_at_config_path_raises_naming_path(self):
        # A directory where config.toml should be: read_text raises
        # IsADirectoryError (an OSError subclass), which must not be mistaken
        # for the file being absent.
        config = self.config_dir / "gmap" / "config.toml"
        config.unlink()
        config.mkdir()
        with self.assertRaises(ValueError) as caught:
            sessions.scope_limits()
        self.assertIn(str(config), str(caught.exception))

    @unittest.skipIf(os.geteuid() == 0,
                     "root reads a mode-000 file, so the unreadable case cannot fail")
    def test_scope_limits_unreadable_file_raises_naming_path(self):
        config = self.config_dir / "gmap" / "config.toml"
        config.chmod(0o000)
        self.addCleanup(config.chmod, 0o644)
        with self.assertRaises(ValueError) as caught:
            sessions.scope_limits()
        self.assertIn(str(config), str(caught.exception))

    def test_scope_limits_non_table_scope_raises_naming_path(self):
        # FR 4: a non-table [scope] is an invalid config, not a missing one.
        # Written raw with the key BEFORE any table header: fixture config()
        # appends below [harness.claude], which would nest the key there
        # instead of making the top-level scope value non-table.
        path = self.config_dir / "gmap" / "config.toml"
        for text in ('scope = "big"\n\n', "scope = 3\n\n", "scope = true\n\n",
                     'scope = ["6G"]\n\n'):
            with self.subTest(config=text):
                path.write_text(text + "[harness.claude]\n")
                with self.assertRaises(ValueError) as caught:
                    sessions.scope_limits()
                self.assertIn(str(path), str(caught.exception))

    # AC 4 ----------------------------------------------------------------
    def test_launch_fails_when_systemd_run_is_not_on_path(self):
        (self.bin / "systemd-run").unlink()
        # Build a PATH that has the fixture bin (claude, bd) and tmux,
        # but no systemd-run.
        clean = Path(self.temp.name) / "clean"
        clean.mkdir()
        (clean / "tmux").symlink_to(shutil.which("tmux"))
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

    def test_failed_leftover_unit_is_stopped_and_reset_before_tmux_session(self):
        # AC 5 (amended): an OOM-killed scope stays loaded+failed; launch must
        # stop it (stop, then reset-failed) before creating the tmux session
        # so the next systemd-run can reuse the unit name.
        self.config_limits()
        unit = self.unit()
        self.state.write_text(unit + ":failed\n")
        # The fake reports a failed unit as failed.
        probe = subprocess.run(
            ["systemctl", "--user", "show", "-p", "ActiveState", "--value", unit],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(probe.stdout.strip(), "failed")
        with patch("subprocess.run", side_effect=self.spy):
            self.start()
        stop = [c for c in self.calls() if c.get("prog") == "systemctl"
                and c["argv"] == ["--user", "stop", unit]]
        self.assertEqual(len(stop), 1, "expected exactly one stop call")
        reset = [c for c in self.calls() if c.get("prog") == "systemctl"
                 and c["argv"] == ["--user", "reset-failed", unit]]
        self.assertEqual(len(reset), 1, "expected exactly one reset-failed call")
        calls = self.calls()
        stop_pos, reset_pos = calls.index(stop[0]), calls.index(reset[0])
        self.assertLess(stop_pos, reset_pos,
                        "reset-failed must follow the stop (systemd requires this order)")
        # Both must precede the new-session tmux command.
        new_session_argv_idx = next(i for i, a in enumerate(self.tmux_argv) if "new-session" in a)
        new_session_pos = self.tmux_order[new_session_argv_idx]
        self.assertLess(reset_pos, new_session_pos,
                        "the leftover failed scope must be cleaned before the tmux session is reserved")
        # reset-failed unloaded the unit: nothing is left in the state file.
        self.assertEqual(self.state.read_text().split(), [])
        self.wait_output(sessions.inspect(self.root, "work-a"), "NATIVE")

    def test_stop_scope_calls_reset_failed_after_stop(self):
        # stop_scope runs reset-failed after a successful stop, so an active
        # unit is stopped and then unloaded.
        unit = self.unit()
        self.state.write_text(unit + "\n")
        sessions.stop_scope(unit)
        calls = self.calls()
        stop = [c for c in calls if c.get("prog") == "systemctl"
                and c["argv"] == ["--user", "stop", unit]]
        reset = [c for c in calls if c.get("prog") == "systemctl"
                 and c["argv"] == ["--user", "reset-failed", unit]]
        self.assertEqual(len(stop), 1, "expected exactly one stop call")
        self.assertEqual(len(reset), 1, "expected exactly one reset-failed call")
        self.assertLess(calls.index(stop[0]), calls.index(reset[0]),
                        "reset-failed must follow the stop")
        self.assertEqual(self.state.read_text().split(), [])

    def test_stop_scope_reset_failed_tolerates_not_loaded(self):
        # A not-loaded unit: the stop is tolerated ("Unit not loaded") and so
        # is the reset-failed; no error raises. The fake exits 0 on reset-failed
        # of a not-loaded unit, matching real systemd.
        unit = self.unit()
        self.assertFalse(self.state.exists() and unit in self.state.read_text().split())
        sessions.stop_scope(unit)
        calls = self.calls()
        reset = [c for c in calls if c.get("prog") == "systemctl"
                 and c["argv"] == ["--user", "reset-failed", unit]]
        self.assertEqual(len(reset), 1, "reset-failed must still run for a not-loaded unit")
        self.assertEqual(self.state.read_text().split() if self.state.exists() else [], [])

    def test_stop_scope_reset_failed_other_failure_raises(self):
        # A reset-failed failure that is not "not loaded"/"not-found" raises
        # ValueError, the same pattern as the stop.
        unit = self.unit()
        self.state.write_text(unit + "\n")
        os.environ["GMAP_SYSTEMCTL_RESET_FAILS"] = "1"
        self.addCleanup(os.environ.pop, "GMAP_SYSTEMCTL_RESET_FAILS")
        with self.assertRaises(ValueError) as caught:
            sessions.stop_scope(unit)
        self.assertIn("Failed to reset failed state", str(caught.exception))
        # The stop itself still happened.
        self.assertNotIn(unit, self.state.read_text().split())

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
        # The kill-session must have happened.
        self.assertTrue(any("kill-session" in a for a in self.tmux_argv),
                        "kill-session was not called")
        # Order: in the combined event log the close's stop must come strictly
        # after the kill-session. Both are subprocess.run calls the spy records
        # in the order they run, so this is an exact ordering proof (a stop
        # moved before kill-session would land before it and fail here).
        kill_pos = next(i for i, (prog, argv) in enumerate(self.events)
                        if prog == "tmux" and "kill-session" in argv)
        # The spy records the full command including the program name, so the
        # stop argv is ["systemctl", "--user", "stop", unit].
        stop_idx = [i for i, (prog, argv) in enumerate(self.events)
                    if prog == "systemctl" and argv == ["systemctl", "--user", "stop", unit]]
        self.assertEqual(len(stop_idx), 1, "expected exactly one stop for the unit")
        self.assertGreater(stop_idx[0], kill_pos,
                           "scope stop must run after tmux kill-session")
        self.assertIn("Closed session for work-a", bar.message)
        self.assertNotIn("scope stop failed", bar.message)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_close_stops_active_unit_after_kill_session(self):
        # AC 6: with the unit ACTIVE at close time, close stops it (it is no
        # longer in the fake state file), after kill-session, with a clean
        # "Closed session for ..." message and no "scope stop failed".
        self.config_limits()
        unit = self.unit()
        native = self.start(0)
        self.wait_output(native, "NATIVE")
        # Make the scope active at close time (launch did not stop it: it was
        # inactive during launch, so the state file is still empty).
        self.state.write_text(unit + "\n")
        self.assertIn(unit, self.state.read_text().split())
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        bar = sidebar.Sidebar(self.root, self.viewer)
        with patch("subprocess.run", side_effect=self.spy):
            bar.select(0)
            bar.ask_close()
            bar.close()
        # The active unit was stopped.
        self.assertNotIn(unit, self.state.read_text().split(),
                         "the active unit was not stopped by close")
        # Order: in the combined event log the stop comes strictly after the
        # kill-session (exact order proof, since both are subprocess.run calls).
        kill_pos = next(i for i, (prog, argv) in enumerate(self.events)
                        if prog == "tmux" and "kill-session" in argv)
        stop_idx = [i for i, (prog, argv) in enumerate(self.events)
                    if prog == "systemctl" and argv == ["systemctl", "--user", "stop", unit]]
        self.assertEqual(len(stop_idx), 1, "expected exactly one stop for the unit")
        self.assertGreater(stop_idx[0], kill_pos,
                           "scope stop must run after tmux kill-session")
        # Clean close message.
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

    # gmap-4: the launch leftover-scope probe must share stop_scope's
    # systemctl timeout/ValueError wrapping, so a missing or hanging
    # systemctl surfaces as ValueError, never a raw OSError or
    # subprocess.TimeoutExpired (Sidebar.start catches only ValueError).
    # AC 1 ----------------------------------------------------------------
    def test_systemctl_helper_observes_argv_kwargs_and_wraps_failures(self):
        # The one shared helper runs ["systemctl", "--user", *args] with
        # capture_output=True, text=True, check=False, timeout=10, and turns
        # OSError / any subprocess.SubprocessError into a ValueError whose
        # message begins "systemctl:", chained from the cause.
        captured = []
        real_run = self._run

        def fake_run(command, **kwargs):
            captured.append(([str(part) for part in command], kwargs))
            return real_run(command, **kwargs)

        with patch("subprocess.run", side_effect=fake_run):
            result = sessions.systemctl("show", "-p", "ActiveState", "--value", "u.scope")
        # Pinned kwargs: check=False (non-zero returncode never raises here),
        # timeout=10 (the shared timeout), env carrying the user bus.
        self.assertEqual(captured, [(
            ["systemctl", "--user", "show", "-p", "ActiveState", "--value", "u.scope"],
            dict(env={**os.environ, **sessions.user_bus_env()},
                 capture_output=True, text=True, check=False, timeout=10),
        )])
        # The fake exits 1 on an unknown subcommand (argv[1:3] is neither
        # stop, reset-failed nor a *.scope show), proving check=False: the
        # call returns the non-zero CompletedProcess instead of raising.
        result = sessions.systemctl("--version")
        self.assertNotEqual(result.returncode, 0)
        self.assertIsInstance(result.stdout, str)
        self.assertIsInstance(result.stderr, str)
        # OSError (systemctl missing) -> ValueError "systemctl: ...", chained.
        old_path = os.environ["PATH"]
        os.environ["PATH"] = str(self.bin / "no-systemctl-here")
        self.addCleanup(lambda: os.environ.__setitem__("PATH", old_path))
        with self.assertRaises(ValueError) as caught:
            sessions.systemctl("show", "-p", "ActiveState", "--value", "u.scope")
        self.assertTrue(str(caught.exception).startswith("systemctl:"),
                        f"missing helper prefix in {str(caught.exception)!r}")
        self.assertIsInstance(caught.exception.__cause__, OSError)
        # Any subprocess.SubprocessError (here: the timeout) -> same wrap.
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("systemctl", 10)):
            with self.assertRaises(ValueError) as caught:
                sessions.systemctl("stop", "u.scope")
        self.assertTrue(str(caught.exception).startswith("systemctl:"),
                        f"missing helper prefix in {str(caught.exception)!r}")
        self.assertIsInstance(caught.exception.__cause__, subprocess.TimeoutExpired)

    # AC 2 ----------------------------------------------------------------
    def test_launch_probe_systemctl_absent_raises_value_error_no_session(self):
        # The leftover probe goes through the shared helper: with systemctl
        # absent from PATH (systemd-run present), launch raises ValueError
        # whose message begins "systemctl:" and creates no tmux session.
        self.config_limits()
        # PATH becomes ONLY the fixture bin dir plus one dir holding a tmux
        # symlink: the fake systemctl is removed from the bin dir, so no
        # directory on the new PATH holds any systemctl (verified below),
        # while fake systemd-run/claude and tmux still resolve.
        (self.bin / "systemctl").unlink()
        only_tmux = Path(self.temp.name) / "only-tmux"
        only_tmux.mkdir()
        (only_tmux / "tmux").symlink_to(shutil.which("tmux"))
        old_path = os.environ["PATH"]
        os.environ["PATH"] = str(self.bin) + ":" + str(only_tmux)
        self.addCleanup(lambda: os.environ.__setitem__("PATH", old_path))
        self.assertIsNone(shutil.which("systemctl"),
                          "the rebuilt PATH must hold no systemctl at all")
        before = self.session_names()
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertTrue(str(caught.exception).startswith("systemctl:"),
                        f"missing helper prefix in {str(caught.exception)!r}")
        self.assertEqual(self.session_names(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_launch_probe_systemctl_hanging_raises_value_error_no_session(self):
        # A systemctl that hangs past the helper's 10 s timeout surfaces as
        # ValueError ("systemctl: ..."), not subprocess.TimeoutExpired, and
        # creates no tmux session. Costs ~10 s of real time by design.
        self.config_limits()
        self.executable("systemctl", "import time\ntime.sleep(120)\n")
        before = self.session_names()
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertTrue(str(caught.exception).startswith("systemctl:"),
                        f"missing helper prefix in {str(caught.exception)!r}")
        self.assertIsInstance(caught.exception.__cause__, subprocess.TimeoutExpired)
        self.assertEqual(self.session_names(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    # AC 3 ----------------------------------------------------------------
    def test_stop_scope_calls_go_through_the_shared_helper(self):
        # stop_scope's two calls run the same helper: the argv is
        # ["systemctl", "--user", <subcommand>, unit] with the helper's
        # kwargs (check=False, timeout=10), so the wrapping is shared, not
        # duplicated. The pre-existing stop_scope behavior tests pin the
        # rest (ordering, not-loaded rules).
        unit = self.unit()
        self.state.write_text(unit + "\n")
        captured = []
        real_run = self._run

        def fake_run(command, **kwargs):
            argv = [str(part) for part in command]
            captured.append((argv, kwargs))
            return real_run(command, **kwargs)

        with patch("subprocess.run", side_effect=fake_run):
            sessions.stop_scope(unit)
        helpers = [entry for entry in captured
                   if entry[0][:3] == ["systemctl", "--user", "stop"] or
                   entry[0][:3] == ["systemctl", "--user", "reset-failed"]]
        self.assertEqual(helpers, [
            (["systemctl", "--user", "stop", unit],
             dict(env={**os.environ, **sessions.user_bus_env()},
                  capture_output=True, text=True, check=False, timeout=10)),
            (["systemctl", "--user", "reset-failed", unit],
             dict(env={**os.environ, **sessions.user_bus_env()},
                  capture_output=True, text=True, check=False, timeout=10)),
        ])
