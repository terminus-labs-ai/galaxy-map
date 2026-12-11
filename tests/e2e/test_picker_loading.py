"""J10: installed gmap opens the picker without waiting on a 3 s candidate read.

Real installed entry point in a private PTY on a private tmux socket; only `bd`
is substituted.  The substitute is rooted (it answers only --readonly calls on
<root>/.beads) and logs every call's start and end.  A topic's candidate read
(`bd list ... --status ... --sort ...`) sleeps while <root>/slow holds a number of
seconds and fails while <root>/fail exists, so a read is provably pending
while it has a start record and no end record.

Proves (spec Increment 1, FR 18): B3 E part.  With a 3 s candidate read, `n`
shows the picker and Enter shows `loading…` within 200 ms, then the records;
a failing candidate read shows its error; Esc while loading returns to the
topic list and a second Esc closes the picker, and the abandoned topic's
records never appear.  B3a and B10 belong to the unit layer.
"""
from tests.timing import TIMING_SCALE  # noqa: E402
import fcntl
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import termios
import threading
import time
import warnings

from tests.fixtures import Fixture
from gmap import sessions

REDRAW = 0.200 * TIMING_SCALE  # J10 bound, seconds
READ = 3  # The spec's slow substitute read, seconds
LOADING = "loading…"

TRACKER = r'''import json, os, pathlib, sys, time
root = pathlib.Path.cwd()
argv = sys.argv[1:]
candidate = "list" in argv and "--sort" in argv
def log(event):
    with (root / "calls.jsonl").open("a") as out:
        out.write(json.dumps(dict(event=event, pid=os.getpid(), argv=argv,
                                  candidate=candidate, at=time.time())) + "\n")
log("start")
if "--readonly" not in argv or "--db" not in argv or argv[argv.index("--db") + 1] != str(root / ".beads"):
    print("substitute: unrooted or writing call", file=sys.stderr)
    sys.exit(4)
records = json.loads((root / "data.json").read_text())["records"]
if candidate and (root / "slow").exists():
    time.sleep(float((root / "slow").read_text()))
if candidate and (root / "fail").exists():
    log("end")
    print("candidates down", file=sys.stderr)
    sys.exit(3)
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


class PickerLoadingJourney(Fixture):
    def setUp(self):
        super().setUp()
        source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = os.environ["PYTHONPATH"] = str(source)
        imported = subprocess.run([sys.executable, "-c", "import gmap.sidebar as s; print(s.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), source / "gmap/sidebar.py")
        self.executable("bd", TRACKER)
        self.data["records"] = [dict(id="work-a1", title="Alpha one", status="open",
                                     updated_at="2026-10-09", labels=["project:a"])]
        self.save()
        sessions.tmux("new-session", "-d", "-s", "unrelated", "sleep", "600")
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

    def screen(self):
        """The sidebar pane's text as tmux shows it."""
        if getattr(self, "pane", None) is None:
            rows = sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend,
                                 "-F", "#{pane_id}\t#{pane_start_command}").splitlines()
            panes = [row.split("\t")[0] for row in rows if "gmap.sidebar" in row]
            if len(panes) != 1:
                raise ValueError("sidebar not ready")
            self.pane = panes[0]
        return sessions.tmux("capture-pane", "-p", "-t", self.pane)

    def header(self, text):
        return text.splitlines()[0] if text else ""

    def showing(self, heading, *needles):
        """The current screen when its header starts with heading and it shows every needle."""
        text = self.screen()
        return text if self.header(text).startswith(heading) and all(n in text for n in needles) else None

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]

    def candidate_ends(self):
        return sum(1 for call in self.calls() if call["candidate"] and call["event"] == "end")

    def timed(self, key, heading, *needles):
        """Send key; return (screen, seconds until it shows heading and needles)."""
        sent = time.monotonic()
        os.write(self.fd, key)
        text = self.until(lambda: self.showing(heading, *needles), f"{key!r} shows {heading} {needles}",
                          timeout=READ)
        return text, time.monotonic() - sent

    def open_record_step(self):
        """From the work list: n, then Enter on topic a/ while its 3 s read is slow."""
        topics, elapsed = self.timed(b"n", "New: topic", "a/")
        self.assertLessEqual(elapsed, REDRAW, f"n took {elapsed:.3f}s to show the picker")
        ends = self.candidate_ends()
        loading, elapsed = self.timed(b"\r", "New: record", LOADING)
        self.assertLessEqual(elapsed, REDRAW, f"Enter took {elapsed:.3f}s to show {LOADING}")
        self.assertEqual(self.candidate_ends(), ends, f"{LOADING} shown only after the read completed")
        self.assertNotIn("Alpha one", loading)
        print(f"[j10] Enter {elapsed:.3f}s to {LOADING}", flush=True)

    def test_j10_picker_loads_then_shows_records_errors_and_esc_while_loading(self):
        self.open()
        self.until(lambda: self.showing("Galaxy Map") and self.calls(), "work list after startup read")
        (self.root / "slow").write_text(str(READ))

        # n shows the picker at once; the record step shows loading…, then the records.
        self.open_record_step()
        loaded = self.until(lambda: self.showing("New: record", "Alpha one"), "records after the read",
                            timeout=READ + 3)
        self.assertNotIn(LOADING, loaded)
        self.assertGreaterEqual(self.candidate_ends(), 1, "records shown before the read completed")

        # Esc while loading returns to the topic list; a second Esc closes the picker.
        os.write(self.fd, b"\x1b")
        self.until(lambda: self.showing("New: topic", "a/"), "back to the topic list")
        os.write(self.fd, b"\x1b")
        self.until(lambda: self.showing("Galaxy Map"), "picker closed")
        self.open_record_step()
        ends = self.candidate_ends()
        os.write(self.fd, b"\x1b")
        topics = self.until(lambda: self.showing("New: topic", "a/"), "Esc while loading returns to the topics",
                            timeout=READ)
        self.assertEqual(self.candidate_ends(), ends, "Esc was answered only after the read completed")
        self.assertNotIn(LOADING, topics)
        os.write(self.fd, b"\x1b")
        self.until(lambda: self.showing("Galaxy Map"), "a second Esc closes the picker", timeout=READ)
        self.until(lambda: self.candidate_ends() > ends, "the abandoned read ends", timeout=READ + 3)
        time.sleep(.5)  # Several loop iterations after the abandoned result arrived.
        after = self.screen()
        self.assertTrue(self.header(after).startswith("Galaxy Map"), after)
        self.assertNotIn("Alpha one", after, "the abandoned topic's records appeared")

        # A failing candidate read shows its error in the picker.
        (self.root / "fail").write_text("")
        self.open_record_step()
        failed = self.until(lambda: (lambda t: t if t and self.header(t).startswith("New:")
                                     and "candidates down" in t else None)(self.screen()),
                            "the failed read's error in the picker", timeout=READ + 3)
        self.assertNotIn(LOADING, failed)
        self.assertNotIn("Alpha one", failed)

        os.write(self.fd, b"q")

        def exited():
            child, status = os.waitpid(self.pid, os.WNOHANG)
            return [os.waitstatus_to_exitcode(status)] if child else None
        self.assertEqual(self.until(exited, "installed gmap exits", timeout=READ), [0])


if __name__ == "__main__":
    import unittest
    unittest.main()
