"""J6: installed gmap reconciles an externally killed session within the configured cadence.

Follows tests/e2e/test_hide_row.py's accepted pattern: the forkpty child execs
the INSTALLED gmap, which creates the tmux frontend session and drives the
sidebar pane itself.  Private socket, deterministic `bd` and `claude` subs;
helpers are duplicated on purpose (the pattern's live in its test class).
The unit layer owns U5 (ownership matrix, full-tuple parity, fixed batched
call count); this file owns the real-entrypoint journey: a session killed
OUTSIDE gmap flips state and row order on the sidebar with no keypress inside
the configured contract, while unrelated native state and mappings stay untouched.
"""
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
from gmap import sessions, sidebar


# Minimal tracker substitute: the shared fixture `bd`'s sort/update
# machinery is irrelevant to J6 and its --sort handler crashes on
# records without updated_at, so this file substitutes its own (as
# the pattern does).  The bead track polls `selected` (list + wisp
# list); every call is logged with its cwd.
TRACKER = r'''import json, pathlib, sys
root = pathlib.Path.cwd()
argv = sys.argv[1:]
with (root / "calls.jsonl").open("a") as log:
    log.write(json.dumps(dict(argv=argv, cwd=str(root))) + "\n")
records = json.loads((root / "data.json").read_text())["records"]
if "context" in argv:
    print(json.dumps(dict(beads_dir=str(root / ".beads"), is_redirected=False)))
elif "wisp" in argv:
    print(json.dumps(dict(wisps=[])))
elif "list" in argv:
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

NATIVE = r'''import sys
print("NATIVE READY", flush=True)
for line in sys.stdin:
    print("USER:" + line.strip(), flush=True)
    if line.strip() == "quit": break
