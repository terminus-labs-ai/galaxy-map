"""gmap-41: real installed CLI, curses, PTY and private tmux; only bd and the
native harness are substituted.  Selecting a session-less row shows its bead
details in the sidebar's right pane; a row with a session shows the session;
moving the selection updates the pane, all without tracker reads."""
import fcntl
import os
import struct
import termios
import threading
import time
import warnings

from tests.fixtures import Fixture
from gmap import sessions

HINT = "No managed terminal here. Sidebar: c Claude, x Codex, s Spectre"
WORK_B = ["work-b", "Current B", "Status: in_progress", "Assignee: unassigned",
          "Notes: none", "", HINT]
WORK_D = ["work-d", "Spare D", "Status: blocked", "Assignee: tali",
          "Notes: Latest: waiting on review.", "", HINT]


class RightPaneJourney(Fixture):
    def setUp(self):
        super().setUp()
        self.records.append(dict(id="work-d", title="Spare D", status="blocked",
                                 labels=["gmap:show", "project:a"], assignee="tali",
                                 notes="Earlier: started.\n\nLatest: waiting on review."))
        self.save()
        self.cli("start", "work-a", "--harness", "claude")
        self.session = sessions.inspect(self.root, "work-a")
        self.frontend = sessions.identity(self.root, "\0sidebar")
        self.output = bytearray()

    def until(self, check, description, timeout=8):
        deadline = time.monotonic() + timeout
        result = None
        while time.monotonic() < deadline:
            try:
                result = check()
            except (ValueError, FileNotFoundError):
                result = None
            if result:
                return result
            time.sleep(.04)
        self.fail(f"timed out: {description}; last={result!r}")

    def open(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
            os.chdir(self.root)
            os.execvpe(self.gmap, [self.gmap], self.env)

        def drain():
            while True:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    return
                if not data:
                    return
                self.output.extend(data)
        threading.Thread(target=drain, daemon=True).start()

        def cleanup():
            try:
                os.kill(pid, 15)
                os.waitpid(pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            os.close(fd)
        self.addCleanup(cleanup)
        self.fd = fd

        def ready():
            rows = [row.split("\t") for row in sessions.tmux(
                "list-panes", "-s", "-t", "=" + self.frontend,
                "-F", "#{pane_id}\t#{pane_start_command}").splitlines()]
            sidebar = [pane for pane, command in rows if "gmap.sidebar" in command]
            viewer = [pane for pane, command in rows if "gmap.sidebar" not in command]
            if len(sidebar) == 1 and len(viewer) == 1:
                self.pane, self.viewer = sidebar[0], viewer[0]
                return "Current A" in self.capture(self.pane)
        self.until(ready, "sidebar and viewer panes")
        os.write(self.fd, b"a")  # The complete work list lists the session-less rows.
        self.until(lambda: "Spare D" in self.capture(self.pane), "all work list")

    def capture(self, pane):
        # -J joins lines the narrow viewer wrapped (the start hint is wider).
        return sessions.tmux("capture-pane", "-p", "-J", "-t", pane)

    def viewer_lines(self, expected):
        """The viewer showing expected's bead: its card (band, then the
        no-session line) for a row without a session."""
        def match():
            lines = self.capture(self.viewer).splitlines()
            return (bool(lines) and lines[0].lstrip().startswith(f"{expected[0]} ▏")
                    and any(line.strip().startswith("○ No agent session") for line in lines) and expected)
        return self.until(match, f"viewer shows {expected[0]}'s card")

    def viewer_attached(self):
        clients = sessions.tmux("list-clients", "-F", "#{session_id}").split()
        return self.session["name"] in clients

    def test_details_follow_selection_and_a_session_wins(self):
        self.open()
        self.until(self.viewer_attached, "work-a's session in the viewer")
        os.write(self.fd, b"j")  # work-b: in_progress, no session.
        self.assertEqual(self.viewer_lines(WORK_B), WORK_B)
        self.until(lambda: not self.viewer_attached(), "the session client left the viewer")
        os.write(self.fd, b"j")  # work-d: blocked, no session.
        self.assertEqual(self.viewer_lines(WORK_D), WORK_D)
        os.write(self.fd, b"kk")  # Back to work-a, whose session is Alive.
        self.until(self.viewer_attached, "work-a's session back in the viewer")
        self.assertNotIn("Status:", self.capture(self.viewer))
