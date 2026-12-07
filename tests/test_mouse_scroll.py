"""M5: real tmux mouse wheel on a private socket through the actual frontend."""
import fcntl
import os
import struct
import subprocess
import termios
import threading
import time
import warnings
from fixtures import Fixture, back_to_sidebar
from gmap import sessions, sidebar


class MouseScroll(Fixture):
    def setUp(self):
        super().setUp()
        subprocess.run(["tmux", "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
                        "new-session", "-d", "-s", "unrelated", "sleep", "600"],
                       check=True, timeout=10)
        subprocess.run(["tmux", "-S", self.env["GMAP_TMUX_SOCKET"], "set-option", "-g",
                        "assume-paste-time", "0"], check=True, timeout=10)
        self.frontend = sidebar.frontend_name(self.root)

    def frontend_pty(self, columns=120, lines=30):
        with warnings.catch_warnings():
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
            except ValueError:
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
        session = sessions.inspect(self.root, work_id)
        return session if session and session["state"] == "Alive" else None

    def screen(self):
        return sessions.tmux("capture-pane", "-p", "-t", self.panes()[0][0])

    def wait_exit(self, pid):
        def reaped():
            child, status = os.waitpid(pid, os.WNOHANG)
            return child and [os.waitstatus_to_exitcode(status)]
        return self.until(reaped, "frontend exit")[0]

    def geometry(self, pane_id):
        """(left, top, width, height) of a frontend pane in client cells."""
        return tuple(int(v) for v in sessions.tmux(
            "display-message", "-p", "-t", pane_id,
            "#{pane_left} #{pane_top} #{pane_width} #{pane_height}").split())

    def client_wheel(self, fd, pane_id, button):
        """Write an SGR wheel event to the attached client terminal (the PTY
        master) at cells inside pane_id, so the outer tmux server parses it as
        a mouse event and applies its own root wheel binding."""
        left, top, width, height = self.geometry(pane_id)
        x, y = left + width // 2 + 1, top + height // 2 + 1  # SGR cells are 1-based.
        os.write(fd, b"\x1b[<%d;%d;%dM" % (button, x, y))

    def displayed(self):
        clients = sessions.tmux("list-clients", "-F", "#{session_name}\t#{session_id}")
        return [row.split("\t")[1] for row in clients.splitlines()
                if row.split("\t")[0] != self.frontend]

    def test_viewer_mouse_option_and_wheel_scroll(self):
        pid, fd, _ = self.frontend_pty()
        self.until(lambda: "Galaxy Map" in self.screen(), "sidebar ready")
        os.write(fd, b"a")  # Enter all mode for the legacy inactive-row launch.
        self.until(lambda: "work-b" in self.screen(), "sidebar rows")

        # Launch Claude for the first record (work-b: in_progress sorts first).
        os.write(fd, b"c")
        first = self.until(lambda: self.alive("work-b"), "work-b start")
        # Focus the viewer (Enter selects the owned terminal).
        os.write(fd, b"\r")
        self.until(lambda: self.panes()[1][1] == "1", "native terminal focus")
        time.sleep(1)

        # M5.1: the viewer pane reports mouse_any_flag=1.
        viewer = self.panes()[1][0]
        self.assertEqual(sessions.tmux("display-message", "-p", "-t", viewer,
                                       "#{mouse_any_flag}").strip(), "1")

        # M5.2: an SGR wheel-up written to the client terminal over the viewer
        # pane puts the agent pane in copy mode.
        agent_pane = first["pane"]
        self.assertEqual(sessions.tmux("display-message", "-p", "-t", agent_pane,
                                       "#{pane_in_mode}").strip(), "0")
        self.client_wheel(fd, viewer, 64)
        self.until(lambda: sessions.tmux("display-message", "-p", "-t", agent_pane,
                                         "#{pane_in_mode}").strip() == "1",
                   "agent pane in copy mode")
        # Leave copy mode and return to the sidebar.
        os.write(fd, b"q")
        self.until(lambda: sessions.tmux("display-message", "-p", "-t", agent_pane,
                                         "#{pane_in_mode}").strip() == "0",
                   "agent pane out of copy mode")
        os.write(fd, b"\x02;")
        self.until(lambda: self.panes()[0][1] == "1", "sidebar focus")

        # M5.3: the displayed session is still work-b (unchanged by wheel).
        self.assertEqual(self.displayed(), [first["name"]])

        # Quit.
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)

    def test_sidebar_wheel_scrolls_rows_without_changing_session(self):
        # More rows than the sidebar body of a 14-line client can hold.
        for n in range(1, 21):
            self.records.append(dict(id=f"work-x{n:02}", title=f"Extra {n:02}",
                                     status="open", labels=["gmap:show", "project:a"]))
        self.save()
        pid, fd, _ = self.frontend_pty(lines=14)
        self.until(lambda: "Galaxy Map" in self.screen(), "sidebar ready")
        os.write(fd, b"a")
        self.until(lambda: "work-b" in self.screen(), "sidebar rows")
        os.write(fd, b"c")
        first = self.until(lambda: self.alive("work-b"), "work-b start")
        self.until(lambda: self.displayed() == [first["name"]], "work-b displayed")
        back_to_sidebar(self.root)
        self.until(lambda: self.panes()[0][1] == "1", "sidebar focus")
        time.sleep(1)

        lines = self.screen().splitlines()
        self.assertIn("work-b", lines[1])  # Row 0 is the title; work-b sorts first.
        self.assertNotIn("work-x20", self.screen())  # The rows overflow the body.
        before = lines[1]

        # M5.4: an SGR wheel-down over the sidebar pane moves the first visible row.
        sidebar_pane = self.panes()[0][0]
        self.client_wheel(fd, sidebar_pane, 65)
        after = self.until(lambda: (lambda row: row != before and row.strip() and row)(
            self.screen().splitlines()[1]), "first visible row changed")
        self.assertNotIn("work-b", after)
        self.assertEqual(self.displayed(), [first["name"]])

        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)
