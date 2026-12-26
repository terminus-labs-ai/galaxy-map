"""gmap-186 (AC 3, 5): the sidebar restore list in the real PTY frontend.

Drives the installed gmap in a PTY against a private tmux socket and the
fixture tracker/native substitutes.  The snapshot lives under a per-test
XDG_STATE_HOME, so the tests never touch the developer's state directory.

Boundaries substituted: the platform (GMAP_PLATFORM=linux with fake
systemd-run and systemctl), the native harnesses (fixtures) and tmux (a
private socket server).  The sidebar itself, its curses UI, its tracker
reads and its tmux pane reads are real.
"""
import fcntl
import json
import os
from pathlib import Path
import struct
import termios
import threading
import time
import warnings

from tests.fixtures import Fixture
from gmap import sessions

FAKE_SYSTEMD_RUN = (
    "import os, sys\n"
    "rest = sys.argv[sys.argv.index('--') + 1:]\n"
    "sys.exit(os.execvpe(rest[0], rest, dict(os.environ)))\n"
)

FAKE_SYSTEMCTL = (
    "import sys\n"
    "if 'show' in sys.argv:\n"
    "    print('inactive')\n"
    "sys.exit(0)\n"
)


class RestoreListJourney(Fixture):
    def setUp(self):
        super().setUp()
        self.transcripts = []
        self.env["GMAP_PLATFORM"] = os.environ["GMAP_PLATFORM"] = "linux"
        self.state_dir = Path(self.temp.name) / "state"
        self.env["XDG_STATE_HOME"] = os.environ["XDG_STATE_HOME"] = str(self.state_dir)
        self.executable("systemd-run", FAKE_SYSTEMD_RUN)
        self.executable("systemctl", FAKE_SYSTEMCTL)
        self.frontend = sessions.identity(self.root, "\0sidebar")
        self.executable("claude", '''import os, sys
print("NATIVE", os.getcwd(), repr(sys.argv[1:]), flush=True)
print("NATIVE READY", flush=True)
for line in sys.stdin:
    print("USER:" + line.strip(), flush=True)
    if line.strip() == "quit": break
''')

    # PTY frontend --------------------------------------------------------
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

    def until(self, check, description, timeout=30):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                found = check()
            except (ValueError, FileNotFoundError, json.JSONDecodeError, IndexError):
                found = None
            if found:
                return found
            time.sleep(.04)
        self.fail(f"timed out: {description}; PTYs={list(map(bytes, self.transcripts))!r}")

    def exit_code(self, pid):
        def exited():
            child, status = os.waitpid(pid, os.WNOHANG)
            return [os.waitstatus_to_exitcode(status)] if child else None
        return self.until(exited, "sidebar client exits")[0]

    # Sidebar screen ------------------------------------------------------
    def sidebar_pane(self):
        rows = sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend,
                             "-F", "#{pane_id}\t#{pane_dead}\t#{pane_start_command}").splitlines()
        panes = [row.split("\t") for row in rows]
        living = [p for p in panes if p[1] == "0" and "gmap.sidebar" in p[2]]
        self.assertEqual(len(living), 1, rows)
        return living[0][0]

    def screen(self):
        return sessions.tmux("capture-pane", "-p", "-t", self.sidebar_pane())

    def footer(self, text):
        return " ".join(text.splitlines()[-4:]).lower()

    def wait_screen(self, predicate, description):
        return self.until(lambda: (lambda text: text if predicate(text) else None)(self.screen()),
                          description)

    # Snapshot ------------------------------------------------------------
    def snapshot(self):
        return self.state_dir / "gmap" / "sessions.json"

    def entry(self, work_id, root=None, harness="claude", agent="miranda"):
        return dict(root=str(self.root if root is None else root),
                    work_id=work_id, harness=harness, agent=agent)

    def write_snapshot(self, *entries):
        self.snapshot().parent.mkdir(parents=True, exist_ok=True)
        self.snapshot().write_text(json.dumps(dict(version=1, sessions=list(entries))))

    def snapshot_entries(self):
        return json.loads(self.snapshot().read_text())["sessions"]

    # AC 3 ----------------------------------------------------------------
    def test_start_offers_restore_and_u_lists_both_candidates(self):  # AC3-r1
        self.write_snapshot(self.entry("work-a"), self.entry("work-b", harness="spectre"))
        pid, fd = self.frontend_pty()
        main = self.wait_screen(lambda t: "Galaxy Map" in t, "sidebar started")
        self.assertIn("u: restore 2 sessions", self.footer(main))
        os.write(fd, b"u")
        listing = self.wait_screen(
            lambda t: "work-a" in t and "work-b" in t, "restore list with both candidates")
        self.assertIn("claude", listing)
        self.assertIn("spectre", listing)
        self.assertIn("miranda", listing)
        os.write(fd, b"q")
        self.wait_screen(lambda t: "Galaxy Map" in t and "enter select" in self.footer(t),
                         "restore list closed; main help restored")
        os.write(fd, b"q")
        self.assertEqual(self.exit_code(pid), 0)

    # AC 5 ----------------------------------------------------------------
    def test_dismiss_removes_entries_and_restart_offers_nothing(self):  # AC5-r1 + AC5-r2
        self.write_snapshot(self.entry("work-a"), self.entry("work-b"))
        pid, fd = self.frontend_pty()
        main = self.wait_screen(lambda t: "Galaxy Map" in t, "sidebar started")
        self.assertIn("u: restore 2 sessions", self.footer(main))
        os.write(fd, b"u")
        self.wait_screen(lambda t: "work-a" in t and "work-b" in t, "restore list open")
        os.write(fd, b"\x1b")  # Esc dismisses the list.
        self.wait_screen(lambda t: "Galaxy Map" in t and "work-a" not in t,
                         "list dismissed")
        self.assertEqual(self.snapshot_entries(), [])
        os.write(fd, b"u")
        after = self.wait_screen(lambda t: "Galaxy Map" in t, "main list after u")
        self.assertNotIn("work-a", after)
        self.assertNotIn("work-b", after)
        self.assertNotIn("restore", self.footer(after))
        os.write(fd, b"q")
        self.assertEqual(self.exit_code(pid), 0)
        # Simulated reboot: a fresh sidebar start with no live panes offers nothing.
        pid2, fd2 = self.frontend_pty()
        restarted = self.wait_screen(lambda t: "Galaxy Map" in t, "sidebar restarted")
        self.assertNotIn("restore", self.footer(restarted))
        os.write(fd2, b"u")
        after2 = self.wait_screen(lambda t: "Galaxy Map" in t, "main list after second u")
        self.assertNotIn("restore", self.footer(after2))
        os.write(fd2, b"q")
        self.assertEqual(self.exit_code(pid2), 0)
