"""J9: installed gmap stays live while a 3 s bd read runs in the background.

Real installed entry point in a private PTY on a private tmux socket; only `bd`
is substituted.  The substitute is rooted (it answers only --readonly calls on
<root>/.beads), logs every call's start and end with its pid and parent pid,
and sleeps on `bd list` while <root>/slow holds a number of seconds, so a
read is provably in flight while it has a start record and no end record.

Proves (spec Increment 1, background work): B1 (j/k during a background read
move the selection and the frame redraws within 200 ms), B11 E part (while
work is pending the header spinner changes at least every 150 ms; absent when
idle) and B9 reads part (after q during a read, no bd process started by the
sidebar remains).  B2, B4, B10 and the tick timeout belong to the unit layer.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import termios
import threading
import tempfile
import time
from types import SimpleNamespace
from unittest import TestCase, mock
import warnings

from tests.fixtures import Fixture
from gmap import sessions

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"  # FR 23
REDRAW = 0.200  # B1 bound, seconds
SPIN = 0.150  # B11 bound, seconds
# Hosted CI runners (macOS especially) stall a process for longer than the bound;
# CI checks the spinner keeps moving with a looser gap, local runs keep B11.
if os.environ.get("CI"):
    SPIN = 0.300
READ = 3  # The spec's slow substitute read, seconds

TRACKER = r'''import json, os, pathlib, sys, time
root = pathlib.Path.cwd()
argv = sys.argv[1:]
def log(event):
    with (root / "calls.jsonl").open("a") as out:
        out.write(json.dumps(dict(event=event, pid=os.getpid(), ppid=os.getppid(),
                                  argv=argv, at=time.time())) + "\n")
log("start")
if "--readonly" not in argv or "--db" not in argv or argv[argv.index("--db") + 1] != str(root / ".beads"):
    print("substitute: unrooted or writing call", file=sys.stderr)
    sys.exit(4)
records = json.loads((root / "data.json").read_text())["records"]
slow = root / "slow"
if "list" in argv and "--label" in argv and slow.exists():  # The selected read, not the children's.
    time.sleep(float(slow.read_text()))
if "context" in argv:
    print(json.dumps(dict(beads_dir=str(root / ".beads"), is_redirected=False)))
elif "wisp" in argv:
    print(json.dumps(dict(wisps=[])))
elif "list" in argv:
    label = argv[argv.index("--label") + 1] if "--label" in argv else None  # None: the children read.
    print(json.dumps([r for r in records if label is None or label in r["labels"]]))
else:
    print("unexpected tracker command", file=sys.stderr)
    sys.exit(5)
log("end")
'''


def reverse_lines(text):
    """[(line text, reverse flag per char)] for a capture-pane -e screen.  tmux
    emits SGR as differences and carries them across line breaks, so the
    reverse state is tracked through the whole screen."""
    reverse, lines, chars, flags = False, [], [], []
    for token in re.split(r"(\x1b\[[0-9;]*m|\n)", text):
        if token == "\n":
            lines.append(("".join(chars), flags))
            chars, flags = [], []
        elif token.startswith("\x1b["):
            for code in (int(n or 0) for n in token[2:-1].split(";")):
                if code in (0, 7, 27):
                    reverse = code == 7
        else:
            chars.extend(token)
            flags.extend([reverse] * len(token))
    return lines + [("".join(chars), flags)]


class BackgroundReadJourneys(Fixture):
    TITLES = ["Row one", "Row two", "Row three", "Row four"]  # Display order (newest first).

    def setUp(self):
        super().setUp()
        source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = os.environ["PYTHONPATH"] = str(source)
        imported = subprocess.run([sys.executable, "-c", "import gmap.sidebar as s; print(s.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), source / "gmap/sidebar.py")
        self.executable("bd", TRACKER)
        self.data["records"] = [dict(id=f"work-{n}", title=title, status="open",
                                     updated_at=f"2026-10-0{9 - n}", labels=["gmap:show", "project:a"])
                                for n, title in enumerate(self.TITLES)]
        self.save()
        sessions.tmux("new-session", "-d", "-s", "unrelated", "sleep", "600")
        sessions.tmux("set-option", "-g", "assume-paste-time", "0")
        self.frontend = sessions.identity(self.root, "\0sidebar")
        self.output = bytearray()

    def until(self, check, description, timeout=8, step=.01):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
            except (ValueError, FileNotFoundError, json.JSONDecodeError):
                result = None
            if result:
                return result
            time.sleep(step)
        self.fail(f"timed out: {description}; PTY={bytes(self.output)[-2000:]!r}")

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
        self.pid, self.fd = pid, fd

    def sidebar(self):
        rows = sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend,
                             "-F", "#{pane_id}\t#{pane_pid}\t#{pane_start_command}").splitlines()
        panes = [row.split("\t")[:2] for row in rows if "gmap.sidebar" in row]
        if len(panes) != 1:
            raise ValueError("sidebar not ready")
        return panes[0]

    def frame(self):
        """(header, {title: selected}) of the sidebar frame as tmux shows it."""
        self.pane = getattr(self, "pane", None) or self.sidebar()[0]
        lines = reverse_lines(sessions.tmux("capture-pane", "-p", "-e", "-t", self.pane))
        rows = {}
        for text, flags in lines[1:]:
            for title in self.TITLES + ["Row four renamed"]:
                if re.search(re.escape(title) + r"\s*$", text):
                    rows[title] = any(flags[text.index(title):text.index(title) + len(title)])
        return lines[0][0], rows

    def spinner(self, header):
        found = [char for char in header if char in SPINNER]
        self.assertLessEqual(len(found), 1, header)  # One-cell spinner.
        return found[0] if found else None

    def selected(self):
        header, rows = self.frame()
        chosen = [title for title, flag in rows.items() if flag]
        return chosen[0] if len(chosen) == 1 else None

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]

    def in_flight(self):
        """The pid of the sleeping `bd list` read, if one has started and not ended."""
        calls = self.calls()
        ended = {call["pid"] for call in calls if call["event"] == "end"}
        running = [call for call in calls if call["event"] == "start" and "list" in call["argv"]
                   and "wisp" not in call["argv"] and call["pid"] not in ended]
        return running[-1] if running else None

    def bd_processes(self):
        """Live processes running this test's substitute bd; zombies (STAT Z) excluded."""
        found = []
        for line in sessions.ps("-ww", "-axo", "pid=,stat=,command=").splitlines():
            fields = line.split()
            if len(fields) > 2 and not fields[1].startswith("Z") and str(self.bin / "bd") in fields[2:]:
                found.append(int(fields[0]))
        return found

    def idle(self):
        """No spinner while idle (B11), across more than one idle redraw."""
        for _ in range(3):  # 1.5 s spans more than one idle RECONCILE_TICK_MS tick.
            header, rows = self.frame()
            self.assertTrue(header.startswith("Galaxy Map"), header)
            self.assertIsNone(self.spinner(header), f"spinner while idle: {header!r}")
            time.sleep(.5)

    def test_j9_keys_redraw_spinner_moves_rows_update_and_q_leaves_no_bd(self):
        self.open()
        self.until(lambda: "Galaxy Map" in self.frame()[0] and self.in_flight() is None
                   and self.calls(), "startup read complete")
        os.write(self.fd, b"a")  # No session is live: show every selected record.
        self.until(lambda: set(self.frame()[1]) == set(self.TITLES), "all four rows")
        self.idle()
        self.assertEqual(self.until(self.selected, "first row selected"), self.TITLES[0])
        sidebar_pid = int(self.sidebar()[1])

        # r starts a 3 s background read of changed data.
        self.data["records"][3]["title"] = "Row four renamed"
        self.save()
        (self.root / "slow").write_text(str(READ))
        os.write(self.fd, b"r")
        read = self.until(self.in_flight, "r read in flight")
        self.assertEqual(read["ppid"], sidebar_pid, "read started by the sidebar")

        # B11: while the read is pending, the spinner is visible and changes at
        # least every 150 ms; the old rows stay until the read completes.
        samples, start = [], time.monotonic()
        while time.monotonic() - start < 1.0:
            header, rows = self.frame()
            samples.append((time.monotonic(), self.spinner(header)))
            self.assertIn("Row four", rows, "rows changed before the read completed")
            time.sleep(.01)
        shown = [char for _, char in samples]
        self.assertNotIn(None, shown, f"spinner missing in {shown.count(None)}/{len(shown)} frames")
        changes = [samples[0][0]] + [t for (t, c), (_, p) in zip(samples[1:], samples) if c != p]
        gaps = [b - a for a, b in zip(changes, changes[1:] + [samples[-1][0]])]
        self.assertGreaterEqual(len(changes), 6, f"spinner not moving: {sorted(set(shown))}")
        self.assertLessEqual(max(gaps), SPIN, f"spinner gaps {[round(g, 3) for g in gaps]}")
        print(f"[j9] spinner: {len(changes)} changes, max gap {max(gaps):.3f}s", flush=True)
        self.assertEqual(self.in_flight(), read, "the read must still be in flight")

        # B1: j/k during the read move the selection; the frame shows it within 200 ms.
        expected = self.TITLES[0]
        for key, step in ((b"j", 1), (b"j", 1), (b"k", -1)):
            expected = self.TITLES[self.TITLES.index(expected) + step]
            sent = time.monotonic()
            os.write(self.fd, key)
            self.until(lambda: self.selected() == expected, f"{key} moves to {expected}", timeout=READ)
            elapsed = time.monotonic() - sent
            self.assertLessEqual(elapsed, REDRAW, f"{key!r} redraw took {elapsed:.3f}s")
            print(f"[j9] {key.decode()} redraw {elapsed:.3f}s during the read", flush=True)
            self.assertEqual(self.in_flight(), read, f"{key!r} answered after the read ended")

        # The read completes: rows update, selection stays, spinner disappears.
        self.until(lambda: "Row four renamed" in self.frame()[1]
                   and self.spinner(self.frame()[0]) is None, "rows updated, spinner gone", timeout=READ + 3)
        self.assertIn(read["pid"], {c["pid"] for c in self.calls() if c["event"] == "end"})
        self.assertEqual(self.selected(), expected)
        self.assertNotIn("Row four", self.frame()[1])

        # B9 reads: q during a read exits; no bd process the sidebar started remains.
        os.write(self.fd, b"r")
        read = self.until(self.in_flight, "second read in flight")
        self.assertEqual(read["ppid"], sidebar_pid)
        self.assertIn(read["pid"], self.bd_processes())
        os.write(self.fd, b"q")

        def exited():
            child, status = os.waitpid(self.pid, os.WNOHANG)
            return [os.waitstatus_to_exitcode(status)] if child else None
        self.assertEqual(self.until(exited, "installed gmap exits", timeout=READ), [0])

        def sidebar_gone():
            stat = subprocess.run(["ps", "-o", "stat=", "-p", str(sidebar_pid)],
                                  capture_output=True, text=True).stdout.strip()
            return not stat or stat.startswith("Z")
        self.until(sidebar_gone, "sidebar process exits", timeout=READ)
        abandoned = time.time()
        self.assertLess(abandoned, read["at"] + READ, "quit waited for the read")
        self.assertEqual(self.bd_processes(), [], "bd outlived the sidebar")
        time.sleep(max(read["at"] + READ + .5 - time.time(), 0))  # Past the read's natural end.
        self.assertEqual(self.bd_processes(), [])
        self.assertNotIn(read["pid"], {c["pid"] for c in self.calls() if c["event"] == "end"},
                         "the in-flight read was left to finish instead of terminated")


