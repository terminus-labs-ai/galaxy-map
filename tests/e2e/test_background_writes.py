"""J11, J11b: installed gmap hides at once while a 3 s hide write runs in the
background, and q waits for it.

Real installed entry point in a private PTY on a private tmux socket; only `bd`
and the native harness are substituted.  The `bd` substitute is rooted (it
answers only --sandbox calls on <root>/.beads), logs every call's start and end
with its pid, and applies `update <id> --remove-label gmap:show` after sleeping
while <root>/slow_write holds a number of seconds; while <root>/fail_write
exists the write fails with "hide write denied".  A write is provably in
flight while it has a start record and no end record.

Proves (spec Increment 1, background work): B5 (h removes a hideable row from
the next frame before its write completes and issues exactly one rooted
remove-label write; on failure the row returns with a red error; Alive
refusal queues nothing) and B9 hide-write part (with a write pending, q shows
`saving…` and exits after the write completes; no bd process started by the
sidebar remains).  B5a, B8 and B10 belong to the unit layer.
"""
from tests.timing import TIMING_SCALE  # noqa: E402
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
import time
import warnings

from tests.fixtures import Fixture
from gmap import sessions

REDRAW = 0.200 * TIMING_SCALE  # The background-work frame bound (B1), seconds
WRITE = 3  # The spec's slow substitute write, seconds
DENIED = "hide write denied"

TRACKER = r'''import json, os, pathlib, sys, time
root = pathlib.Path.cwd()
argv = sys.argv[1:]
def log(event):
    with (root / "calls.jsonl").open("a") as out:
        out.write(json.dumps(dict(event=event, pid=os.getpid(), argv=argv, at=time.time())) + "\n")
log("start")
if "--sandbox" not in argv or "--db" not in argv or argv[argv.index("--db") + 1] != str(root / ".beads"):
    print("substitute: unrooted call", file=sys.stderr)
    sys.exit(4)
data = json.loads((root / "data.json").read_text())
if "update" in argv:
    if "--readonly" in argv or argv[argv.index("update") + 2:] != ["--remove-label", "gmap:show"]:
        print("substitute: unexpected write", file=sys.stderr)
        sys.exit(4)
    if (root / "slow_write").exists():
        time.sleep(float((root / "slow_write").read_text()))
    if (root / "fail_write").exists():
        log("end")
        print("hide write denied", file=sys.stderr)
        sys.exit(3)
    record = next(r for r in data["records"] if r["id"] == argv[argv.index("update") + 1])
    record["labels"].remove("gmap:show")
    (root / "data.json").write_text(json.dumps(data))
    print(json.dumps(record))
elif "--readonly" not in argv:
    print("substitute: unexpected write", file=sys.stderr)
    sys.exit(4)
elif "context" in argv:
    print(json.dumps(dict(beads_dir=str(root / ".beads"), is_redirected=False)))
elif "wisp" in argv:
    print(json.dumps(dict(wisps=[])))
elif "list" in argv:
    label = argv[argv.index("--label") + 1] if "--label" in argv else None  # None: the children read.
    print(json.dumps([r for r in data["records"] if label is None or label in r["labels"]]))
else:
    print("unexpected tracker command", file=sys.stderr)
    sys.exit(5)
log("end")
'''


def red(screen, needle):
    """True when the line showing needle in a capture-pane -e screen draws it
    in red: tmux carries SGR state, so it is tracked through the screen."""
    colour = None
    for token in re.split(r"(\x1b\[[0-9;]*m)", screen):
        if token.startswith("\x1b["):
            for code in (int(n or 0) for n in token[2:-1].split(";")):
                if code in (0, 39):
                    colour = None
                elif 30 <= code <= 37 or 90 <= code <= 97:
                    colour = code
                elif code in (38, 48):
                    colour = colour if code == 48 else code
                    break  # An extended colour: its arguments are not codes.
        elif needle in token:
            return colour == 31
    return False