'''


class AgentRefreshJourneys(Fixture):
    # J6 contract: the configured cadence; DEADLINE adds tolerance for one
    # loop iteration plus render latency. The asserted quantity is the
    # MEASURED observation time, which must stay inside the contract
    # (cadence + 4 s bound; cadence + 6 s poll ceiling).
    RECONCILE = sidebar.reconcile_seconds()
    DEADLINE = RECONCILE + 6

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
        # Sort is (tier, -updated_at, id) (FR 8).  Frozen tests fix the tier
        # classes (test_row_format.py::test_tier_classes_and_order: tier 1
        # Unknown/Exited, tier 2 Alive) and -updated_at within a tier; the one
        # frozen flip (test_launch_reorders_by_alive_tier: promotion INTO the
        # Alive tier draws ABOVE the tier-3 row) settles the direction — up.
        # Fixture: kill-target NEWER, so while both are Alive (same tier) it
        # leads; after the kill it stays on top as the lone tier-1 row with
        # glyph ▶ -> ■ while the survivor keeps ▶ — only a re-run of the
        # batched read produces that pair.  Order and glyphs: SAME frame.
        self.killed, self.survivor = "work-a.exit-first", "work-b.survivor"
        self.data["records"] = [
            dict(id=self.killed, title="Reconcile exit", status="open",
                 updated_at="2026-10-08", labels=["gmap:show", "project:a"]),
            dict(id=self.survivor, title="Reconcile survivor", status="open",
                 updated_at="2026-10-01", labels=["gmap:show", "project:b"])]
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
        # The pattern's launch verbatim: exec the installed gmap in the PTY;
        # gmap creates the frontend session and sidebar pane itself.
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
        # capture-pane pads blank history rows above the frame; the sidebar's
        # own frame starts at its title row.
        screen = sessions.tmux("capture-pane", "-p", "-t", panes[0])
        return screen.lstrip("\n")

    def frame(self, heading, present=(), absent=(), mode=None):
        def ready():
            text = self.screen()
            if not text.startswith(heading):
                return None
            # The mode lives in the header line; wait for the redraw that
            # applies it rather than asserting after the frame is captured.
            if mode is not None and mode not in text.splitlines()[0]:
                return None
            if not all(s in text for s in present):
                return None
            if any(s in text for s in absent):
                return None
            return text
        return self.until(ready,
                          f"{heading} mode={mode}: present={present}, absent={absent}")

    def view(self, present=(), absent=(), mode="active"):
        return self.frame("Galaxy Map", present, absent, mode=mode)

    def rows(self):
        """({work: (line index, text)}, draw order) for the two journey rows."""
        text = self.screen()
        found = {}
        for index, line in enumerate(text.splitlines()):
            for work in (self.killed, self.survivor):
                if work in line and work not in found:
                    found[work] = (index, line)
        if len(found) != 2:
            raise ValueError("both rows not rendered")
        order = sorted(found, key=lambda work: found[work][0])
        return found, order

    def quit(self, pid, fd):
        os.write(fd, b"q")
        def done():
            child, status = os.waitpid(pid, os.WNOHANG)
            return [os.waitstatus_to_exitcode(status)] if child else None
        self.assertEqual(self.until(done, "installed gmap exits"), [0])

    def start(self, work):
        self.cli("start", work, "--harness", "claude")
        self.wait_output(sessions.inspect(self.root, work), "NATIVE READY")

    def native_snapshot(self, skip_work=None):
        # Stable identity/state fields for all panes on the private socket;
        # frontend always excluded; skip_work also drops that work's pane row
        # (its @gmap-work option), history and /proc entry.
        fields = ("#{session_id}\t#{session_name}\t#{window_id}\t#{pane_id}\t#{pane_pid}"
                  "\t#{pane_dead}\t#{pane_start_command}\t#{@gmap-root}\t#{@gmap-work}"
                  "\t#{@gmap-harness}\t#{@gmap-workspace}\t#{@gmap-ready}")
        rows = sessions.tmux("list-panes", "-a", "-F", fields).splitlines()
        # The 12-field guard skips any non-matching line tmux --all echoes.
        rows = sorted(row for row in rows if len(row.split("\t")) == 12
                      and row.split("\t")[1] != self.frontend
                      and (skip_work is None or row.split("\t")[8] != '"%s"' % skip_work))
        history = {row.split("\t")[3]: sessions.tmux("capture-pane", "-p", "-S", "-",
                    "-t", row.split("\t")[3]) for row in rows}
        processes = {}
        for row in rows:
            pid = row.split("\t")[4]
            proc = Path("/proc") / pid / "stat"
            # Exited processes stay absent; live PID/start time prove no replacement.
            fields = proc.read_text().rsplit(")", 1)[1].split() if proc.exists() else None
            processes[pid] = fields[19] if fields else None
        return dict(rows=rows, history=history, processes=processes)

    def test_j6_external_kill_updates_state_and_sort_within_30s_without_keypress(self):
        self.start(self.killed)
        self.start(self.survivor)
        # Externally sent history: pane contents the reconciliation must not alter.
        for work in (self.killed, self.survivor):
            pane = sessions.inspect(self.root, work)["pane"]
            sessions.tmux("send-keys", "-t", pane, "history-sentinel", "Enter")
            self.wait_output(sessions.inspect(self.root, work), "USER:history-sentinel")
        pid, fd = self.pty()
        # Both rows render Alive: same tier; the kill-target is newer, so it
        # draws on top, the survivor below.
        self.view((self.killed, self.survivor))
        found, order = self.rows()
        self.assertEqual(order, [self.killed, self.survivor])
        self.assertIn("▶", found[self.killed][1])
        self.assertIn("▶", found[self.survivor][1])
        # Pre-kill snapshot EXCLUDING the to-be-killed work's own pane (the
        # SAME exclusion applies post-kill): that pane's death is the event
        # under test — its retention is proved separately by the "Exited"
        # check above — and the snapshot pins everything else.
        snapshot = self.native_snapshot(skip_work=self.killed)
        # Kill from OUTSIDE gmap: the native substitute is asked to exit over
        # the private socket (no PTY input to gmap).  tmux retains the dead
        # pane (remain-on-exit), so the row must flip Alive -> Exited;
        # `kill-session` would erase the pane ("Not started"), unobservable.
        victim = sessions.inspect(self.root, self.killed)["pane"]
        sessions.tmux("send-keys", "-t", victim, "quit", "Enter")
        self.until(lambda: sessions.inspect(self.root, self.killed)["state"] == "Exited",
                   "native exits with pane retained")
        self.assertTrue(sessions.inspect(self.root, self.survivor), "survivor untouched")
        observed = time.monotonic()

        def reconciled():
            # Killed row alone carrying the Exited glyph while the survivor
            # still shows Alive exists only after the batched read re-ran.
            found, order = self.rows()
            if "■" in found[self.killed][1] and "▶" in found[self.survivor][1]:
                return found, order
            return None
        self.until(reconciled, "external kill reflected without keypress",
                   timeout=self.DEADLINE)
        elapsed = time.monotonic() - observed
        self.assertLess(elapsed, self.RECONCILE + 4,
                        f"reconciliation took {elapsed:.1f}s, outside the configured contract")
        print(f"[j6] reconciliation observed {elapsed:.1f}s after external kill",
              flush=True)
        # State AND sort on the reconciled frame (same capture the timing
        # measured): killed row Exited with no Alive glyph, survivor Alive,
        # tier-1 Exited above tier-2 Alive (FR 8; its newer updated_at made
        # it lead while Alive, it now leads by tier).
        found, order = self.rows()
        self.assertEqual(order, [self.killed, self.survivor])
        self.assertIn("■", found[self.killed][1])
        self.assertNotIn("▶", found[self.killed][1])
        self.assertIn("▶", found[self.survivor][1])
        # Unrelated native state preserved under the SAME exclusion: survivor
        # pane identity/history/PID, unrelated session, sidebar's own panes —
        # byte-identical — plus every mapping file.
        self.assertEqual(self.native_snapshot(skip_work=self.killed), snapshot)
        self.assertEqual({str(p): p.read_bytes() for p in self.root.glob("*/.gmap.yaml")},
                         self.mappings)
        # Responsive entrypoint after the automatic update: the input loop
        # answers a toggle and 'q' quits the installed entrypoint cleanly.
        # This 'a' is the first PTY write since launch — nothing was keyed for
        # the reconciliation above.
        os.write(fd, b"a")
        self.view(mode="show")
        self.quit(pid, fd)


if __name__ == "__main__":
    import unittest
    unittest.main()
