"""H2-H4/J3-J4: installed gmap, real curses/PTY/tmux, isolated boundaries."""
import copy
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


TRACKER = r'''import json, pathlib, sys
root = pathlib.Path.cwd()
argv = sys.argv[1:]
with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps(dict(argv=argv, cwd=str(root))) + "\n")
data = json.loads((root / "data.json").read_text())
if "context" in argv:
    print(json.dumps(dict(beads_dir=str(root / ".beads"), is_redirected=False)))
elif "update" in argv:
    if data.get("fail_update"):
        print("hide boundary denied write", file=sys.stderr)
        sys.exit(3)
    index = argv.index("update")
    work, operation, label = argv[index + 1:]
    record = next(r for r in data["records"] if r["id"] == work)
    if operation == "--remove-label":
        record["labels"] = [value for value in record["labels"] if value != label]
    elif operation == "--add-label":
        if label not in record["labels"]: record["labels"].append(label)
    else:
        print("unsupported write", file=sys.stderr)
        sys.exit(4)
    (root / "data.json").write_text(json.dumps(data))
    print(json.dumps(record))
elif "wisp" in argv:
    print(json.dumps(dict(wisps=[])))
elif "list" in argv:
    records = data["records"]
    if "--label" in argv:
        label = argv[argv.index("--label") + 1]
        records = [r for r in records if label in r["labels"]]
    if "--status" in argv:
        statuses = argv[argv.index("--status") + 1].split(",")
        records = [r for r in records if r["status"] in statuses]
    print(json.dumps(records))
else:
    print("unexpected tracker command", file=sys.stderr)
    sys.exit(5)
'''

NATIVE = r'''import json, os, pathlib, sys
with (pathlib.Path.cwd().parent / "native.jsonl").open("a") as log:
    log.write(json.dumps(dict(pid=os.getpid(), cwd=os.getcwd(), argv=sys.argv)) + "\n")
print("NATIVE READY", flush=True)
for line in sys.stdin:
    print("USER:" + line.strip(), flush=True)
    if line.strip() == "quit": break
'''


