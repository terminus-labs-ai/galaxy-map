"""gmap-187 journeys through the installed sidebar in a real PTY.

A private tmux socket and deterministic fixture tracker/native substitutes
are used.  The sidebar, its restore modal, background launch path and tmux
pane reads are real; the snapshot is isolated under XDG_STATE_HOME.
"""
import fcntl
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import termios
import threading
import time
import warnings

from tests.fixtures import Fixture, back_to_sidebar
from gmap import sessions

FAKE_SYSTEMD_RUN = (
    "import os, sys\n"
    "rest = sys.argv[sys.argv.index('--') + 1:]\n"
    "sys.exit(os.execvpe(rest[0], rest, dict(os.environ)))\n"
)
FAKE_SYSTEMCTL = (
    "import os, sys, time\n"
    "if 'show' in sys.argv:\n"
    "    armed = os.environ.get('GMAP_GATE_ARMED')\n"
    "    gate = os.environ.get('GMAP_LAUNCH_GATE')\n"
    "    started = os.environ.get('GMAP_LAUNCH_STARTED')\n"
    "    if armed and gate and os.path.exists(armed):\n"
    "        if started:\n"
    "            open(started, 'w').close()\n"
    "        deadline = time.monotonic() + 30\n"
    "        while not os.path.exists(gate) and time.monotonic() < deadline:\n"
    "            time.sleep(.02)\n"
    "    print('inactive')\n"
    "sys.exit(0)\n"
)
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
IDLE_CLI = (
    "import os, time\n"
    'print("booting", flush=True)\n'
    "time.sleep(1)\n"
    'print("ready> ", end="", flush=True)\n' + READ_STDIN
)
SPECTRE_PASTE = (
    "[harness.spectre]\n"
    'command = ["sr2-spectre", "--agent", "{agent}", "--session-id", "{session_id}"]\n'
    'agents = "sr2"\n'
    "idle = '^ready>\\s*$'\n"
    'inject = "paste"\n'
)
PRESETS = "[harness.claude]\n[harness.codex]\n"
BRIEF_A = (
    "New gmap session for work-a — status: open, assignee: liara.\n"
    "Current A\n"
    "Labels: gmap:show, project:a\n"
    "\n"
    "State may be stale — run `bd show work-a` to verify"
    " and confirm your plan before acting."
)
ALIVE_GLYPH = "▶"  # SESSION_ICONS["Alive"]; rows never render the word "Alive".


