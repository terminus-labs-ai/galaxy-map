"""J1-J5 close-session journeys: installed gmap, real curses/PTY/private tmux.

Only the tracker (fixture bd) and native harness (fixture claude) are substituted.
A pass-through tmux wrapper records every kill-session request so "no kill was
invoked" is observed at the process boundary, not inferred from code.
"""
import fcntl
import json
import os
import re
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import termios
import threading
import time
import warnings

from tests.fixtures import Fixture
from gmap import sessions


class CloseSessionJourneys(Fixture):
    def setUp(self):
        super().setUp()
        source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = str(source)
        os.environ["PYTHONPATH"] = str(source)
        imported = subprocess.run([sys.executable, "-c", "import gmap.cli; print(gmap.cli.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), source / "gmap/cli.py")
        # Real tmux behind a logging pass-through; test-side kills bypass it.
        self.real_tmux = shutil.which("tmux", path=os.environ["PATH"].split(":", 1)[1])
        self.assertTrue(self.real_tmux)
        self.kill_log = Path(self.temp.name) / "kill-session.log"
        wrapper = self.bin / "tmux"
        wrapper.write_text("#!/bin/sh\ncase \" $* \" in *\" kill-session \"*) "
                           f"printf '%s\\n' \"$*\" >> '{self.kill_log}';; esac\n"
                           f"exec '{self.real_tmux}' \"$@\"\n")
        wrapper.chmod(0o700)
        self.records[1]["updated_at"] = "2026-10-08T12:00:00Z"  # work-b sorts above work-a.
        self.save()
        self.real("new-session", "-d", "-s", "unrelated", "sleep", "600")
        sessions.tmux("set-option", "-g", "assume-paste-time", "0")
        self.frontend = sessions.identity(self.root, "\0sidebar")
        self.target = sessions.identity(self.root, "work-a")
        self.before_data = (self.root / "data.json").read_bytes()
        self.output = bytearray()
        self.pane = None

    # --- boundaries -------------------------------------------------------
    def real(self, *args):
        return subprocess.run([self.real_tmux, "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
                               *args], check=True, timeout=10, capture_output=True,
                              text=True).stdout.strip()

    def kills(self):
        return self.kill_log.read_text().splitlines() if self.kill_log.exists() else []

    def assert_killed_only(self, work):
        """Exactly one kill-session, aimed at the verified session (id or exact name)."""
        self.assertEqual(len(self.kills()), 1, self.kills())
        argv = self.kills()[0].split()
        self.assertEqual(argv[argv.index("kill-session") + 1:-1], ["-t"])
        self.assertIn(argv[-1], (work["name"], self.target, "=" + self.target))

    def has_session(self, name):
        return subprocess.run([self.real_tmux, "-S", self.env["GMAP_TMUX_SOCKET"], "has-session",
                               "-t", "=" + name], capture_output=True, timeout=10).returncode == 0

    def panes(self, exclude=()):
        """Every non-frontend pane: session, pane, pid, dead flag (identity proof)."""
        rows = sessions.tmux("list-panes", "-a", "-F",
                             "#{session_name}\t#{pane_id}\t#{pane_pid}\t#{pane_dead}").splitlines()
        return sorted(row for row in rows
                      if row.split("\t")[0] not in (self.frontend, *exclude))

    def assert_tracker_untouched(self):
        self.assertEqual((self.root / "data.json").read_bytes(), self.before_data)
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        self.assertTrue(calls)
        self.assertEqual([c for c in calls if "--readonly" not in c], [])

    def start(self, work_id, exited=False):
        self.cli("start", work_id, "--harness", "claude")
        work = sessions.inspect(self.root, work_id)
        self.wait_output(work, "NATIVE")
        if exited:
            sessions.tmux("send-keys", "-t", work["pane"], "quit", "Enter")
            self.until(lambda: sessions.inspect(self.root, work_id)["state"] == "Exited",
                       "native exits with pane retained")
            work = sessions.inspect(self.root, work_id)
        return work

    # --- real user entry point -------------------------------------------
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
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                self.output.extend(chunk)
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
            rows = sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend,
                                 "-F", "#{pane_id}\t#{pane_start_command}").splitlines()
            found = [r.split("\t")[0] for r in rows if "gmap.sidebar" in r]
            if len(found) != 1:
                return None
            self.pane = found[0]
            return self.screen().startswith("Galaxy Map")
        self.until(ready, "sidebar running in tmux")

    def until(self, check, description, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
            except (ValueError, FileNotFoundError, TypeError):
                result = None
            if result:
                return result
            time.sleep(.04)
        screen = None
        try:
            screen = self.screen() if self.pane else None
        except ValueError:
            pass
        crash = bytes(self.output).rsplit(b"gmap: ", 1)[-1][:300] if b"gmap: " in self.output else b""
        self.fail(f"timed out: {description}; sidebar alive={self.has_session(self.frontend)}; "
                  f"sidebar error={crash!r}; screen={screen!r}; PTY tail={bytes(self.output[-1500:])!r}")

    def keys(self, *keys):
        sessions.tmux("send-keys", "-t", self.pane, *keys)

    def screen(self, styled=False):
        return sessions.tmux("capture-pane", "-p", "-t", self.pane, *(["-e"] if styled else []))

    def footer(self):
        return "\n".join(self.screen().splitlines()[-3:])

    def view(self, present=(), absent=()):
        def ready():
            text = self.screen()
            return text if (text.startswith("Galaxy Map") and all(s in text for s in present)
                            and all(s not in text for s in absent)) else None
        return self.until(ready, f"present={present}, absent={absent}")

    def selected(self):
        """Plain text of the reverse-video (selected) work row, if any."""
        for line in self.screen(True).splitlines()[1:]:
            if any("7" in codes.split(";") for codes in re.findall(r"\x1b\[([0-9;]*)m", line)):
                return re.sub(r"\x1b\[[0-9;]*m", "", line)
        return None

    def select(self, title):
        for _ in range(6):
            if title in (self.selected() or ""):
                return
            self.keys("j")
            time.sleep(.15)
        self.until(lambda: title in (self.selected() or ""), f"{title} selected")

    def row_line(self, title):
        return next((line for line in self.screen().splitlines()[1:] if title in line), None)

    def prompt(self, work_id, title):
        def shown():
            footer = self.footer()
            return footer if (f"Close session for {work_id}" in footer
                              and f'"{title}"' in footer and "[y]" in footer) else None
        return self.until(shown, f"confirmation naming {work_id} and {title}")

    def normal_footer(self):
        return self.until(lambda: "Close session" not in self.footer() and "? Keys" in self.footer(),
                          "normal browsing footer")

    def status_line(self, *needles):
        def found():
            return next((line for line in self.screen().splitlines()
                         if all(n.lower() in line.lower() for n in needles)), None)
        return self.until(found, f"status line with {needles}")

    def keys_panel_barrier(self):
        """'?' opens the keys panel only in normal browsing; a pending confirmation
        would consume it as a cancel. Proves the prior key changed no mode."""
        self.keys("?")
        self.until(lambda: "Keys (? or Esc closes)" in self.screen(), "keys panel opened by ?")
        self.assertNotIn("Close session", self.screen())
        self.keys("?")
        self.until(lambda: self.screen().startswith("Galaxy Map")
                   and "Keys (? or Esc closes)" not in self.screen(), "keys panel closed")

    # --- journeys ---------------------------------------------------------
    def test_j1_confirmed_close_kills_only_selected_session_and_refreshes(self):
        target = self.start("work-a")
        other = self.start("work-b")
        self.open()
        self.view(("Current A", "Current B"))
        self.select("Current A")
        self.assertIn("▶", self.row_line("Current A"))
        survivors = self.panes(exclude=(self.target,))
        self.assertEqual(len(survivors), 2)  # work-b native + unrelated
        self.keys("C-d")
        self.prompt("work-a", "Current A")
        # The confirmation alone kills nothing.
        self.assertTrue(self.has_session(self.target))
        self.assertEqual(self.kills(), [])
        self.keys("y")
        self.until(lambda: not self.has_session(self.target), "selected session killed")
        self.until(lambda: self.has_session(self.frontend) and self.screen().startswith("Galaxy Map"),
                   "sidebar survives the close and keeps browsing")
        # Refreshed without r: the row is gone from active work or no longer live/exited.
        self.until(lambda: self.row_line("Current A") is None
                   or not any(g in self.row_line("Current A") for g in "▶■?"),
                   "row refreshed without pressing r")
        status = self.status_line("work-a", "closed")
        self.assertNotIn("not closed", status.lower())
        self.assertNotIn("fail", status.lower())
        self.assertNotIn("Refresh failed", self.screen())
        self.normal_footer()
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assert_killed_only(target)
        # Unrelated tmux and the other owned session are untouched (same panes/pids).
        self.assertEqual(self.panes(exclude=(self.target,)), survivors)
        os.kill(int(other["pid"]), 0)
        self.assertIn("▶", self.row_line("Current B"))
        self.assertTrue(self.has_session("unrelated"))
        self.assert_tracker_untouched()

    def test_j2_any_non_y_key_cancels_without_kill_and_browsing_resumes(self):
        target = self.start("work-a")
        self.open()
        self.view(("Current A",))
        self.select("Current A")
        before = self.panes()
        for cancel in ("Escape", "q", "n", "h", "Down", "Enter"):
            with self.subTest(cancel=cancel):
                self.keys("C-d")
                self.prompt("work-a", "Current A")
                self.keys(cancel)
                self.normal_footer()
                # q did not quit, n opened no picker, h hid nothing, Enter opened nothing.
                text = self.view(("Current A",))
                self.assertTrue(text.startswith("Galaxy Map: active"))
                self.assertEqual(self.kills(), [])
                self.assertEqual(self.panes(), before)
                os.kill(int(target["pid"]), 0)
        # Normal browsing: ? opens the keys panel, and Ctrl-d is offered again.
        self.keys_panel_barrier()
        self.keys("C-d")
        self.prompt("work-a", "Current A")
        self.keys("Escape")
        self.normal_footer()
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.panes(), before)
        self.assertEqual(sessions.inspect(self.root, "work-a")["state"], "Alive")
        self.assert_tracker_untouched()

    def assert_refused(self, mutate, reasons):
        target = self.start("work-a")
        self.open()
        self.view(("Current A",))
        self.select("Current A")
        self.keys("C-d")
        self.prompt("work-a", "Current A")
        mutate(target)  # Ownership stops verifying between confirmation and y.
        before = self.panes()
        self.keys("y")
        status = self.until(lambda: next((line for line in self.screen().splitlines()
                                          if "work-a" in line and "Close session" not in line
                                          and any(r in line.lower() for r in reasons)), None),
                            f"error status naming work-a with one of {reasons}")
        self.assertNotRegex(status.lower(), r"^closed")
        self.normal_footer()
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.panes(), before)
        self.assertTrue(self.has_session("unrelated"))
        self.assert_tracker_untouched()
        return before

    def test_j3_foreign_pane_in_owned_session_blocks_close(self):
        def foreign(target):
            self.real("split-window", "-d", "-t", target["pane"], "sleep", "600")
        before = self.assert_refused(foreign, ("not owned", "foreign"))
        self.assertTrue(self.has_session(self.target))
        self.assertEqual(len([r for r in before if r.startswith(self.target + "\t")]), 2)

    def test_j3_ambiguous_ownership_blocks_close(self):
        def imposter(target):
            pane = self.real("new-session", "-d", "-s", "imposter", "-P", "-F", "#{pane_id}",
                             "sleep", "600")
            for key in ("root", "work"):
                value = self.real("show-options", "-p", "-v", "-t", target["pane"], "@gmap-" + key)
                self.real("set-option", "-p", "-t", pane, "@gmap-" + key, value)
        self.assert_refused(imposter, ("not owned", "foreign", "ambiguous", "uncertain"))
        self.assertTrue(self.has_session(self.target))
        self.assertTrue(self.has_session("imposter"))

    def test_j3_session_vanished_before_y_reports_not_found(self):
        def vanish(target):
            self.real("kill-session", "-t", "=" + self.target)  # Outside the logged wrapper.
        self.assert_refused(vanish, ("not found",))
        self.assertFalse(self.has_session(self.target))

    def test_j3_unverifiable_row_is_never_killed(self):
        # A foreign session already occupying the work identity renders Unknown.
        self.real("new-session", "-d", "-s", self.target, "sleep", "600")
        self.open()
        self.view(("Current A",))
        self.select("Current A")
        self.assertIn("?", self.row_line("Current A"))
        before = self.panes()
        self.keys("C-d")
        self.keys("y")
        self.keys_panel_barrier()
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.panes(), before)
        self.assertTrue(self.has_session(self.target))
        self.assert_tracker_untouched()

    def test_j4_exited_row_with_retained_session_closes_without_error(self):
        target = self.start("work-a", exited=True)
        self.assertEqual(self.real("display-message", "-p", "-t", target["pane"], "#{pane_dead}"), "1")
        self.open()
        self.view(("Current A",))
        self.select("Current A")
        self.assertIn("■", self.row_line("Current A"))
        survivors = self.panes(exclude=(self.target,))
        self.keys("C-d")
        self.prompt("work-a", "Current A")
        self.keys("y")
        self.until(lambda: not self.has_session(self.target), "retained session killed")
        self.until(lambda: self.row_line("Current A") is None
                   or not any(g in self.row_line("Current A") for g in "▶■?"),
                   "Exited row refreshed away without pressing r")
        status = self.status_line("work-a", "closed")
        self.assertNotIn("not closed", status.lower())
        self.assertNotIn("fail", status.lower())
        self.assertNotIn("Refresh failed", self.screen())
        self.assert_killed_only(target)
        self.assertEqual(self.panes(exclude=(self.target,)), survivors)
        self.assert_tracker_untouched()

    def test_j5_ctrl_d_without_session_backed_selection_is_noop(self):
        before = self.panes()
        self.open()
        # No selection at all: active view is empty.
        self.view(("No active work. a: show / open",))
        self.keys("C-d")
        self.keys_panel_barrier()
        self.keys("y")
        self.keys_panel_barrier()
        # Selected row without a tmux session (Not started).
        self.keys("a")
        self.until(lambda: self.screen().startswith("Galaxy Map: show"), "show view")
        self.select("Current A")
        self.assertIn("·", self.row_line("Current A"))
        self.keys("C-d")
        self.keys_panel_barrier()
        self.keys("y")
        self.keys_panel_barrier()
        self.assertNotIn("Close session", self.screen())
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.panes(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assert_tracker_untouched()

    def test_j6_closed_record_close_with_viewer_gone_keeps_sidebar(self):
        # The closed record's row leaves the view after the close, so the
        # selection moves to work-b and the viewer is redrawn; a missing
        # viewer pane is recreated instead of ending the sidebar.
        target = self.start("work-a")
        other = self.start("work-b")
        self.records[0]["status"] = "closed"
        self.save()
        self.before_data = (self.root / "data.json").read_bytes()
        self.open()
        self.view(("Current A", "Current B"))
        self.select("Current A")
        viewers = [p for p in sessions.tmux("list-panes", "-t", "=" + self.frontend,
                                            "-F", "#{pane_id}").split() if p != self.pane]
        self.assertEqual(len(viewers), 1)
        self.real("kill-pane", "-t", viewers[0])
        self.keys("C-d")
        self.prompt("work-a", "Current A")
        self.keys("y")
        self.until(lambda: not self.has_session(self.target), "selected session killed")
        self.until(lambda: "Current B" in (self.selected() or ""), "selection moves to work-b")

        def viewer_attached():
            rows = sessions.tmux("list-panes", "-t", "=" + self.frontend, "-F",
                                 "#{pane_id}\t#{pane_start_command}").splitlines()
            return [r for r in rows if not r.startswith(self.pane + "\t")
                    and r.endswith(f'attach-session -t "{other["name"]}"')]
        self.until(viewer_attached, "a recreated viewer shows work-b")
        self.assertTrue(self.has_session(self.frontend))
        self.assert_killed_only(target)
        self.assert_tracker_untouched()

    def test_j7_card_view_q_then_close_keeps_viewer_pane_and_sidebar_width(self):
        # gmap-196: a bead card view (v) hands the pane back to the session's
        # own client on q without the sidebar noticing (shown stays None); the
        # close must still release the viewer first, or the killed session's
        # client destroys the pane, tmux re-flows the window and the sidebar
        # expands over nearly the whole screen.
        target = self.start("work-a")
        other = self.start("work-b")
        self.open()
        self.view(("Current A", "Current B"))
        self.select("Current A")
        viewers = [p for p in sessions.tmux("list-panes", "-t", "=" + self.frontend,
                                            "-F", "#{pane_id}").split() if p != self.pane]
        self.assertEqual(len(viewers), 1)

        def width(pane):
            return int(sessions.tmux("display-message", "-p", "-t", pane, "#{pane_width}"))
        before = (width(self.pane), width(viewers[0]))
        self.keys("v")

        def command(pane):
            rows = sessions.tmux("list-panes", "-t", "=" + self.frontend, "-F",
                                 "#{pane_id}\t#{pane_current_command}").splitlines()
            return next((r.split("\t")[1] for r in rows if r.startswith(pane + "\t")), None)
        self.until(lambda: command(viewers[0]) != "tmux",
                   "the bead card replaces the viewer's client")
        sessions.tmux("send-keys", "-t", viewers[0], "q")
        self.until(lambda: command(viewers[0]) == "tmux",
                   "q returned the session's client to the viewer pane")
        self.keys("C-d")
        self.prompt("work-a", "Current A")
        self.keys("y")
        self.until(lambda: not self.has_session(self.target), "selected session killed")
        self.until(lambda: self.has_session(self.frontend) and self.screen().startswith("Galaxy Map"),
                   "sidebar survives the close and keeps browsing")
        # The viewer pane survived the close: same pane, no re-flow, widths held.
        after = [p for p in sessions.tmux("list-panes", "-t", "=" + self.frontend,
                                          "-F", "#{pane_id}").split() if p != self.pane]
        self.assertEqual(after, viewers)
        self.assertEqual((width(self.pane), width(after[0])), before)
        self.assert_killed_only(target)
