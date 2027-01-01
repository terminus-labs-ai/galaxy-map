"""gmap-32 journey J1: the installed gmap frontend, real curses, PTY and
private tmux (only the tracker and the native harness are substituted, as
tests/test_mouse_scroll.py drives them).  A wheel event over the sidebar's
selected session-less row cycles that bead's card in the right pane: the
fallback details give way to the card (`less`) and the wheel puts them back;
q closes a wheel-opened card exactly like a v-opened one.

Wheel events reach the sidebar through the outer tmux server, which parses
the SGR sequence written to the attached PTY and re-dispatches it to the
pane under the reported cell — the same path as the frozen M5 test.  While
the card shows, its `less` owns the mouse of its cells (tmux hands events
under a mouse-reporting pane's border to that pane), so the wheel gates the
sidebar sees are the ones with the fallback under the cell; the test brings
that state about the way a user does, by re-selecting the row.

Pane states are identified only by lines the respective state paints: the
card by its band line, no-session line and less prompt; the fallback by the
details body with none of the card's lines.  The bare id alone marks
neither (both states print it), and a present/absent marker pair that
collides on a shared substring is unsatisfiable in every state.
"""
import fcntl
import os
import re
import struct
import subprocess
import termios
import threading
import time
import warnings
from pathlib import Path

from tests.fixtures import Fixture
from gmap import sessions

CARD_TOP = "○ No agent session"  # The card's own no-session line (its band line is styled).
FALLBACK = ["Spare D", "Status: blocked", "Assignee: tali", "No managed terminal here."]
# work-d's fallback-details body spelled out here, never read from gmap.sidebar.