class RestoreRelaunchJourney(Fixture):
    def setUp(self):
        super().setUp()
        self.transcripts = []
        self.env["GMAP_PLATFORM"] = os.environ["GMAP_PLATFORM"] = "linux"
        self.state_dir = Path(self.temp.name) / "state"
        self.env["XDG_STATE_HOME"] = os.environ["XDG_STATE_HOME"] = str(self.state_dir)
        self.config_dir = Path(self.temp.name) / "config"
        (self.config_dir / "gmap").mkdir(parents=True)
        self.argv_log = Path(self.temp.name) / "argv.json"
        self.stdin_log = Path(self.temp.name) / "stdin.log"
        self.launch_gate = Path(self.temp.name) / "launch.gate"
        self.gate_armed = Path(self.temp.name) / "gate.armed"
        for env in (self.env, os.environ):
            env.update(
                XDG_CONFIG_HOME=str(self.config_dir),
                GMAP_ARGV_LOG=str(self.argv_log),
                GMAP_STDIN_LOG=str(self.stdin_log),
                GMAP_LAUNCH_GATE=str(self.launch_gate),
                GMAP_GATE_ARMED=str(self.gate_armed),
                PYTHONPATH=str(Path(__file__).resolve().parents[2] / "src"),
            )
        self.executable("systemd-run", FAKE_SYSTEMD_RUN)
        self.executable("systemctl", FAKE_SYSTEMCTL)
        self.executable("claude", ARGV_RECORDER)
        self.executable("sr2-spectre", IDLE_CLI)
        self.frontend = sessions.identity(self.root, "\0sidebar")
        # A private server without user configuration and without tmux's
        # assume-paste-time coalescing, so keys and briefing pastes are real.
        subprocess.run(
            ["tmux", "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
             "new-session", "-d", "-s", "unrelated", "sleep", "600"],
            check=True, timeout=10, env=self.env,
        )
        subprocess.run(
            ["tmux", "-S", self.env["GMAP_TMUX_SOCKET"], "set-option", "-g",
             "assume-paste-time", "0"],
            check=True, timeout=10,
        )

    def config(self, text):
        (self.config_dir / "gmap" / "config.toml").write_text(text)

    def frontend_pty(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
            os.chdir(self.root)
            os.execvpe(self.gmap, [self.gmap], self.env)
        self.transcripts.append(bytearray())
        output = self.transcripts[-1]

        def drain():
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                output.extend(chunk)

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

    def until(self, check, description, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                found = check()
            except (ValueError, FileNotFoundError, json.JSONDecodeError, IndexError):
                found = None
            if found:
                return found
            time.sleep(.04)
        self.fail(f"timed out: {description}")

    def exit_code(self, pid):
        def exited():
            child, status = os.waitpid(pid, os.WNOHANG)
            return [os.waitstatus_to_exitcode(status)] if child else None

        return self.until(exited, "sidebar client exits")[0]

    def sidebar_pane(self):
        rows = sessions.tmux(
            "list-panes", "-s", "-t", "=" + self.frontend, "-F",
            "#{pane_id}\t#{pane_dead}\t#{pane_start_command}",
        ).splitlines()
        panes = [row.split("\t") for row in rows]
        living = [p for p in panes if p[1] == "0" and "gmap.sidebar" in p[2]]
        self.assertEqual(len(living), 1, rows)
        return living[0][0]

    def screen(self):
        return sessions.tmux("capture-pane", "-p", "-t", self.sidebar_pane())

    def footer(self, text):
        return " ".join(text.splitlines()[-4:]).lower()

    def wait_screen(self, predicate, description):
        return self.until(
            lambda: (lambda text: text if predicate(text) else None)(self.screen()),
            description,
        )

    def row_line(self, work_id):
        """The screen row naming work_id, or None while it is not drawn."""
        return next(
            (line for line in self.screen().splitlines()[1:] if work_id in line), None
        )

    def start_sidebar(self, gate=False):
        if gate:
            self.gate_armed.touch()
            self.addCleanup(self.launch_gate.touch)
        pid, fd = self.frontend_pty()
        self.wait_screen(lambda t: "Galaxy Map" in t, "sidebar started")
        if gate:
            self.gate_armed.unlink()
        return pid, fd

    def entry(self, work_id, harness="claude", agent=None):
        return dict(root=str(self.root), work_id=work_id, harness=harness, agent=agent)

    def write_snapshot(self, *entries):
        self.snapshot().parent.mkdir(parents=True, exist_ok=True)
        self.snapshot().write_text(json.dumps(dict(version=1, sessions=list(entries))))

    def snapshot(self):
        return self.state_dir / "gmap" / "sessions.json"

    def snapshot_entries(self):
        return json.loads(self.snapshot().read_text())["sessions"]

    def alive(self, work_id):
        session = sessions.inspect(self.root, work_id)
        return session if session and session["state"] == "Alive" else None

    def pane_option(self, work_id, key):
        session = self.until(lambda: self.alive(work_id), work_id + " alive")
        value = sessions.tmux(
            "show-options", "-p", "-t", session["pane"], "-v", "@gmap-" + key
        )
        return json.loads(value) if key in ("work", "workspace", "root") else value

    def stdin_bytes(self):
        return self.stdin_log.read_bytes() if self.stdin_log.exists() else b""

    def argv(self):
        return json.loads(self.argv_log.read_text())

    def close(self, pid, fd):
        # A relaunched session takes the focus only when the sidebar loop
        # collects its launch; in a failing run (relaunch not implemented) no
        # session ever takes it.  Select the sidebar directly when no work
        # session holds the focus, else wait for the focus to land.
        try:
            back_to_sidebar(self.root, timeout=3)
        except AssertionError:
            sessions.tmux("select-pane", "-t", self.sidebar_pane())
        os.write(fd, b"q")
        self.assertEqual(self.exit_code(pid), 0)

    # AC6-r1: the required single-row journey, with a recorded Spectre agent.
    def test_restore_one_row_relaunches_with_recorded_harness_and_agent(self):  # AC6-r1
        self.config(PRESETS + SPECTRE_PASTE)
        self.write_snapshot(self.entry("work-a", harness="spectre", agent="miranda"))
        pid, fd = self.start_sidebar()
        os.write(fd, b"u")
        self.wait_screen(lambda t: "work-a" in t and "spectre" in t, "restore list open")
        os.write(fd, b"\r")
        self.assertEqual(self.pane_option("work-a", "work"), "work-a")
        self.assertEqual(self.pane_option("work-a", "harness"), "spectre")
        self.assertEqual(self.pane_option("work-a", "agent"), "miranda")
        self.until(lambda: ALIVE_GLYPH in (self.row_line("work-a") or ""),
                   "restored row drawn Alive")
        self.close(pid, fd)

    # AC6-r2: space toggles rows, j moves, Enter activates the toggled set.
    def test_restore_two_toggled_rows_relaunch_each_with_own_recording(self):  # AC6-r2
        self.config(PRESETS + SPECTRE_PASTE)
        self.write_snapshot(
            self.entry("work-a", harness="claude"),
            self.entry("work-b", harness="spectre", agent="edi"),
        )
        pid, fd = self.start_sidebar()
        os.write(fd, b"u")
        self.wait_screen(lambda t: "work-a" in t and "work-b" in t, "restore list open")
        os.write(fd, b" j \r")
        self.assertEqual(self.pane_option("work-a", "work"), "work-a")
        self.assertEqual(self.pane_option("work-b", "work"), "work-b")
        self.assertEqual(self.pane_option("work-a", "harness"), "claude")
        self.assertEqual(self.pane_option("work-b", "harness"), "spectre")
        self.assertEqual(self.pane_option("work-b", "agent"), "edi")
        self.until(
            lambda: all(ALIVE_GLYPH in (self.row_line(w) or "")
                        for w in ("work-a", "work-b")),
            "both restored rows drawn Alive",
        )
        self.close(pid, fd)

    # AC6-r3
    def test_restore_all_key_relaunches_every_row(self):  # AC6-r3
        self.config(PRESETS)
        self.write_snapshot(
            self.entry("work-a"), self.entry("work-b"), self.entry("work-c")
        )
        pid, fd = self.start_sidebar()
        os.write(fd, b"u")
        self.wait_screen(
            lambda t: all(work in t for work in ("work-a", "work-b", "work-c")),
            "restore list with three rows",
        )
        os.write(fd, b"a")
        for work_id in ("work-a", "work-b", "work-c"):
            self.assertEqual(self.pane_option(work_id, "work"), work_id)
            self.assertEqual(self.pane_option(work_id, "harness"), "claude")
        self.until(
            lambda: all(ALIVE_GLYPH in (self.row_line(w) or "")
                        for w in ("work-a", "work-b", "work-c")),
            "all restored rows drawn Alive",
        )
        self.close(pid, fd)

    # AC6-r4: work-z is a real open record with no matching manifest folder.
    def test_restore_all_isolates_unfiled_record_failure(self):  # AC6-r4
        self.config(PRESETS)
        self.records.append(
            dict(id="work-z", title="Unfiled", status="open",
                 labels=["gmap:show"])
        )
        self.save()
        self.write_snapshot(self.entry("work-a"), self.entry("work-z"))
        pid, fd = self.start_sidebar()
        os.write(fd, b"u")
        self.wait_screen(lambda t: "work-a" in t and "work-z" in t, "restore list open")
        os.write(fd, b"a")
        # The good row launches first; the failing row reports on its own.
        self.assertEqual(self.pane_option("work-a", "work"), "work-a")
        self.wait_screen(
            lambda t: "launch: Unfiled record" in t, "unfiled row error"
        )
        remaining = {entry["work_id"] for entry in self.snapshot_entries()}
        self.assertIn("work-z", remaining)
        self.until(lambda: ALIVE_GLYPH in (self.row_line("work-a") or ""),
                   "good restored row drawn Alive")
        # Amendment 1 (FR 3): every live pane is in the snapshot, so work-a's
        # entry stays — but a live session is no longer offered for restore.
        # Reopen the list: only the failing work-z row is offered.
        sessions.tmux("select-pane", "-t", self.sidebar_pane())
        os.write(fd, b"u")
        self.wait_screen(
            lambda t: "Restore sessions" in t and "work-z" in t, "restore list reopened")
        self.assertNotIn("work-a", self.screen())
        os.write(fd, b"q")  # Dismiss the reopened list; close() quits next.
        self.close(pid, fd)

    # AC7-r1
    def test_restore_with_warmup_off_launches_bare_without_briefing(self):  # AC7-r1
        self.config(
            '[harness.claude]\ncommand = ["claude", "--model", "opus"]\n'
            "[harness.codex]\n"
        )
        self.write_snapshot(self.entry("work-a"))
        pid, fd = self.start_sidebar()
        os.write(fd, b"w")
        self.wait_screen(lambda t: "Warmup: OFF" in t, "warmup off")
        os.write(fd, b"u")
        self.wait_screen(lambda t: "work-a" in t, "restore list open")
        os.write(fd, b"\r")
        session = self.until(lambda: self.alive("work-a"), "work-a relaunched")
        self.wait_output(session, "NATIVE")
        self.assertEqual(self.argv(), ["--model", "opus"])
        screen = sessions.tmux("capture-pane", "-p", "-J", "-t", session["pane"])
        self.assertNotIn("New gmap session", screen)
        self.close(pid, fd)

    # AC7-r2: compare the restored paste with the same record's normal start.
    def test_restore_with_warmup_on_delivers_briefing_paste(self):  # AC7-r2
        self.config(PRESETS + SPECTRE_PASTE)
        normal = self.cli("start", "work-a", "--harness", "spectre", "--agent", "miranda")
        self.assertEqual(normal, "Alive; open with: gmap open work-a\n")
        expected = BRIEF_A.encode() + b"\n"
        self.until(lambda: self.stdin_bytes() == expected, "normal briefing pasted", timeout=15)
        normal_screen = sessions.tmux(
            "capture-pane", "-p", "-J", "-t", sessions.inspect(self.root, "work-a")["pane"]
        )
        self.assertIn("ready> " + BRIEF_A, normal_screen)
        sessions.tmux("kill-server")
        self.stdin_log.unlink()
        self.argv_log.unlink(missing_ok=True)
        self.write_snapshot(self.entry("work-a", harness="spectre", agent="miranda"))
        pid, fd = self.start_sidebar()
        os.write(fd, b"u")
        self.wait_screen(lambda t: "work-a" in t and "spectre" in t, "restore list open")
        os.write(fd, b"\r")
        session = self.until(lambda: self.alive("work-a"), "work-a relaunched")
        self.until(lambda: self.stdin_bytes() == expected, "restored briefing pasted", timeout=15)
        restored_screen = sessions.tmux("capture-pane", "-p", "-J", "-t", session["pane"])
        self.assertIn("ready> " + BRIEF_A, restored_screen)
        self.assertEqual(self.pane_option("work-a", "agent"), "miranda")
        self.until(lambda: ALIVE_GLYPH in (self.row_line("work-a") or ""),
                   "restored row drawn Alive")
        self.close(pid, fd)
