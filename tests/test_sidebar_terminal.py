"""Default gmap in a real PTY against a private tmux server and native substitutes."""
import fcntl
import os
import shlex
import struct
import subprocess
import termios
import threading
import time
from unittest.mock import patch
import warnings
from fixtures import Fixture, back_to_sidebar
from gmap import errlog, sessions, sidebar


class SidebarTerminal(Fixture):
    def setUp(self):
        super().setUp()
        # Private server without user configuration; "unrelated" is not gmap's.
        subprocess.run(["tmux", "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
                        "new-session", "-d", "-s", "unrelated", "sleep", "600"],
                       check=True, timeout=10)
        # Scripted keys arrive within tmux paste detection; keep C-b ; a binding.
        subprocess.run(["tmux", "-S", self.env["GMAP_TMUX_SOCKET"], "set-option", "-g",
                        "assume-paste-time", "0"], check=True, timeout=10)
        self.frontend = sidebar.frontend_name(self.root)

    def frontend_pty(self, columns=120, lines=30):
        with warnings.catch_warnings():  # The child only sizes, chdirs and execs.
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", lines, columns, 0, 0))
            os.chdir(self.root)
            os.execve(self.gmap, [self.gmap], self.env)
        output = bytearray()

        def drain():
            while True:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    return
                if not data:
                    return
                output.extend(data)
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

    def until(self, check, what, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
            except ValueError:  # tmux target not created yet.
                result = None
            if result:
                return result
            time.sleep(.05)
        self.fail(f"timed out: {what}")

    def panes(self):
        rows = sessions.tmux("list-panes", "-t", "=" + self.frontend, "-F",
                             "#{pane_id} #{pane_active} #{pane_width}").splitlines()
        return [row.split() for row in rows]

    def alive(self, work_id):
        # The pane exists before launch tags it ready; snapshot only the settled state.
        session = sessions.inspect(self.root, work_id)
        return session if session and session["state"] == "Alive" else None

    def screen(self):
        return sessions.tmux("capture-pane", "-p", "-t", self.panes()[0][0])

    def row(self, work_id):
        """Screen row of the record whose full ID is shown (fixture IDs keep no prefix)."""
        rows = [y for y, text in enumerate(self.screen().splitlines()) if work_id in text]
        if len(rows) != 1:
            raise ValueError(f"{work_id} rows: {rows}")
        return rows[0]

    def displayed(self):
        clients = sessions.tmux("list-clients", "-F", "#{session_name}\t#{session_id}")
        return [row.split("\t")[1] for row in clients.splitlines()
                if row.split("\t")[0] != self.frontend]

    def width(self, pane):
        return sessions.tmux("display-message", "-p", "-t", pane, "#{pane_width}")

    def wait_exit(self, pid):
        def reaped():
            child, status = os.waitpid(pid, os.WNOHANG)
            return child and [os.waitstatus_to_exitcode(status)]
        return self.until(reaped, "frontend exit")[0]

    def test_sidebar_terminals_quit_reopen_and_single_controller(self):
        pid, fd, _ = self.frontend_pty()
        self.until(lambda: "Galaxy Map" in self.screen(), "sidebar ready")
        os.write(fd, b"a")  # Enter all mode for the legacy inactive-row launch.
        self.until(lambda: "work-b" in self.screen(), "sidebar rows")
        os.write(fd, b"x")  # Start Codex for the selected first row: in_progress work-b sorts first.
        second = self.until(lambda: self.alive("work-b"), "work-b start")
        self.until(lambda: self.displayed() == [second["name"]], "work-b displayed")
        back_to_sidebar(self.root)
        os.write(fd, b"jc")  # Keyboard selection, then Start Claude.
        first = self.until(lambda: self.alive("work-a"), "work-a start")
        self.until(lambda: self.displayed() == [first["name"]], "work-a displayed")
        back_to_sidebar(self.root)
        self.assertEqual(sessions.inspect(self.root, "work-b"), second)
        viewer = self.panes()[1][0]
        os.write(fd, b"\r")  # Enter focuses the native terminal.
        self.until(lambda: self.panes()[1][1] == "1", "native terminal focus")
        os.write(fd, b"hello\r")
        self.wait_output(first, "USER:hello")
        os.write(fd, b"\x02;")  # Documented native tmux key back to the sidebar.
        self.until(lambda: self.panes()[0][1] == "1", "sidebar focus")
        y = self.row("work-b") + 1  # SGR mouse rows are 1-based.
        os.write(fd, b"\x1b[<0;3;%dM\x1b[<0;3;%dm" % (y, y))  # Mouse click on the work-b row.
        self.until(lambda: self.displayed() == [second["name"]], "mouse selection")
        self.until(lambda: self.width(second["pane"]) == self.width(viewer), "native size")
        before = self.width(viewer)
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", 25, 100, 0, 0))
        self.until(lambda: self.width(viewer) != before, "viewer resize")
        self.until(lambda: self.width(second["pane"]) == self.width(viewer), "native resize")
        self.until(lambda: self.panes()[0][2] == str(sidebar.WIDTH), "sidebar width kept")
        self.assertIn("work-b", self.screen())

        self.records.append(dict(id="work-c", title="Current C", status="open",
                                 labels=["gmap:show", "project:a"]))
        self.save()
        os.write(fd, b"r")
        self.until(lambda: "work-c" in self.screen(), "refresh")
        self.assertIn("another start", self.cli("start", "work-c", "--harness", "claude", ok=False))
        rival, _, rival_output = self.frontend_pty()
        self.assertEqual(self.wait_exit(rival), 1)
        self.until(lambda: b"another gmap sidebar is open" in rival_output, "rejection")
        self.data["fail"] = True
        self.save()
        os.write(fd, b"r")
        # gmap-151 (Wanted 2): the failure text is no longer on screen; the
        # single error line ends with "see " + the log path.  The pane is
        # pinned to sidebar.WIDTH (58 cols, draw width 57) and the log path
        # resolves from the fixture's $TMPDIR, so "see " + the full path
        # (<= 54 cells) fits with the head truncated; the pointer is the
        # guaranteed visible slice.
        self.until(lambda: "see " + str(errlog.log_path()) in self.screen(), "refresh error")
        os.write(fd, b"jc")  # work-c is listed below both Alive rows; its start must stay disabled.
        self.until(lambda: "Start disabled" in self.screen(), "start disabled")
        self.assertIsNone(sessions.inspect(self.root, "work-c"))
        self.assertEqual(sessions.inspect(self.root, "work-a"), first)
        self.assertEqual(sessions.inspect(self.root, "work-b"), second)

        self.data["fail"] = False
        self.save()
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)
        # The client exits first; tmux removes the frontend session a moment later.
        self.until(lambda: self.frontend not in
                   sessions.tmux("list-sessions", "-F", "#{session_name}").split(), "frontend removed")
        self.assertIn("unrelated", sessions.tmux("list-sessions", "-F", "#{session_name}").split())
        self.assertEqual(self.displayed(), [])
        with sessions.controller(self.root):
            pass  # Quit released the root controller.
        self.assertEqual(sessions.inspect(self.root, "work-a"), first)
        self.assertEqual(sessions.inspect(self.root, "work-b"), second)

        pid, fd, _ = self.frontend_pty()
        self.until(lambda: "▶" in self.screen().splitlines()[self.row("work-a")], "reopen state")
        self.until(lambda: self.displayed() == [first["name"]], "association restored")
        os.write(fd, b"jc")  # Re-selecting work-b and Start reuse its native process.
        self.until(lambda: self.displayed() == [second["name"]], "work-b restored")
        back_to_sidebar(self.root)
        self.assertEqual(sessions.inspect(self.root, "work-a"), first)
        self.assertEqual(sessions.inspect(self.root, "work-b"), second)
        self.assertEqual(len(sessions.tmux("list-sessions").splitlines()), 4)
        os.write(fd, b"\x02d")  # Native detach leaves the sidebar; gmap reattaches it.
        self.assertEqual(self.wait_exit(pid), 0)
        pid, fd, _ = self.frontend_pty()
        self.until(lambda: len(self.panes()) == 2 and "▶" in self.screen(), "reattach")
        self.assertEqual(len(sessions.tmux("list-sessions").splitlines()), 4)
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)

    def clients(self):
        rows = sessions.tmux("list-clients", "-F", "#{session_name}").splitlines()
        return rows.count(self.frontend)

    def test_racing_reattach_attaches_at_most_one_client(self):
        self.cli("start", "work-a", "--harness", "claude")
        work = self.until(lambda: self.alive("work-a"), "work-a start")
        pid, fd, _ = self.frontend_pty()
        self.until(lambda: len(self.panes()) == 2 and "Galaxy Map" in self.screen(), "sidebar")
        layout = [pane[0] for pane in self.panes()]
        os.write(fd, b"\x02d")  # Native detach leaves a detached sidebar.
        self.assertEqual(self.wait_exit(pid), 0)
        self.assertEqual(self.clients(), 0)
        real = subprocess.run

        def kept():
            self.assertEqual([pane[0] for pane in self.panes()], layout)
            self.assertEqual(self.alive("work-a"), work)
            self.assertIn("unrelated", sessions.tmux("list-sessions", "-F", "#{session_name}"))

        # Both observe detached: the rival runs entirely inside this invocation's window.
        def observe_then_rival(args, **kwargs):
            result = real(args, **kwargs)
            if "list-sessions" in args:
                self.assertIn(self.frontend + "\t0", result.stdout)
                rival, _, output = self.frontend_pty()
                self.assertEqual(self.wait_exit(rival), 1)
                self.until(lambda: b"gmap: controller:" in output, "rival rejection")
            return result
        with patch("gmap.sidebar.subprocess.run", observe_then_rival), \
                patch("gmap.sessions.attach") as attach:
            sidebar.open_frontend(self.root)
        attach.assert_called_once_with("=" + self.frontend)
        self.assertEqual(self.clients(), 0)
        kept()

        # A real client attached; a stale detached observation must still be rejected.
        pid, _, _ = self.frontend_pty()
        self.until(lambda: self.clients() == 1, "first client attached")

        def stale(args, **kwargs):
            result = real(args, **kwargs)
            if "list-sessions" in args:
                result.stdout = result.stdout.replace(self.frontend + "\t1", self.frontend + "\t0")
            return result
        with patch("gmap.sidebar.subprocess.run", stale), \
                patch("gmap.sessions.attach") as attach:
            with self.assertRaisesRegex(ValueError, "^controller: "):
                sidebar.open_frontend(self.root)
        attach.assert_not_called()
        self.assertEqual(self.clients(), 1)
        kept()

    def test_reattach_selects_sidebar_window_over_extra_window(self):
        pid, fd, _ = self.frontend_pty()
        self.until(lambda: len(self.panes()) == 2 and "Galaxy Map" in self.screen(), "sidebar")
        os.write(fd, b"\x02d")  # Native detach leaves a detached sidebar.
        self.assertEqual(self.wait_exit(pid), 0)
        # An extra window (as from C-b c) becomes current while detached.
        extra = sessions.tmux("new-window", "-P", "-F", "#{window_id}", "-t",
                              "=" + self.frontend + ":", "sleep", "600")

        def windows(target):
            return sessions.tmux("list-windows", "-t", target, "-F",
                                 "#{window_id}").splitlines()
        before = windows("=" + self.frontend)
        bindings = sessions.tmux("list-keys")
        self.assertEqual(len(before), 2)
        self.assertEqual(len(self.panes()), 1)
        pid, fd, _ = self.frontend_pty()
        self.until(lambda: len(self.panes()) == 2 and "Galaxy Map" in self.screen(), "reattach")
        self.assertEqual(windows("=" + self.frontend), before)
        self.assertEqual(sessions.tmux("list-panes", "-t", extra, "-F",
                                       "#{pane_current_command}"), "sleep")
        self.assertEqual(sessions.tmux("list-keys"), bindings)
        os.write(fd, b"\x02d")  # q would leave the client on the extra window.
        self.assertEqual(self.wait_exit(pid), 0)

        # Without a gmap.sidebar pane the session is left as it was.
        sessions.tmux("new-session", "-d", "-s", "plain", "sleep", "60")
        before = windows("=plain")
        sidebar.select_sidebar("plain")
        self.assertEqual(windows("=plain"), before)

    def test_busy_rejection_names_client_and_detach_command(self):
        pid, fd, _ = self.frontend_pty()
        self.until(lambda: len(self.panes()) == 2 and "Galaxy Map" in self.screen(), "sidebar")
        layout = [pane[0] for pane in self.panes()]
        tty = self.until(lambda: sessions.tmux("list-clients", "-t", "=" + self.frontend,
                                               "-F", "#{client_tty}"), "client attached")
        detach = shlex.join(sessions.command("detach-client", "-t", tty))
        rival, _, output = self.frontend_pty()
        self.assertEqual(self.wait_exit(rival), 1)
        expected = ("controller: another gmap sidebar is open for this root (client " + tty
                    + "); to take over run: " + detach + ", then rerun gmap")
        self.until(lambda: expected.encode() in output.replace(b"\r\n", b""), "rejection")
        subprocess.run(shlex.split(detach), check=True, timeout=10)
        self.assertEqual(self.wait_exit(pid), 0)
        self.assertEqual(self.clients(), 0)
        pid, fd, _ = self.frontend_pty()
        self.until(lambda: len(self.panes()) == 2 and "Galaxy Map" in self.screen(), "reattach")
        self.assertEqual([pane[0] for pane in self.panes()], layout)
        self.assertIn("unrelated", sessions.tmux("list-sessions", "-F", "#{session_name}"))
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)

    def test_busy_message_without_client_is_unchanged(self):
        self.assertEqual(sidebar.busy_message(self.frontend),
                         "controller: another gmap sidebar is open for this root")
