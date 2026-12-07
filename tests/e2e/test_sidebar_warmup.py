"""gmap-94 journeys J-toggle and J-sidebar-inject (AC16) through the real
sidebar entry point: default `gmap` in a PTY, keys typed into the frontend.

J-toggle: the title line ends with `· w Warmup: ON` at startup while the help
line stays today's, `W` flips it, the state survives `r` and the next sidebar
process starts ON again (FR 31).
J-sidebar-inject: a fresh `c` start while OFF launches today's argv and while
ON appends the briefing (FR 28, FR 29); a fresh start of an `inject = "paste"`
harness gets the briefing typed into its pane by the sidebar loop, and a
harness that never goes idle leaves the timeout warning in the sidebar status
(FR 30).

Boundaries substituted: the tracker (fixture `bd`), the native harnesses
(fixture CLIs on PATH that log their argv or the bytes they read) and tmux (a
private socket server).  Each test writes its own XDG_CONFIG_HOME (FR 23).
"""
import json
import os
import subprocess
import sys
import threading
import time
import warnings
from pathlib import Path

from tests.fixtures import Fixture, back_to_sidebar
from gmap import sessions, sidebar

CLAUDE = '[harness.claude]\ncommand = ["claude", "--model", "opus"]\n[harness.codex]\n'
HERMES = ('[harness.hermes]\nkey = "p"\ncommand = ["hermes-cli"]\n'
          "idle = '^ready>\\s*$'\ninject = \"paste\"\n")
ARGV_RECORDER = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'Path(os.environ["GMAP_ARGV_LOG"]).write_text(json.dumps(sys.argv[1:]))\n'
    'print("NATIVE", flush=True)\n'
    "for line in sys.stdin:\n"
    '    print("USER:" + line.strip(), flush=True)\n'
)
READ_STDIN = (
    'with open(os.environ["GMAP_STDIN_LOG"], "ab") as log:\n'
    "    while True:\n"
    "        chunk = os.read(0, 4096)\n"
    "        if not chunk:\n"
    "            break\n"
    "        log.write(chunk)\n"
    "        log.flush()\n"
)
IDLE_CLI = ("import os, time\nprint(\"booting\", flush=True)\ntime.sleep(2)\n"
            'print("ready> ", end="", flush=True)\n' + READ_STDIN)
NEVER_IDLE_CLI = 'import os\nprint("working", flush=True)\n' + READ_STDIN
# FR 14/22: today's help line, whatever the toggle says.
HELP = "c Claude x Codex s Spectre"  # The footer's last line: its harnesses.
TITLE_ON = "Galaxy Map: show · w Warmup: ON"
TITLE_OFF = "Galaxy Map: show · w Warmup: OFF"
BRIEF_A = (
    "New gmap session for work-a — status: open, assignee: liara.\n"
    "Current A\n"
    "Labels: gmap:show, project:a\n"
    "\n"
    "State may be stale — run `bd show work-a` to verify"
    " and confirm your plan before acting."
)