class BackgroundWriteJourneys(Fixture):
    def setUp(self):
        super().setUp()
        source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = os.environ["PYTHONPATH"] = str(source)
        imported = subprocess.run([sys.executable, "-c", "import gmap.sidebar as s; print(s.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), source / "gmap/sidebar.py")
        self.executable("bd", TRACKER)
        self.data["records"] = [dict(id=work_id, title=title, status="open", updated_at=updated,
                                     labels=["gmap:show", "project:a"])
                                for work_id, title, updated in (("work-live", "Keep alive", "2026-10-09"),
                                                                ("work-1", "Row one", "2026-10-08"),
                                                                ("work-2", "Row two", "2026-10-07"))]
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
        """(pane ID, pane pid) of the one sidebar pane."""
        rows = sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend,
                             "-F", "#{pane_id}\t#{pane_pid}\t#{pane_start_command}").splitlines()
        panes = [row.split("\t")[:2] for row in rows if "gmap.sidebar" in row]
        if len(panes) != 1:
            raise ValueError("sidebar not ready")
        return panes[0]

    def screen(self, escapes=False):
        self.pane = getattr(self, "pane", None) or self.sidebar()[0]
        return sessions.tmux("capture-pane", "-p", *(["-e"] if escapes else []), "-t", self.pane)

    def showing(self, *needles, absent=()):
        text = self.screen()
        return text if (text.startswith("Galaxy Map") and all(n in text for n in needles)
                        and not any(n in text for n in absent)) else None

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]

    def writes(self):
        """(start, end or None) records of every update call, in order."""
        calls = self.calls()
        ends = {call["pid"]: call for call in calls if call["event"] == "end"}
        return [(call, ends.get(call["pid"])) for call in calls
                if call["event"] == "start" and "update" in call["argv"]]

    def idle(self):
        """Every bd call has ended."""
        calls = self.calls()
        return calls and len([c for c in calls if c["event"] == "start"]) == len(
            [c for c in calls if c["event"] == "end"])

    def write_argv(self, work_id):
        return ["--sandbox", "--db", str(self.root / ".beads"), "--json",
                "update", work_id, "--remove-label", "gmap:show"]

    def labels(self, work_id):
        data = json.loads((self.root / "data.json").read_text())
        return next(r for r in data["records"] if r["id"] == work_id)["labels"]

    def bd_processes(self):
        """Live processes running this test's substitute bd; zombies (STAT Z) excluded."""
        found = []
        for line in sessions.ps("-ww", "-axo", "pid=,stat=,command=").splitlines():
            fields = line.split()
            if len(fields) > 2 and not fields[1].startswith("Z") and str(self.bin / "bd") in fields[2:]:
                found.append(int(fields[0]))
        return found

    def exited(self):
        child, status = os.waitpid(self.pid, os.WNOHANG)
        return [os.waitstatus_to_exitcode(status)] if child else None

    def ready(self):
        """Open gmap and show all rows once the startup reads have ended."""
        self.open()
        self.until(lambda: self.showing() and self.idle(), "startup read complete")
        os.write(self.fd, b"a")
        self.until(lambda: self.showing("Keep alive", "Row one", "Row two"), "all rows")

    def timed_hide(self, title):
        """h on the selected row; the row leaves the next frame while its write is in flight."""
        (self.root / "slow_write").write_text(str(WRITE))
        before = len(self.writes())
        sent = time.monotonic()
        os.write(self.fd, b"h")
        self.until(lambda: self.showing(absent=(title,)), f"h removes {title}", timeout=WRITE)
        elapsed = time.monotonic() - sent
        self.assertLessEqual(elapsed, REDRAW, f"h took {elapsed:.3f}s to remove {title}")
        self.until(lambda: len(self.writes()) > before, "the hide write starts", timeout=WRITE)
        start, end = self.writes()[-1]
        self.assertIsNone(end, f"{title} was removed only after its write completed")
        print(f"[j11] h removed {title} in {elapsed:.3f}s, write in flight", flush=True)
        return start

    def test_j11_hide_removes_the_row_at_once_and_a_failed_write_returns_it_in_red(self):
        self.cli("start", "work-live", "--harness", "claude")
        self.wait_output(sessions.inspect(self.root, "work-live"), "NATIVE")
        self.ready()

        # Alive refusal queues nothing.
        os.write(self.fd, b"h")
        self.until(lambda: self.showing("Cannot hide Alive work", "Keep alive"), "Alive refusal")
        time.sleep(.5)
        self.assertEqual(self.writes(), [], "the Alive refusal queued a write")

        # h on Row one: gone from the next frame; exactly one rooted remove-label write.
        os.write(self.fd, b"j")
        start = self.timed_hide("Row one")
        self.assertEqual(start["argv"], self.write_argv("work-1"))
        self.until(lambda: self.writes()[-1][1], "the hide write completes", timeout=WRITE + 3)
        self.until(self.idle, "the post-write read ends")
        self.assertEqual([call["argv"] for call, _ in self.writes()], [self.write_argv("work-1")])
        self.assertNotIn("gmap:show", self.labels("work-1"))
        self.assertTrue(self.showing("Keep alive", "Row two", absent=("Row one",)))

        # A failing write: the row returns with a red error, and is not retried.
        (self.root / "fail_write").write_text("")
        os.write(self.fd, b"j")
        start = self.timed_hide("Row two")
        self.assertEqual(start["argv"], self.write_argv("work-2"))
        self.until(lambda: self.showing("Row two", DENIED), "the row returns with the error",
                   timeout=WRITE + 3)
        self.assertTrue(red(self.screen(escapes=True), DENIED), "the write error is not red")
        time.sleep(1)
        self.assertEqual([call["argv"] for call, _ in self.writes()],
                         [self.write_argv("work-1"), self.write_argv("work-2")], "a failed write was retried")
        self.assertIn("gmap:show", self.labels("work-2"))

        os.write(self.fd, b"q")
        self.assertEqual(self.until(self.exited, "installed gmap exits", timeout=WRITE), [0])

    def test_j11b_q_with_a_pending_hide_shows_saving_and_exits_after_the_write(self):
        self.ready()
        sidebar_pid = int(self.sidebar()[1])
        os.write(self.fd, b"j")
        self.timed_hide("Row one")
        os.write(self.fd, b"q")
        self.until(lambda: "saving…" in self.screen(), "q shows saving…", timeout=WRITE)
        self.assertIsNone(self.writes()[-1][1], "the write completed before saving… showed")
        self.assertIsNone(self.exited(), "gmap exited before the write completed")

        code = self.until(self.exited, "installed gmap exits", timeout=WRITE + 3)
        left = time.time()
        self.assertEqual(code, [0])
        _, end = self.writes()[-1]
        self.assertIsNotNone(end, "gmap exited before the write completed")
        self.assertLessEqual(end["at"], left)
        self.assertNotIn("gmap:show", self.labels("work-1"))

        def sidebar_gone():
            stat = subprocess.run(["ps", "-o", "stat=", "-p", str(sidebar_pid)],
                                  capture_output=True, text=True).stdout.strip()
            return not stat or stat.startswith("Z")
        self.until(sidebar_gone, "sidebar process exits", timeout=WRITE)
        self.assertEqual(self.bd_processes(), [], "bd outlived the sidebar")


if __name__ == "__main__":
    import unittest
    unittest.main()