class HideRowJourneys(Fixture):
    def setUp(self):
        super().setUp()
        source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = str(source)
        os.environ["PYTHONPATH"] = str(source)
        self.assertEqual(Path(sessions.__file__).resolve(), source / "gmap/sessions.py")
        imported = subprocess.run([sys.executable, "-c", "import gmap.cli; print(gmap.cli.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), source / "gmap/cli.py")
        self.assertIn("from gmap.cli import main", Path(self.gmap).read_text())
        self.executable("bd", TRACKER)
        self.executable("claude", NATIVE)
        self.target = "work-a.full-identity"
        self.title = "Hide ah target"
        self.data["records"][0].update(
            id=self.target, title=self.title, status="deferred", assignee="diego",
            priority=1, description="preserve description", notes="preserve notes",
            created_at="2026-10-01", updated_at="2026-10-08", closed_at=None,
            labels=["gmap:show", "project:a", "unrelated:keep"],
            metadata={"nested": {"values": [1, "keep"]}},
            dependencies=[{"id": "other", "type": "blocks"}])
        self.save()
        subprocess.run(["tmux", "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
                        "new-session", "-d", "-s", "unrelated", "sleep", "600"],
                       check=True, timeout=10)
        sessions.tmux("set-option", "-g", "assume-paste-time", "0")
        self.frontend = sessions.identity(self.root, "\0sidebar")
        self.outputs = []
        self.mappings = {str(p): p.read_bytes() for p in self.root.glob("*/.gmap.yaml")}

    def tearDown(self):
        destination = os.environ.get("GMAP_E2E_ARTIFACT_DIR")
        if destination:
            for index, output in enumerate(self.outputs):
                (Path(destination) / f"{self._testMethodName}-{index}.pty").write_bytes(output)
        super().tearDown()

    def pty(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
            os.chdir(self.root)
            os.execvpe(self.gmap, [self.gmap], self.env)
        output = bytearray()
        self.outputs.append(output)

        def drain():
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                output.extend(chunk)
        threading.Thread(target=drain, daemon=True).start()

        def stop():
            try:
                os.kill(pid, 15)
                os.waitpid(pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            os.close(fd)
        self.addCleanup(stop)
        return pid, fd

    def until(self, check, description, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
            except (ValueError, FileNotFoundError, json.JSONDecodeError):
                result = None
            if result:
                return result
            time.sleep(.04)
        self.fail(f"timed out: {description}; PTYs={list(map(bytes, self.outputs))!r}")

    def screen(self):
        rows = sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend,
                             "-F", "#{pane_id}\t#{pane_start_command}").splitlines()
        panes = [row.split("\t")[0] for row in rows if "gmap.sidebar" in row]
        if len(panes) != 1:
            raise ValueError("sidebar not ready")
        return sessions.tmux("capture-pane", "-p", "-t", panes[0])

    def frame(self, heading, present=(), absent=()):
        def ready():
            text = self.screen()
            return text if (text.startswith(heading) and all(s in text for s in present)
                            and all(s not in text for s in absent)) else None
        return self.until(ready, f"{heading}: present={present}, absent={absent}")

    def view(self, present=(), absent=(), mode="active"):
        text = self.frame("Galaxy Map", present, absent)
        self.assertIn(mode, text.splitlines()[0])
        return text

    def quit(self, pid, fd):
        os.write(fd, b"q")
        def done():
            child, status = os.waitpid(pid, os.WNOHANG)
            return [os.waitstatus_to_exitcode(status)] if child else None
        self.assertEqual(self.until(done, "installed gmap exits"), [0])

    def durable(self):
        return json.loads((self.root / "data.json").read_text())

    def writes(self):
        calls = [json.loads(line) for line in (self.root / "calls.jsonl").read_text().splitlines()]
        for call in calls:
            self.assertEqual(call["cwd"], str(self.root))
            argv = call["argv"]
            self.assertIn("--sandbox", argv)
            self.assertEqual(argv[argv.index("--db") + 1], str(self.root / ".beads"))
        return [call["argv"] for call in calls if "--readonly" not in call["argv"]]

    def write(self, operation):
        return ["--sandbox", "--db", str(self.root / ".beads"), "--json",
                "update", self.target, operation, "gmap:show"]

    def start_target(self, exited=False):
        self.cli("start", self.target, "--harness", "claude")
        work = sessions.inspect(self.root, self.target)
        self.wait_output(work, "NATIVE READY")
        sessions.tmux("send-keys", "-t", work["pane"], "history-sentinel", "Enter")
        self.wait_output(work, "USER:history-sentinel")
        if exited:
            sessions.tmux("send-keys", "-t", work["pane"], "quit", "Enter")
            self.until(lambda: sessions.inspect(self.root, self.target)["state"] == "Exited",
                       "native exits with pane retained")
            self.wait_dead_render(work["pane"])
            work = sessions.inspect(self.root, self.target)
        return work

    def wait_dead_render(self, pane):
        """gmap-145: wait out tmux's two-pass dead-pane teardown before snapshotting.

        tmux tears a remain-on-exit pane down in two passes (server-fn.c,
        verified on 3.3a and 3.5a): the pty-EOF callback already closes the
        fd, so list-panes reports pane_dead=1, but that pass early-returns
        without drawing the "Pane is dead" banner whenever the child's
        SIGCHLD has not been processed yet; the SIGCHLD pass then rewrites
        the grid one linefeed plus the banner later. Under CPU contention
        the passes land blocks apart, so a pane can observe as Exited (that
        is exactly what sessions.inspect keys on) while its capture still
        changes underneath the snapshot. Wait until the pinned default
        banner (the fixtures start tmux with -f /dev/null) is rendered and
        two consecutive captures agree; the sleep lives inside this retry
        loop and the whole wait stays bounded by until()'s timeout."""
        last = object()

        def settled():
            nonlocal last
            current = sessions.tmux("capture-pane", "-p", "-S", "-", "-t", pane)
            stable = current == last and "Pane is dead" in current
            last = current
            if not stable:
                time.sleep(.05)
            return stable

        self.until(settled, "dead pane banner rendered and capture settles")

    def native_snapshot(self):
        # Stable identity/state fields for owned and unrelated sessions; exclude frontend.
        fields = ("#{session_id}\t#{session_name}\t#{window_id}\t#{pane_id}\t#{pane_pid}"
                  "\t#{pane_dead}\t#{pane_start_command}\t#{@gmap-root}\t#{@gmap-work}"
                  "\t#{@gmap-harness}\t#{@gmap-workspace}\t#{@gmap-ready}")
        rows = sessions.tmux("list-panes", "-a", "-F", fields).splitlines()
        rows = sorted(row for row in rows if row.split("\t")[1] != self.frontend)
        # Blank lines dropped: a dead pane's capture gains a blank line
        # before "Pane is dead" at times, with no change to its content.
        history = {row.split("\t")[3]: [line for line in sessions.tmux(
                    "capture-pane", "-p", "-S", "-", "-t", row.split("\t")[3]
                    ).splitlines() if line.strip()] for row in rows}
        processes = {}
        for row in rows:
            pid = row.split("\t")[4]
            proc = Path("/proc") / pid / "stat"
            # Exited processes stay absent; live PID/start time prove no replacement.
            fields = proc.read_text().rsplit(")", 1)[1].split() if proc.exists() else None
            processes[pid] = fields[19] if fields else None
        return dict(rows=rows, history=history, processes=processes,
                    launches=(self.root / "native.jsonl").read_bytes())

    def assert_preserved(self, before):
        self.assertEqual(self.native_snapshot(), before)
        self.assertEqual({str(p): p.read_bytes() for p in self.root.glob("*/.gmap.yaml")},
                         self.mappings)

    def test_j3_exited_hide_and_picker_readd_preserve_native_and_every_other_field(self):
        self.start_target(exited=True)
        original = self.durable()
        pid, fd = self.pty()
        text = self.view((self.title,), ("Current B",))
        self.assertTrue(any(self.title in line and "■" in line for line in text.splitlines()))
        before = self.native_snapshot()
        os.write(fd, b"h")
        self.view(("No active work. a: show / open",), (self.title,))
        expected = copy.deepcopy(original)
        expected["records"][0]["labels"].remove("gmap:show")
        self.until(lambda: self.durable() == expected, "hide write durable")
        self.assertEqual(self.durable(), expected)
        self.assertEqual(self.writes(), [self.write("--remove-label")])
        self.assert_preserved(before)
        os.write(fd, b"a")
        self.view(("Current B",), (self.title,), mode="show")
        os.write(fd, b"aa")  # all -> open -> active
        self.view(("No active work. a: show / open",), (self.title,))
        os.write(fd, b"n")
        self.frame("New: topic")
        os.write(fd, b"\r")
        self.frame("New: record")
        # h and a are ordinary filter text inside the modal, never global actions.
        os.write(fd, self.title.encode())
        self.frame("New: record " + self.title, (self.target + " " + self.title,))
        self.assertEqual(self.writes(), [self.write("--remove-label")])
        os.write(fd, b"\r")
        self.frame("New: harness", (self.target + " " + self.title,))
        self.assertEqual(self.durable(), expected)
        os.write(fd, b"c")
        self.view((self.title,), ("Current B",))
        expected["records"][0]["labels"].append("gmap:show")
        self.until(lambda: self.durable() == expected, "add-label write durable")
        self.assertEqual(self.durable(), expected)
        self.assertEqual(self.writes(), [self.write("--remove-label"), self.write("--add-label")])
        self.assert_preserved(before)
        self.quit(pid, fd)

    def test_j4_alive_refuses_with_message_without_tracker_or_native_mutation(self):
        work = self.start_target()
        original = self.durable()
        pid, fd = self.pty()
        text = self.view((self.title,))
        self.assertTrue(any(self.title in line and "▶" in line for line in text.splitlines()))
        before = self.native_snapshot()
        os.write(fd, b"h")
        def refused():
            text = self.screen()
            return text if any("hide" in line.lower() and "alive" in line.lower()
                               and ("cannot" in line.lower() or "refus" in line.lower())
                               for line in text.splitlines()) else None
        self.until(refused, "meaningful Alive refusal")
        self.view((self.title,))
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.durable(), original)
        self.assert_preserved(before)
        os.kill(int(work["pid"]), 0)
        sessions.tmux("send-keys", "-t", work["pane"], "after-refusal", "Enter")
        self.wait_output(work, "USER:after-refusal")
        self.quit(pid, fd)

    def test_failed_hide_external_write_keeps_row_fields_native_and_reports_error(self):
        self.start_target(exited=True)
        self.data["fail_update"] = True
        self.save()
        original = self.durable()
        pid, fd = self.pty()
        self.view((self.title,))
        before = self.native_snapshot()
        os.write(fd, b"h")
        self.view((self.title, "hide boundary denied write"))
        self.assertEqual(self.writes(), [self.write("--remove-label")])
        self.assertEqual(self.durable(), original)
        self.assert_preserved(before)
        os.write(fd, b"r")
        self.view((self.title,))
        self.assertEqual(self.writes(), [self.write("--remove-label")])
        self.assertEqual(self.durable(), original)
        self.assert_preserved(before)
        self.quit(pid, fd)
