"""gmap-93 journey J-paste (AC15): `gmap start <work>` through the installed CLI
waits for a fresh `inject = "paste"` harness to go idle, then types the warmup
briefing into its pane and presses Enter (FR 30).  A harness that never goes
idle gets exactly one timeout warning after `paste_wait` and keeps running; a
client attaching first cancels the paste silently; a failed launch never
pastes.

Boundaries substituted: the tracker (fixture `bd`), the native harness (a
fixture CLI on PATH that logs the raw bytes it reads on stdin) and tmux (a
private socket server).  The config is this test's own XDG_CONFIG_HOME (FR 23).
"""
import contextlib
import io
import os
import subprocess
import sys
import time
import warnings
from pathlib import Path
from unittest import mock

from tests.fixtures import Fixture
from gmap import cli, sessions

# A new harness that pastes; its idle rule is a bare "ready>" bottom line.
CONFIG = (
    "[harness.hermes]\n"
    'key = "p"\n'
    'command = ["{command}"]\n'
    "idle = '^ready>\\s*$'\n"
    'inject = "paste"\n'
)
# Logs every byte the fixture reads on stdin; the pane's tty is in cooked mode,
# so a pasted CR and the Enter key arrive as "\n".
READ_STDIN = (
    'with open(os.environ["GMAP_STDIN_LOG"], "ab") as log:\n'
    "    while True:\n"
    "        chunk = os.read(0, 4096)\n"
    "        if not chunk:\n"
    "            break\n"
    "        log.write(chunk)\n"
    "        log.flush()\n"
)
# AC15-r1: prints a prompt matching the idle rule after about 2 s.
IDLE_CLI = (
    "import os, time\n"
    'print("booting", flush=True)\n'
    "time.sleep(2)\n"
    'print("ready> ", end="", flush=True)\n' + READ_STDIN
)
# AC15-r2/r3: blocks reading stdin and never prints the idle prompt.
NEVER_IDLE_CLI = 'import os\nprint("working", flush=True)\n' + READ_STDIN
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
TIMEOUT = "warmup: hermes did not reach idle within 5s; briefing not injected\n"


class PasteJourney(Fixture):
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
        self.stdin_log = Path(self.temp.name) / "stdin.log"
        for env in (os.environ, self.env):
            env.update(XDG_CONFIG_HOME=str(config_dir), GMAP_STDIN_LOG=str(self.stdin_log))

    def configure(self, body, paste_wait=None, command="hermes-cli"):
        config = CONFIG.format(command=command)
        if paste_wait is not None:
            config += f"[warmup]\npaste_wait = {paste_wait}\n"
        self.config_file.write_text(config)
        if body is not None:
            self.executable(command, body)

    def argv(self):
        return [self.gmap, "start", "work-a", "--harness", "hermes"]

    def start(self):
        began = time.monotonic()
        result = subprocess.run(self.argv(), cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=45)
        return result, time.monotonic() - began

    def stdin_bytes(self):
        return self.stdin_log.read_bytes() if self.stdin_log.exists() else b""

    def screen(self, session):
        return sessions.tmux("capture-pane", "-p", "-J", "-t", session["pane"])

    def attach_client(self, session):
        """A second native tmux client attached to the work session (a user
        opening the pane), on its own PTY."""
        argv = sessions.command("attach-session", "-t", session["name"])
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            os.execvpe(argv[0], argv, self.env)
        def stop():
            try:
                os.kill(pid, 15)
                os.waitpid(pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            os.close(fd)
        self.addCleanup(stop)
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            # Drain the client's output so it never blocks on a full PTY.
            try:
                os.set_blocking(fd, False)
                os.read(fd, 65536)
            except (BlockingIOError, OSError):
                pass
            if sessions.tmux("list-clients", "-t", session["name"], "-F", "#{client_tty}"):
                return
            time.sleep(.05)
        self.fail("second client never attached")

    def test_idle_prompt_receives_briefing_and_enter(self):  # AC15-r1
        self.configure(IDLE_CLI)
        result, elapsed = self.start()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, STARTED, ""))
        self.assertLess(elapsed, 30)  # pasted within the default budget
        # The fixture read the whole briefing, then Enter, and nothing else.
        expected = BRIEF.encode() + b"\n"
        deadline = time.monotonic() + 5
        while self.stdin_bytes() != expected and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(self.stdin_bytes(), expected)
        session = sessions.inspect(self.root, "work-a")
        self.assertEqual(session["state"], "Alive")
        self.assertIn("ready> " + BRIEF, self.screen(session))

    def test_never_idle_warns_once_after_budget(self):  # AC15-r2
        self.configure(NEVER_IDLE_CLI, paste_wait=5)
        result, elapsed = self.start()
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, STARTED, TIMEOUT))
        self.assertGreaterEqual(elapsed, 5)
        self.assertLess(elapsed, 15)
        session = sessions.inspect(self.root, "work-a")
        self.assertEqual(session["state"], "Alive")
        screen = self.screen(session)
        self.assertIn("working", screen)
        self.assertNotIn("New gmap session", screen)
        self.assertEqual(self.stdin_bytes(), b"")

    def test_attach_before_idle_cancels_paste(self):  # AC15-r3
        self.configure(NEVER_IDLE_CLI, paste_wait=20)
        began = time.monotonic()
        proc = subprocess.Popen(self.argv(), cwd=self.root, env=self.env, text=True,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        deadline = time.monotonic() + 5
        session = None
        while time.monotonic() < deadline:
            try:
                session = sessions.inspect(self.root, "work-a")
            except ValueError:
                session = None
            if session and "working" in sessions.output(session):
                break
            time.sleep(.05)
        else:
            self.fail(f"fixture never started: {session}")
        self.attach_client(session)
        stdout, stderr = proc.communicate(timeout=15)
        elapsed = time.monotonic() - began
        self.assertEqual((proc.returncode, stdout, stderr), (0, STARTED, ""))
        self.assertLess(elapsed, 10)  # the poll stopped long before the 20 s budget
        self.assertEqual(sessions.inspect(self.root, "work-a")["state"], "Alive")
        self.assertNotIn("New gmap session", self.screen(session))
        self.assertEqual(self.stdin_bytes(), b"")

    def test_absent_command_fails_without_paste(self):  # AC15-r4
        self.configure(None, command="gmap93-absent-cli")
        old_cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, old_cwd)
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", self.argv()), \
                mock.patch.object(sessions, "paste_briefing") as paste, \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main()
        self.assertEqual((code, stdout.getvalue(), stderr.getvalue()),
                         (1, "", "gmap: launch: native harness unavailable\n"))
        paste.assert_not_called()
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
