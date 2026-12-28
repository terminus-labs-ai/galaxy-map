"""J12, J13: installed gmap shows a starting row at once while a 3 s picker
write runs in the background, launches only after the write succeeds, and q
drops a launch still waiting on its write.

Real installed entry point in a private PTY on a private tmux socket; only `bd`
and the native harness are substituted.  The `bd` substitute is rooted (it
answers only --sandbox calls on <root>/.beads), logs every call's start and end
with its pid, and applies `update <id> --add-label gmap:show` or `create` after
sleeping while <root>/slow_write holds a number of seconds; while
<root>/fail_write exists the write fails with "picker write denied"; while
<root>/slow_context holds a number of seconds the context read sleeps that
long.  The native `claude` (and, where a test adds it, `codex`) substitute logs its argv, cwd and start time.  A write is
provably in flight while it has a start record and no end record.

Proves (spec Increment 1, background work): B6 (choosing a harness for an
existing record shows a starting row at once and launches only after the
add-label write succeeds; on failure nothing launches, the starting row is
removed and a red error shows), B6a (the starting row shows a gray · and gray
starting…, is visible under the active filter, and h on it is refused with no
write), B7 (creating a record moves to the harness step at once; the launch
uses the created ID after the create succeeds; on failure nothing launches,
the starting row is removed and a red error shows) and B9a (q after choosing a
harness while its write is pending completes the write and launches nothing).
B6b, B7a, B8b and B10 belong to the unit layer.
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

from tests.fixtures import Fixture, back_to_sidebar
from gmap import sessions

REDRAW = 0.200 * TIMING_SCALE  # The background-work frame bound (B1), seconds
WRITE = 3  # The spec's slow substitute write, seconds
DENIED = "picker write denied"
STARTING = "starting…"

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
if "update" in argv or "create" in argv:
    if "--readonly" in argv:
        print("substitute: unexpected write", file=sys.stderr)
        sys.exit(4)
    if (root / "slow_write").exists():
        time.sleep(float((root / "slow_write").read_text()))
    if (root / "fail_write").exists():
        log("end")
        print("picker write denied", file=sys.stderr)
        sys.exit(3)
    data = json.loads((root / "data.json").read_text())
    if "create" in argv:
        n = 1
        while any(r["id"] == f"new-{n}" for r in data["records"]):
            n += 1
        record = dict(id=f"new-{n}", title=argv[argv.index("create") + 1], status="open",
                      labels=argv[argv.index("-l") + 1].split(","))
        data["records"].append(record)
    else:
        if argv[argv.index("update") + 2:] != ["--add-label", "gmap:show"]:
            print("substitute: unexpected write", file=sys.stderr)
            sys.exit(4)
        record = next(r for r in data["records"] if r["id"] == argv[argv.index("update") + 1])
        record["labels"].append("gmap:show")
    (root / "data.json").write_text(json.dumps(data))
    print(json.dumps(record))
elif "--readonly" not in argv:
    print("substitute: unexpected write", file=sys.stderr)
    sys.exit(4)
elif "context" in argv:
    if (root / "slow_context").exists():
        time.sleep(float((root / "slow_context").read_text()))
    print(json.dumps(dict(beads_dir=str(root / ".beads"), is_redirected=False)))
elif "wisp" in argv:
    print(json.dumps(dict(wisps=[])))
elif "list" in argv:
    data = json.loads((root / "data.json").read_text())
    label = argv[argv.index("--label") + 1] if "--label" in argv else None  # None: the children read.
    records = [r for r in data["records"] if label is None or label in r["labels"]]
    if "--status" in argv:
        records = [r for r in records if r["status"] in argv[argv.index("--status") + 1].split(",")]
    print(json.dumps(sorted(records, key=lambda r: r.get("updated_at", ""), reverse=True)))
else:
    print("unexpected tracker command", file=sys.stderr)
    sys.exit(5)
log("end")
'''

NATIVE = r'''import json, os, sys, time
with open(%r, "a") as out:
    out.write(json.dumps(dict(argv=sys.argv, cwd=os.getcwd(), pid=os.getpid(), at=time.time())) + "\n")
print("NATIVE READY", flush=True)
for line in sys.stdin:
    print("USER:" + line.strip(), flush=True)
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


def styled_lines(text):
    """Per-line lists of (char, foreground) from a capture-pane -e screen; SGR
    state carries across lines, so it is tracked through the whole screen."""
    fg, lines, cells = None, [], []
    for token in re.split(r"(\x1b\[[0-9;]*m|\n)", text):
        if token == "\n":
            lines.append(cells)
            cells = []
        elif token.startswith("\x1b["):
            codes = [int(n or 0) for n in token[2:-1].split(";")]
            while codes:
                code = codes.pop(0)
                if code in (0, 39):
                    fg = None
                elif 30 <= code <= 37:
                    fg = code - 30
                elif 90 <= code <= 97:
                    fg = code - 90 + 8
                elif code == 38 and codes[:1] == [5]:
                    codes.pop(0)
                    fg = codes.pop(0)
        else:
            cells.extend((char, fg) for char in token)
    return lines + [cells] if cells else lines


class PickerWriteJourneys(Fixture):
    def setUp(self):
        super().setUp()
        self.env["TERM"] = os.environ["TERM"] = "xterm-256color"
        source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = os.environ["PYTHONPATH"] = str(source)
        imported = subprocess.run([sys.executable, "-c", "import gmap.sidebar as s; print(s.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), source / "gmap/sidebar.py")
        self.executable("bd", TRACKER)
        self.executable("claude", NATIVE % str(self.root / "native.jsonl"))
        self.data = dict(records=[
            dict(id="work-c", title="Hidden idea", status="open", updated_at="2026-10-09",
                 labels=["project:a"]),
            dict(id="work-d", title="Second idea", status="open", updated_at="2026-10-08",
                 labels=["project:a"])], wisps=[])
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
                             "-F", "#{pane_id}\t#{pane_start_command}").splitlines()
        panes = [row.split("\t")[0] for row in rows if "gmap.sidebar" in row]
        if len(panes) != 1:
            raise ValueError("sidebar not ready")
        return panes[0]

    def screen(self, escapes=False):
        self.pane = getattr(self, "pane", None) or self.sidebar()
        return sessions.tmux("capture-pane", "-p", *(["-e"] if escapes else []), "-t", self.pane)

    def has(self, *needles, absent=()):
        text = self.screen()
        return text if all(n in text for n in needles) and not any(n in text for n in absent) else None

    def showing(self, *needles, absent=()):
        text = self.has(*needles, absent=absent)
        return text if text and text.startswith("Galaxy Map: active") else None

    def calls(self):
        return [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]

    def writes(self):
        """(start, end or None) records of every update or create call, in order."""
        calls = self.calls()
        ends = {call["pid"]: call for call in calls if call["event"] == "end"}
        return [(call, ends.get(call["pid"])) for call in calls
                if call["event"] == "start" and ("update" in call["argv"] or "create" in call["argv"])]

    def idle(self):
        calls = self.calls()
        return calls and len([c for c in calls if c["event"] == "start"]) == len(
            [c for c in calls if c["event"] == "end"])

    def natives(self):
        path = self.root / "native.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def labels(self, work_id):
        data = json.loads((self.root / "data.json").read_text())
        return next(r for r in data["records"] if r["id"] == work_id)["labels"]

    def exited(self):
        child, status = os.waitpid(self.pid, os.WNOHANG)
        return [os.waitstatus_to_exitcode(status)] if child else None

    def ready(self):
        """Open gmap on the active view once the startup reads have ended; then
        every picker write sleeps WRITE seconds."""
        self.open()
        self.until(lambda: self.showing() and self.idle(), "startup read complete")
        (self.root / "slow_write").write_text(str(WRITE))

    def to_harness(self, query=""):
        """n, the first topic (a/), an optional record filter, then Enter."""
        os.write(self.fd, b"n")
        self.until(lambda: self.has("New: topic", "a/"), "topic step")
        os.write(self.fd, b"\r")
        self.until(lambda: self.has("New: record", "work-c Hidden idea"), "record step loaded")
        os.write(self.fd, query.encode() + b"\r")
        self.until(lambda: self.has("New: harness"), "harness step")

    def choose(self, title, writes=1):
        """Choose c: the starting row shows at once under the active filter
        while its write (one new one, or the create already running) is in
        flight, and nothing has launched."""
        writes, natives = len(self.writes()) + writes, len(self.natives())
        sent = time.monotonic()
        os.write(self.fd, b"c")
        self.until(lambda: self.showing(title, STARTING), f"{title} starting row", timeout=WRITE)
        elapsed = time.monotonic() - sent
        self.assertLessEqual(elapsed, REDRAW, f"the starting row took {elapsed:.3f}s")
        self.until(lambda: len(self.writes()) == writes, "the write starts", timeout=WRITE)
        self.assertIsNone(self.writes()[-1][1], "the starting row showed only after its write")
        self.assertEqual(len(self.natives()), natives, "a session launched before its write")
        print(f"[picker] {title} starting row in {elapsed:.3f}s, write in flight", flush=True)

    def starting_style(self, title):
        """(session icon, reason) cells of the title's row, each with its foreground."""
        for cells in styled_lines(self.screen(True)):
            row = "".join(char for char, _ in cells)
            if title in row:
                icon = cells[11]
                start = row.index(STARTING)
                return icon, {fg for _, fg in cells[start:start + len(STARTING)]}
        return None

    def update_argv(self, work_id):
        return ["--sandbox", "--db", str(self.root / ".beads"), "--json",
                "update", work_id, "--add-label", "gmap:show"]

    def create_argv(self, title):
        return ["--sandbox", "--db", str(self.root / ".beads"), "--json", "create", title,
                "--id", "a-1", "-t", "task", "-l", "project:a,gmap:show,gmap:session"]  # FR 34: unassigned.

    def test_j12_starting_row_launches_after_the_add_label_write_and_a_failed_write_launches_nothing(self):
        """J12: B6 and B6a."""
        # gmap-92 (FR 28): claude without injection, so its launch argv stays bare.
        config = Path(self.temp.name) / "config"
        (config / "gmap").mkdir(parents=True)
        (config / "gmap" / "config.toml").write_text(
            '[harness.claude]\ninject = "none"\n[harness.codex]\n[harness.spectre]\n')
        os.environ["XDG_CONFIG_HOME"] = self.env["XDG_CONFIG_HOME"] = str(config)
        sessions.tmux("set-environment", "-g", "XDG_CONFIG_HOME", str(config))  # The sidebar's env.
        self.ready()
        self.to_harness()
        self.choose("Hidden idea")

        # B6a: gray · and gray starting…, under the active filter; h is refused with no write.
        self.assertEqual(self.starting_style("Hidden idea"), (("·", 8), {8}))
        os.write(self.fd, b"h")
        self.until(lambda: self.showing("Cannot hide Alive work", "Hidden idea", STARTING), "h refused")

        # B6: the launch follows the logged add-label write.
        self.until(lambda: self.writes()[-1][1], "the add-label write completes", timeout=WRITE + 3)
        native = self.until(self.natives, "the session launches")[0]
        self.assertGreaterEqual(native["at"], self.writes()[-1][1]["at"], "launched before the write ended")
        self.assertEqual((native["argv"][1:], native["cwd"]), ([], str(self.root / "a")))
        self.assertEqual([call["argv"] for call, _ in self.writes()], [self.update_argv("work-c")],
                         "h on the starting row wrote nothing")
        self.assertIn("gmap:show", self.labels("work-c"))
        self.until(lambda: self.showing("Hidden idea", absent=(STARTING,)), "the live row replaces it")
        self.assertEqual(sessions.inspect(self.root, "work-c")["state"], "Alive")
        back_to_sidebar(self.root)

        # B6: a failing write launches nothing, removes the starting row, shows a red error.
        (self.root / "fail_write").write_text("")
        self.to_harness("Second")
        self.choose("Second idea")
        self.until(lambda: self.showing(DENIED, absent=("Second idea",)), "the starting row is removed",
                   timeout=WRITE + 3)
        self.assertTrue(red(self.screen(escapes=True), DENIED), "the write error is not red")
        time.sleep(1)
        self.assertEqual(len(self.natives()), 1, "a failed write launched a session")
        self.assertIsNone(sessions.inspect(self.root, "work-d"))
        self.assertNotIn("gmap:show", self.labels("work-d"))
        os.write(self.fd, b"q")
        self.assertEqual(self.until(self.exited, "installed gmap exits", timeout=WRITE), [0])

    def test_j13_create_moves_to_the_harness_step_at_once_and_launches_with_the_created_id(self):
        """J13: B7, including a failing create."""
        self.ready()
        for title, failing in (("Fresh session", False), ("Doomed session", True)):
            if failing:
                (self.root / "fail_write").write_text("")
            os.write(self.fd, b"n")
            self.until(lambda: self.has("New: topic", "a/"), "topic step")
            os.write(self.fd, b"\r")
            self.until(lambda: self.has("New: record", "work-c Hidden idea"), "record step loaded")
            os.write(self.fd, b"+" + title.encode())
            self.until(lambda: self.has("Title: " + title), "title typed")
            writes, sent = len(self.writes()), time.monotonic()
            os.write(self.fd, b"\r")
            self.until(lambda: self.has("New: harness", title), "harness step", timeout=WRITE)
            elapsed = time.monotonic() - sent
            self.assertLessEqual(elapsed, REDRAW, f"the harness step took {elapsed:.3f}s")
            self.until(lambda: len(self.writes()) > writes, "the create starts", timeout=WRITE)
            self.assertIsNone(self.writes()[-1][1], "the harness step waited for the create")
            self.choose(title, writes=0)
            if not failing:
                native = self.until(self.natives, "the session launches", timeout=WRITE + 3)[0]
                self.assertGreaterEqual(native["at"], self.writes()[-1][1]["at"])
                self.assertEqual(native["cwd"], str(self.root / "a"))
                session = self.until(lambda: sessions.inspect(self.root, "new-1"), "launched as new-1")
                self.assertEqual(session["state"], "Alive")
                self.until(lambda: self.showing(title, absent=(STARTING,)), "the live row replaces it")
                back_to_sidebar(self.root)
            else:
                self.until(lambda: self.showing(DENIED, absent=(title,)), "the starting row is removed",
                           timeout=WRITE + 3)
                self.assertTrue(red(self.screen(escapes=True), DENIED), "the write error is not red")
                time.sleep(1)
                self.assertEqual(len(self.natives()), 1, "a failed create launched a session")
        self.assertEqual([call["argv"] for call, _ in self.writes()],
                         [self.create_argv("Fresh session"), self.create_argv("Doomed session")])
        self.assertEqual([r["id"] for r in json.loads((self.root / "data.json").read_text())["records"]],
                         ["work-c", "work-d", "new-1"])
        os.write(self.fd, b"q")
        self.assertEqual(self.until(self.exited, "installed gmap exits", timeout=WRITE), [0])

    def test_j13_invalid_tracker_config_fails_the_create_before_any_write(self):
        """J13: B7 failure path for FR 35 (T3-r6): an invalid [tracker] assignee
        removes the starting row, launches nothing, shows the error in red and
        logs no create write."""
        config = Path(self.temp.name) / "config"
        (config / "gmap").mkdir(parents=True)
        path = config / "gmap" / "config.toml"
        path.write_text("[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
                        "[tracker]\nassignee = 3\n")
        os.environ["XDG_CONFIG_HOME"] = self.env["XDG_CONFIG_HOME"] = str(config)
        sessions.tmux("set-environment", "-g", "XDG_CONFIG_HOME", str(config))  # The sidebar's env.
        self.executable("codex", NATIVE % str(self.root / "native.jsonl"))
        self.ready()
        title = "Misconfigured session"
        os.write(self.fd, b"n")
        self.until(lambda: self.has("New: topic", "a/"), "topic step")
        os.write(self.fd, b"\r")
        self.until(lambda: self.has("New: record", "work-c Hidden idea"), "record step loaded")
        os.write(self.fd, b"+" + title.encode())
        self.until(lambda: self.has("Title: " + title), "title typed")
        # The create's verify read sleeps, so x lands while the create is pending.
        (self.root / "slow_context").write_text(str(WRITE))
        os.write(self.fd, b"\r")
        self.until(lambda: self.has("New: harness", title), "harness step", timeout=WRITE)
        os.write(self.fd, b"x")
        self.until(lambda: self.showing(title, STARTING), f"{title} starting row", timeout=WRITE)
        error = "tracker config: invalid assignee in"
        self.until(lambda: self.showing(error, absent=(title,)), "the starting row is removed",
                   timeout=WRITE + 3)
        self.assertIn(error + " " + str(path)[:20], self.screen())
        self.assertTrue(red(self.screen(escapes=True), error), "the config error is not red")
        time.sleep(1)
        self.assertEqual(self.natives(), [], "a failed create launched a session")
        self.assertEqual(self.writes(), [], "a create write ran despite the invalid config")
        self.assertEqual([r["id"] for r in json.loads((self.root / "data.json").read_text())["records"]],
                         ["work-c", "work-d"])
        os.write(self.fd, b"q")
        self.assertEqual(self.until(self.exited, "installed gmap exits", timeout=WRITE), [0])

    def test_j13_q_while_the_write_is_pending_completes_it_and_launches_nothing(self):
        """J13: B9a."""
        self.ready()
        self.to_harness()
        self.choose("Hidden idea")
        os.write(self.fd, b"q")
        self.until(lambda: "saving…" in self.screen(), "q shows saving…", timeout=WRITE)
        self.assertIsNone(self.writes()[-1][1], "the write completed before saving… showed")
        self.assertEqual(self.until(self.exited, "installed gmap exits", timeout=WRITE + 3), [0])
        left = time.time()
        _, end = self.writes()[-1]
        self.assertIsNotNone(end, "gmap exited before the write completed")
        self.assertLessEqual(end["at"], left)
        self.assertIn("gmap:show", self.labels("work-c"), "the write completed")
        time.sleep(1)
        self.assertEqual(self.natives(), [], "a launch ran after q")
        self.assertIsNone(sessions.inspect(self.root, "work-c"))


if __name__ == "__main__":
    import unittest
    unittest.main()