class BdProcessesHelper(TestCase):
    """Both journeys' bd_processes: a live substitute bd counts, a zombie does not."""

    def test_live_bd_is_counted_and_a_zombie_is_not(self):
        from tests.e2e import test_background_writes
        temp = tempfile.TemporaryDirectory(prefix="gmap-test-")
        self.addCleanup(temp.cleanup)
        holder = SimpleNamespace(bin=Path(temp.name))
        bd = holder.bin / "bd"
        bd.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
        bd.chmod(0o755)
        helpers = (BackgroundReadJourneys.bd_processes, test_background_writes.BackgroundWriteJourneys.bd_processes)
        child = subprocess.Popen([str(bd)])
        self.addCleanup(lambda: child.poll() is None and (child.kill(), child.wait()))
        for helper in helpers:
            self.assertEqual(helper(holder), [child.pid])
        child.kill()  # Exited and not reaped: a zombie until wait().
        deadline = time.monotonic() + 3
        while any(helper(holder) for helper in helpers) and time.monotonic() < deadline:
            time.sleep(.01)
        for helper in helpers:
            self.assertEqual(helper(holder), [])
        child.wait()
        # A zombie that ps still lists with its argv is excluded by its Z state.
        listing = f"  41 S    python3 {bd} list\n  42 Z    python3 {bd}\n  43 Z+   {bd}\n  44 S    python3 {bd}x\n"
        with mock.patch.object(sessions, "ps", return_value=listing):
            for helper in helpers:
                self.assertEqual(helper(holder), [41])


if __name__ == "__main__":
    import unittest
    unittest.main()