class WheelCardJourney(Fixture):
    ID_LINE = re.compile(r"work-[a-z]+ ▏")  # The card's band line.
    PROMPT = "wheel scrolls"  # The card's less prompt, on the pane's last row.

    def setUp(self):
        super().setUp()
        source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = str(source)
        os.environ["PYTHONPATH"] = str(source)
        self.records.append(dict(id="work-d", title="Spare D", status="blocked",
                                 labels=["gmap:show", "project:a"], assignee="tali"))
        self.save()
        subprocess.run(["tmux", "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
                        "new-session", "-d", "-s", "unrelated", "sleep", "600"],
                       check=True, timeout=10)
        sessions.tmux("set-option", "-g", "assume-paste-time", "0")
        self.frontend = sessions.identity(self.root, "\0sidebar")
        self.output = bytearray()

    def until(self, check, description, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
            except (ValueError, FileNotFoundError):
                result = None
            if result:
                return result
            time.sleep(.04)
        self.fail(f"timed out: {description}; PTY tail={bytes(self.output[-800:])!r}")

    def open(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
            os.chdir(self.root)
            os.execve(self.gmap, [self.gmap], self.env)
        self.child, self.fd = pid, fd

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

        def stop():
            try:
                os.kill(pid, 15)
                os.waitpid(pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            os.close(fd)
        self.addCleanup(stop)

        def ready():
            rows = sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend, "-F",
                                 "#{pane_id}\t#{pane_start_command}").splitlines()
            sidebars = [r.split("\t")[0] for r in rows if "gmap.sidebar" in r]
            viewers = [r.split("\t")[0] for r in rows if "gmap.sidebar" not in r]
            if len(sidebars) == 1 and len(viewers) == 1:
                self.pane, self.viewer = sidebars[0], viewers[0]
                return self.capture(self.pane).startswith("Galaxy Map")
        self.until(ready, "sidebar and viewer panes")
        os.write(self.fd, b"a")  # The complete work list: the session-less rows list too.
        self.until(lambda: "Spare D" in self.capture(self.pane), "all work list")

    def capture(self, pane):
        return sessions.tmux("capture-pane", "-p", "-J", "-t", pane)

    def card_of(self, work_id):
        """The viewer shows WORK_ID's card: its band line, its no-session
        line and its less prompt together."""
        text = self.capture(self.viewer)
        return (bool(self.ID_LINE.search(text)) and f"{work_id} ▏" in text
                and CARD_TOP in text and self.PROMPT in text)

    def fallback_of(self, work_id):
        """The viewer shows WORK_ID's fallback details: the details body on
        screen with no card line anywhere (band, box rule, no-session line
        or prompt)."""
        text = self.capture(self.viewer)
        return (all(s in text for s in FALLBACK)
                and CARD_TOP not in text and self.PROMPT not in text
                and "╭" not in text and not self.ID_LINE.search(text))

    def wait_for_state(self, check, timeout=12):
        """A pane state held for a beat: every sidebar refresh respawns the
        viewer (its pane is briefly blank mid-respawn), so a single capture
        proves little; a state that survives a beat of captures is settled."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                held = time.monotonic() + .5
                while time.monotonic() < held:
                    if not check():
                        break
                    time.sleep(.12)
                else:
                    return True
            time.sleep(.15)
        return False

    def ensure_viewer_wheel_bound(self):
        """The frontend turns the viewer pane's tmux mouse option on only
        for a session row (sidebar.show); wheel events over the
        fallback-details pane must still reach tmux and be re-dispatched,
        exactly as over the sidebar.  A session-scoped option, so the
        window's panes inherit it."""
        target = self.frontend + ":"  # The window target, as sidebar.show uses.
        if sessions.tmux("show-options", "-t", target, "-v", "mouse").strip() != "on":
            sessions.tmux("set-option", "-t", target, "mouse", "on")
            self.assertEqual(
                sessions.tmux("show-options", "-t", target, "-v", "mouse").strip(),
                "on", "the wheel cannot reach the panes in this tmux")

    def keys(self, *keys):
        sessions.tmux("send-keys", "-t", self.pane, *keys)

    def focus_sidebar(self):
        """Keys written to the PTY must reach the sidebar: focus its pane —
        as a user does with the native prefix (the read focuses the viewer;
        after q its exec's select-pane returns there on its own)."""
        sessions.tmux("select-pane", "-t", self.pane)

    def geometry(self, pane_id):
        return tuple(int(v) for v in sessions.tmux(
            "display-message", "-p", "-t", pane_id,
            "#{pane_left} #{pane_top} #{pane_width} #{pane_height}").split())

    def row_cells(self, title):
        """(x, y) client cells of the sidebar row naming title (row 0 = title)."""
        left, top, width, height = self.geometry(self.pane)
        lines = self.capture(self.pane).splitlines()
        index = next(n for n, line in enumerate(lines) if title in line)
        return left + width // 2 + 1, top + index + 1

    def wheel_row(self, button):
        """One SGR wheel event over the sidebar's work-d row (SGR cells are
        1-based; the outer tmux parses the sequence written to the attached
        client and dispatches it to the pane under the reported cell)."""
        x, y = self.row_cells("work-d")
        os.write(self.fd, b"\x1b[<%d;%d;%dM" % (button, x, y))

    def wait_exit(self, pid):
        def reaped():
            child, status = os.waitpid(pid, os.WNOHANG)
            return child and [os.waitstatus_to_exitcode(status)]
        return self.until(reaped, "frontend exit")[0]

    def test_wheel_over_the_selected_session_less_row_cycles_its_card(self):
        self.open()
        self.ensure_viewer_wheel_bound()
        # Walk the selection to work-d and land on its FALLBACK details
        # with the sidebar focused: in show mode the initial selection's
        # card can paint first, so clear any card state (q's exec puts the
        # fallback back), then select away and back, whose repaint always
        # leaves the fallback.  This is the closed state the wheel opens
        # from.
        settled = False
        for _ in range(12):
            self.focus_sidebar()
            if self.fallback_of("work-d"):
                settled = True
                break
            if self.card_of("work-d"):
                sessions.tmux("send-keys", "-t", self.viewer, "q")
                time.sleep(.5)
            else:
                self.keys("j")
                time.sleep(.5)
        self.assertTrue(settled and self.wait_for_state(lambda: self.fallback_of("work-d")),
                        f"work-d fallback showing; viewer={self.capture(self.viewer)!r} "
                        f"sidebar={self.capture(self.pane)!r}")

        # Wheel-up over the sidebar's work-d row — the selected,
        # session-less row: the outer tmux re-dispatches the SGR event to
        # the sidebar process, and the wheel on that row opens the bead's
        # card in the right pane through the existing read path (AC1-r1:
        # fallback -> card; no new tracker or tmux read: AC4).
        self.wheel_row(64)
        self.assertTrue(self.wait_for_state(lambda: self.card_of("work-d")),
                        f"wheel opened the card; viewer={self.capture(self.viewer)!r}")

        # q closes a wheel-opened card exactly like a v-opened one (AC2):
        # the card script runs select-pane back to the sidebar and execs the
        # fallback command — the plain details come back on screen, and the
        # sidebar is focused again for the next gesture.
        sessions.tmux("send-keys", "-t", self.viewer, "q")
        self.assertTrue(self.wait_for_state(lambda: self.fallback_of("work-d")),
                        f"q closed the wheel-opened card; viewer={self.capture(self.viewer)!r}")

        # Open once more and leave it open: q again answers with the
        # fallback (the cycle is repeatable, and the pager never crashed or
        # hung across it — AC2).
        self.wheel_row(64)
        self.assertTrue(self.wait_for_state(lambda: self.card_of("work-d")),
                        f"wheel reopened the card; viewer={self.capture(self.viewer)!r}")
        sessions.tmux("send-keys", "-t", self.viewer, "q")
        self.assertTrue(self.wait_for_state(lambda: self.fallback_of("work-d")),
                        f"final q returned the fallback; viewer={self.capture(self.viewer)!r}")

        # Quit.
        os.write(self.fd, b"q")
        self.wait_exit(self.child)

if __name__ == "__main__":
    unittest.main()
