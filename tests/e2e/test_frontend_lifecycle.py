"""J5-J7: installed CLI/curses/tmux with rooted tracker/native substitutes."""
import fcntl
import json
import os
import re
from pathlib import Path
import shlex
import struct
import subprocess
import sys
import termios
import threading
import time
import warnings

from tests.fixtures import Fixture
from gmap import sessions


class FrontendLifecycleJourneys(Fixture):
    def setUp(self):
        super().setUp()
        self.source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = str(self.source)
        os.environ["PYTHONPATH"] = str(self.source)
        self.assertEqual(Path(sessions.__file__).resolve(), self.source / "gmap/sessions.py")
        self.assertIn("from gmap.cli import main", Path(self.gmap).read_text())
        imported = subprocess.run([sys.executable, "-c", "import gmap.cli; print(gmap.cli.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), self.source / "gmap/cli.py")
        subprocess.run(["tmux", "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
                        "new-session", "-d", "-s", "unrelated", "sleep", "600"],
                       check=True, timeout=10)
        sessions.tmux("set-option", "-g", "assume-paste-time", "0")
        self.unrelated_panes = self.pane_rows("=unrelated")
        self.frontend = sessions.identity(self.root, "\0sidebar")
        self.outputs = []
        self.original_data = (self.root / "data.json").read_text()
        self.original_mappings = {p: p.read_text() for p in self.root.glob("*/.gmap.yaml")}

    def pty(self, args=None):
        argv = [self.gmap] if args is None else sessions.command(*args)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
            os.chdir(self.root)
            os.execvpe(argv[0], argv, self.env)
        output = bytearray()
        self.outputs.append(output)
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
        return pid, fd, output

    def until(self, check, what, timeout=30):  # gmap-157: slow-CI headroom; macOS suites ran 600-705s vs ubuntu 381s, and j5 hit the old 8s ceiling on "usable sidebar selected".
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
            except ValueError:
                result = None
            if result:
                return result
            time.sleep(.04)
        self.fail(f"timed out: {what}; PTYs={list(map(bytes, self.outputs))!r}")

    def exit_code(self, pid):
        def exited():
            child, status = os.waitpid(pid, os.WNOHANG)
            return [os.waitstatus_to_exitcode(status)] if child else None
        return self.until(exited, "outer client exits")[0]

    def pane_rows(self, target):
        scope = [] if target.startswith("@") else ["-s"]
        return sessions.tmux("list-panes", *scope, "-t", target, "-F",
                             "#{window_id}\t#{pane_id}\t#{pane_dead}\t#{pane_pid}\t"
                             "#{pane_start_command}").splitlines()
        # No pane_current_command: tmux 3.6 reports "tmux" for a running
        # child at times, so it is not a stable identity; the PID and start
        # command are.

    def living_sidebar(self):
        rows = [row.split("\t") for row in self.pane_rows("=" + self.frontend)]
        return [r for r in rows if r[2] == "0" and "gmap.sidebar" in r[4]]

    def sidebar_ready(self):
        def ready():
            rows = self.living_sidebar()
            if len(rows) != 1:
                return None
            pane = rows[0][1]
            text = sessions.tmux("capture-pane", "-p", "-t", pane)
            active = sessions.tmux("list-panes", "-t", "=" + self.frontend,
                                   "-F", "#{pane_id}\t#{pane_active}").splitlines()
            return rows[0] if ("work-a Current A" in text or "No active work. a: show / open" in text) and pane + "\t1" in active else None
        row = self.until(ready, "usable sidebar selected")
        self.assertEqual(sessions.tmux("show-environment", "-t", "=" + self.frontend, "PYTHONPATH"),
                         "PYTHONPATH=" + str(self.source))
        return row

    def viewer_ready(self, sidebar, work):
        """Wait for the real viewer to finish attaching before freezing its PID."""
        def ready():
            viewers = [r.split("\t") for r in self.pane_rows(sidebar[0])
                       if r.split("\t")[1] != sidebar[1]]
            if len(viewers) != 1 or viewers[0][2] != "0":
                return None
            viewer = viewers[0]
            clients = sessions.tmux("list-clients", "-t", work["name"], "-F",
                                    "#{client_pid}").splitlines()
            text = sessions.tmux("capture-pane", "-p", "-t", viewer[1])
            return viewer if viewer[3] in clients and "NATIVE" in text else None
        return self.until(ready, "viewer displays attached native work")

    def start_work(self, fd):
        # Enter all mode for the original full-list launch journey.
        os.write(fd, b"a")
        self.until(lambda: "work-a Current A" in sessions.tmux(
            "capture-pane", "-p", "-t", self.sidebar_ready()[1]), "all work ready")
        # Priority order initially puts work-b before open work-a.
        os.write(fd, b"j")
        self.until(lambda: re.search(r"\x1b\[[0-9;]*7[0-9;]*m[^\n]*work-a",
                   sessions.tmux("capture-pane", "-p", "-e", "-t", self.sidebar_ready()[1])),
                   "work-a selected")
        os.write(fd, b"c")
        def alive():
            work = sessions.inspect(self.root, "work-a")
            return work if work and work["state"] == "Alive" else None
        work = self.until(alive, "native work started")
        self.wait_output(work, "NATIVE")
        # The start focuses the new session last; selecting a pane before
        # that loses the focus to it again.
        sidebar = self.living_sidebar()[0]
        self.until(lambda: sidebar[1] + "\t0" in sessions.tmux(
            "list-panes", "-t", sidebar[0], "-F", "#{pane_id}\t#{pane_active}").splitlines(),
            "new session focused")
        return work

    def extra_window(self):
        window = sessions.tmux("new-window", "-P", "-F", "#{window_id}", "-t",
                               "=" + self.frontend + ":", "sleep", "600")
        rows = self.pane_rows(window)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].split("\t")[-1], "sleep 600")
        return window, rows

    def select(self, row):
        sessions.tmux("select-window", "-t", row[0])
        sessions.tmux("select-pane", "-t", row[1])
        self.sidebar_ready()

    def clients(self, target):
        return sessions.tmux("list-clients", "-t", target, "-F",
                             "#{client_tty}\t#{client_pid}\t#{session_id}").splitlines()

    def assert_survivors(self, extra, work, unrelated=None):
        window, rows = extra
        self.assertEqual(self.pane_rows("=unrelated"), self.unrelated_panes)
        for unrelated_pane in self.unrelated_panes:
            os.kill(int(unrelated_pane.split("\t")[3]), 0)
        self.assertEqual(self.pane_rows(window), rows)
        for row in rows:
            os.kill(int(row.split("\t")[3]), 0)
        self.assertEqual(sessions.inspect(self.root, "work-a"), work)
        os.kill(int(work["pid"]), 0)
        sessions.tmux("send-keys", "-t", work["pane"], "preserved", "Enter")
        self.wait_output(work, "USER:preserved")
        if unrelated is not None:
            self.assertEqual(self.clients("=unrelated"), unrelated)
            for row in unrelated:
                os.kill(int(row.split("\t")[1]), 0)
        self.assertEqual((self.root / "data.json").read_text(), self.original_data)
        self.assertEqual({p: p.read_text() for p in self.original_mappings}, self.original_mappings)

    def root_released(self):
        def unlocked():
            with sessions.controller(self.root):
                return True
        self.until(unlocked, "root controller released")

    def assert_association(self, row, work):
        pattern = r"a\s+▶ ○ work-a\s+Current A"
        self.until(lambda: re.search(pattern, sessions.tmux("capture-pane", "-p", "-t", row[1])),
                   "sidebar association rows loaded")
        text = sessions.tmux("capture-pane", "-p", "-t", row[1])
        self.assertRegex(text, pattern)
        self.until(lambda: work["name"] in sessions.tmux("list-clients", "-F", "#{session_id}"),
                   "native viewer association restored")

    def test_j5_quit_extra_window_exits_and_reopen_preserves_work_and_unrelated_client(self):
        unrelated_pid, _, _ = self.pty(["attach-session", "-t", "=unrelated"])
        unrelated = self.until(lambda: self.clients("=unrelated"), "unrelated attached client")
        pid, fd, _ = self.pty()
        old = self.sidebar_ready()
        work = self.start_work(fd)
        extra = self.extra_window()
        self.select(old)
        os.write(fd, b"q")
        self.assertEqual(self.exit_code(pid), 0)
        self.until(lambda: not self.living_sidebar(), "owned sidebar cleanup")
        self.assertEqual(self.clients("=" + self.frontend), [])
        self.assertEqual(self.pane_rows("=" + self.frontend), extra[1])
        self.root_released()
        self.assert_survivors(extra, work, unrelated)
        os.kill(unrelated_pid, 0)

        reopened, new_fd, _ = self.pty()
        new = self.sidebar_ready()
        self.assertNotEqual(new[0], old[0])
        self.assertNotEqual(new[1], old[1])
        self.assert_association(new, work)
        os.write(new_fd, b"?")
        self.until(lambda: "send Ctrl-b to work terminal" in
                   sessions.tmux("capture-pane", "-p", "-t", new[1]), "new sidebar accepts keys")
        os.write(new_fd, b"\x1b")
        self.assert_survivors(extra, work, unrelated)
        os.write(new_fd, b"q")
        self.assertEqual(self.exit_code(reopened), 0)

    def test_j6_external_sidebar_pane_death_reopens_without_replacing_survivors(self):
        pid, fd, _ = self.pty()
        old = self.sidebar_ready()
        work = self.start_work(fd)
        extra = self.extra_window()
        sessions.tmux("kill-pane", "-t", old[1])
        self.until(lambda: not self.living_sidebar(), "external sidebar death")
        tty = self.clients("=" + self.frontend)[0].split("\t")[0]
        sessions.tmux("detach-client", "-t", tty)
        self.assertEqual(self.exit_code(pid), 0)
        self.root_released()
        before = self.pane_rows("=" + self.frontend)
        reopened, new_fd, _ = self.pty()
        new = self.sidebar_ready()
        self.assertNotEqual(new[0], old[0])
        self.assertNotEqual(new[1], old[1])
        after = self.pane_rows("=" + self.frontend)
        self.assertTrue(set(before).issubset(after))
        self.assert_association(new, work)
        self.assert_survivors(extra, work)
        os.write(new_fd, b"q")
        self.assertEqual(self.exit_code(reopened), 0)

    def test_j7_healthy_native_detach_reattach_and_attached_rival_preserve_layout(self):
        pid, fd, _ = self.pty()
        old = self.sidebar_ready()
        work = self.start_work(fd)
        extra = self.extra_window()
        self.select(old)
        self.viewer_ready(old, work)
        layout = self.pane_rows("=" + self.frontend)
        os.write(fd, b"\x02d")
        self.assertEqual(self.exit_code(pid), 0)
        sessions.tmux("select-window", "-t", extra[0])
        reopened, new_fd, _ = self.pty()
        self.assertEqual(self.sidebar_ready(), old)
        self.assertEqual(self.pane_rows("=" + self.frontend), layout)
        self.assert_association(old, work)
        clients = self.clients("=" + self.frontend)
        rival, _, output = self.pty()
        self.assertEqual(self.exit_code(rival), 1)
        self.until(lambda: b"another gmap sidebar is open" in output, "attached rival rejection")
        self.assertEqual(self.clients("=" + self.frontend), clients)
        self.assertEqual(self.pane_rows("=" + self.frontend), layout)
        self.assert_survivors(extra, work)
        os.write(new_fd, b"q")
        self.assertEqual(self.exit_code(reopened), 0)

    def test_j7_ambiguous_living_sidebar_windows_reject_without_mutation(self):
        pid, fd, _ = self.pty()
        old = self.sidebar_ready()
        work = self.start_work(fd)
        extra = self.extra_window()
        self.select(old)
        os.write(fd, b"\x02d")
        self.assertEqual(self.exit_code(pid), 0)
        # A harmless real process bearing the same start-command marker creates ambiguity.
        command = shlex.join([sys.executable, "-c", "import time; time.sleep(600)", "gmap.sidebar"])
        sessions.tmux("new-window", "-d", "-t", "=" + self.frontend + ":", command)
        self.assertEqual(len(self.living_sidebar()), 2)
        before = self.pane_rows("=" + self.frontend)
        selected = sessions.tmux("list-windows", "-t", "=" + self.frontend,
                                 "-F", "#{window_id}\t#{window_active}")
        rival, _, output = self.pty()
        self.assertEqual(self.exit_code(rival), 1)
        self.until(lambda: b"multiple living sidebar windows" in output, "ambiguous rejection")
        self.assertEqual(self.pane_rows("=" + self.frontend), before)
        self.assertEqual(sessions.tmux("list-windows", "-t", "=" + self.frontend,
                                       "-F", "#{window_id}\t#{window_active}"), selected)
        self.assertEqual(self.clients("=" + self.frontend), [])
        self.assert_survivors(extra, work)

    def test_j7_simultaneous_healthy_reopen_attaches_one_client_without_mutation(self):
        pid, fd, _ = self.pty()
        old = self.sidebar_ready()
        work = self.start_work(fd)
        extra = self.extra_window()
        self.select(old)
        self.viewer_ready(old, work)
        layout = self.pane_rows("=" + self.frontend)
        os.write(fd, b"\x02d")
        self.assertEqual(self.exit_code(pid), 0)
        attempts = [self.pty(), self.pty()]
        rejected = {}
        def loser_exits():
            for child, _, output in attempts:
                if child not in rejected:
                    found, status = os.waitpid(child, os.WNOHANG)
                    if found:
                        rejected[child] = os.waitstatus_to_exitcode(status)
            return rejected
        self.until(loser_exits, "one racing entry rejected")
        self.assertEqual(list(rejected.values()), [1])
        losing_output = next(output for child, _, output in attempts if child in rejected)
        self.until(lambda: b"controller:" in losing_output, "racing controller rejection")
        self.until(lambda: len(self.clients("=" + self.frontend)) == 1, "one client attached")
        self.assertEqual(len(self.clients("=" + self.frontend)), 1)
        self.assertEqual(self.sidebar_ready(), old)
        self.assertEqual(self.pane_rows("=" + self.frontend), layout)
        self.assert_survivors(extra, work)
        winner = next(attempt for attempt in attempts if attempt[0] not in rejected)
        os.write(winner[1], b"q")
        self.assertEqual(self.exit_code(winner[0]), 0)

    def test_j6_retained_dead_sidebar_is_stale_and_preserved_on_reopen(self):
        pid, fd, _ = self.pty()
        old = self.sidebar_ready()
        work = self.start_work(fd)
        extra = self.extra_window()
        sessions.tmux("set-window-option", "-t", old[0], "remain-on-exit", "on")
        os.kill(int(old[3]), 9)
        self.until(lambda: sessions.tmux("display-message", "-p", "-t", old[1],
                                        "#{pane_dead}") == "1", "dead sidebar retained")
        tty = self.clients("=" + self.frontend)[0].split("\t")[0]
        sessions.tmux("detach-client", "-t", tty)
        self.assertEqual(self.exit_code(pid), 0)
        before = self.pane_rows("=" + self.frontend)
        reopened, new_fd, _ = self.pty()
        new = self.sidebar_ready()
        self.assertNotEqual(new[0], old[0])
        self.assertTrue(set(before).issubset(self.pane_rows("=" + self.frontend)))
        self.assert_association(new, work)
        self.assert_survivors(extra, work)
        os.write(new_fd, b"q")
        self.assertEqual(self.exit_code(reopened), 0)