class SidebarWarmup(Fixture):
    def setUp(self):
        super().setUp()
        source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = str(source)
        os.environ["PYTHONPATH"] = str(source)
        imported = subprocess.run([sys.executable, "-c", "import gmap.sidebar; print(gmap.sidebar.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), source / "gmap/sidebar.py")
        self.config_dir = Path(self.temp.name) / "config"
        (self.config_dir / "gmap").mkdir(parents=True)
        self.argv_log = Path(self.temp.name) / "argv.json"
        self.stdin_log = Path(self.temp.name) / "stdin.log"
        for env in (os.environ, self.env):
            env.update(XDG_CONFIG_HOME=str(self.config_dir), GMAP_ARGV_LOG=str(self.argv_log),
                       GMAP_STDIN_LOG=str(self.stdin_log))
        self.config("[harness.claude]\n[harness.codex]\n[harness.spectre]\n")
        # Private server without user configuration; keys typed into the PTY
        # arrive within tmux paste detection, so keep that off.
        subprocess.run(["tmux", "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
                        "new-session", "-d", "-s", "unrelated", "sleep", "600"],
                       check=True, timeout=10, env=self.env)
        subprocess.run(["tmux", "-S", self.env["GMAP_TMUX_SOCKET"], "set-option", "-g",
                        "assume-paste-time", "0"], check=True, timeout=10)
        self.frontend = sidebar.frontend_name(self.root)

    # Helpers -------------------------------------------------------------
    def config(self, text):
        (self.config_dir / "gmap" / "config.toml").write_text(text)

    def frontend_pty(self, columns=120, lines=30):
        """Default `gmap` in a PTY; returns (pid, fd)."""
        import fcntl
        import struct
        import termios
        with warnings.catch_warnings():  # The child only sizes, chdirs and execs.
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", lines, columns, 0, 0))
            os.chdir(self.root)
            os.execve(self.gmap, [self.gmap], self.env)

        def drain():
            while True:
                try:
                    if not os.read(fd, 65536):
                        return
                except OSError:
                    return
        threading.Thread(target=drain, daemon=True).start()

        def stop():
            try:
                os.kill(pid, 15)
                os.waitpid(pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            os.close(fd)
        self.addCleanup(stop)
        return pid, fd

    def until(self, check, what, timeout=10):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
            except ValueError:  # tmux target not created yet.
                result = None
            if result:
                return result
            time.sleep(.05)
        self.fail(f"timed out: {what}: {self.screen_or_none()}")

    def screen(self):
        pane = sessions.tmux("list-panes", "-t", "=" + self.frontend, "-F", "#{pane_id}").split()[0]
        return sessions.tmux("capture-pane", "-p", "-t", pane)

    def screen_or_none(self):
        try:
            return self.screen()
        except (ValueError, IndexError):
            return None

    def footer(self):
        return self.screen().splitlines()[-1]

    def title(self):
        """The title line without the busy spinner at its right end (FR 23)."""
        return self.screen().splitlines()[0].rstrip().rstrip(sidebar.SPINNER).rstrip()

    def wait_exit(self, pid):
        def reaped():
            child, status = os.waitpid(pid, os.WNOHANG)
            return child and [os.waitstatus_to_exitcode(status)]
        return self.until(reaped, "frontend exit")[0]

    def alive(self, work_id):
        session = sessions.inspect(self.root, work_id)
        return session if session and session["state"] == "Alive" else None

    def started(self, fd):
        """The sidebar is up on the complete work list (a), work-b first."""
        self.until(lambda: "Galaxy Map" in self.screen(), "sidebar ready")
        os.write(fd, b"a")
        self.until(lambda: "work-a" in self.screen() and "work-b" in self.screen(), "rows")

    def stdin_bytes(self):
        return self.stdin_log.read_bytes() if self.stdin_log.exists() else b""

    # J-toggle ------------------------------------------------------------
    def test_toggle_flips_survives_refresh_and_resets_next_run(self):  # AC16-r1, r2, r3
        pid, fd = self.frontend_pty()
        self.started(fd)
        self.until(lambda: self.title() == TITLE_ON, "warmup ON at startup")
        self.assertEqual(self.footer(), HELP)
        os.write(fd, b"w")
        self.until(lambda: self.title() == TITLE_OFF, "w turns warmup OFF")
        self.assertEqual(self.footer(), HELP)
        self.records.append(dict(id="work-d", title="Current D", status="open",
                                 labels=["gmap:show", "project:a"]))
        self.save()
        os.write(fd, b"r")
        self.until(lambda: "work-d" in self.screen(), "refresh applied")
        self.assertEqual(self.title(), TITLE_OFF)
        os.write(fd, b"w")
        self.until(lambda: self.title() == TITLE_ON, "w turns warmup back ON")
        os.write(fd, b"w")
        self.until(lambda: self.title() == TITLE_OFF, "OFF before quitting")
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)
        pid, fd = self.frontend_pty()
        self.until(lambda: "Galaxy Map" in self.screen(), "second sidebar ready")
        os.write(fd, b"a")
        self.until(lambda: "Galaxy Map: show" in self.screen(), "second sidebar on all")
        self.assertEqual(self.title(), TITLE_ON)
        self.assertEqual(self.footer(), HELP)
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)

    # J-sidebar-inject ----------------------------------------------------
    def test_c_appends_the_briefing_while_on_and_launches_bare_while_off(self):  # AC16-r4
        self.config(CLAUDE)
        self.executable("claude", ARGV_RECORDER)
        pid, fd = self.frontend_pty()
        self.started(fd)
        os.write(fd, b"jc")  # work-a sits below in_progress work-b.
        session = self.until(lambda: self.alive("work-a"), "work-a start")
        self.wait_output(session, "NATIVE")
        self.assertEqual(json.loads(self.argv_log.read_text()), ["--model", "opus", BRIEF_A])
        back_to_sidebar(self.root)
        os.write(fd, b"w")
        self.until(lambda: self.title() == TITLE_OFF, "warmup OFF")
        os.write(fd, b"j")  # Alive work-a now sorts first; work-b is below it.
        self.until(lambda: "work-b" in self.screen().splitlines()[2], "work-b second")
        os.write(fd, b"c")
        session = self.until(lambda: self.alive("work-b"), "work-b start")
        self.wait_output(session, "NATIVE")
        self.assertEqual(json.loads(self.argv_log.read_text()), ["--model", "opus"])
        back_to_sidebar(self.root)
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)

    def test_paste_harness_gets_the_briefing_typed_into_its_pane(self):  # AC16-r5
        self.config(HERMES)
        self.executable("hermes-cli", IDLE_CLI)
        pid, fd = self.frontend_pty()
        self.started(fd)
        os.write(fd, b"jp")
        expected = BRIEF_A.encode() + b"\n"
        self.until(lambda: self.stdin_bytes() == expected, "briefing pasted", timeout=20)
        session = self.alive("work-a")
        screen = sessions.tmux("capture-pane", "-p", "-J", "-t", session["pane"])
        self.assertIn("ready> " + BRIEF_A, screen)
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)

    def test_never_idle_paste_leaves_the_timeout_in_the_status(self):  # FR 30
        self.config(HERMES + "[warmup]\npaste_wait = 2\n")
        self.executable("hermes-cli", NEVER_IDLE_CLI)
        pid, fd = self.frontend_pty()
        self.started(fd)
        os.write(fd, b"jp")
        # The status line is cut at the sidebar width like any long line.
        self.until(lambda: "warmup: hermes did not reach idle within 2s;" in self.screen(),
                   "timeout status")
        self.assertEqual(self.alive("work-a")["state"], "Alive")
        self.assertEqual(self.stdin_bytes(), b"")
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)
