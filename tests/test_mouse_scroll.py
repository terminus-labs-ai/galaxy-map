"""M5: real tmux mouse wheel on a private socket through the actual frontend."""
import fcntl
import os
import struct
import subprocess
import termios
import threading
import time
import warnings
from fixtures import Fixture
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

    def send_wheel(self, pane_id, button, x=10, y=10):
        """Send an SGR mouse wheel event to a pane via tmux send-keys -l."""
        data = f"\x1b[<{button};{x};{y}M\x1b[<{button};{x};{y}m"
        subprocess.run(sessions.command("send-keys", "-t", pane_id, "-l", data),
                       capture_output=True, timeout=5)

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

        # M5.2: an SGR wheel-up over the viewer pane puts the agent pane in copy mode.
        agent_pane = first["pane"]
        self.send_wheel(viewer, 64)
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
        clients = sessions.tmux("list-clients", "-F", "#{session_name}\t#{session_id}")
        displayed = [row.split("\t")[1] for row in clients.splitlines()
                     if row.split("\t")[0] != self.frontend]
        self.assertEqual(displayed, [first["name"]])

        # Quit.
        os.write(fd, b"q")
        self.assertEqual(self.wait_exit(pid), 0)
