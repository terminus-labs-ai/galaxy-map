"""Darwin close sweep and relaunch residual sweep (gmap-55, FR 4-7, FR 10).

Boundaries substituted: the platform (GMAP_PLATFORM=darwin), ps (a fixture
that prints the rows a test writes and fails on request), the tracker (fixture
`bd`), the native harness (fixture `claude`) and tmux (a private socket
server).  subprocess.run and os.kill are wrapped, never replaced, so one event
log orders the ps reads, tmux commands and signals.  The only processes ever
signalled are the test's own `sleep` children, which die on SIGTERM; a
survivor is simulated by os.kill refusing it with EPERM.  The FR 10 rows use
the real macOS ps and run only when sys.platform == "darwin"."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import Fixture
from gmap import sessions, sidebar

FAKE_PS = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'spec = json.loads(Path(os.environ["GMAP_PS_SPEC"]).read_text())\n'
    'if spec.get("fail"):\n'
    '    print("ps: fixture failure", file=sys.stderr)\n'
    "    sys.exit(1)\n"
    'for row in spec["axe" if "-axE" in sys.argv else "axo"]:\n'
    '    print(" ".join(str(part) for part in row))\n'
)

README = Path(__file__).resolve().parents[2] / "README.md"


_kill = os.kill  # the real one, so liveness checks stay out of the event log


def exists(pid):
    try:
        _kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


class DarwinSweep(Fixture):
    def setUp(self):
        super().setUp()
        self._run = subprocess.run
        self.events, self.refuse, self.gone, self.watch = [], set(), set(), set()
        self.spec = Path(self.temp.name) / "ps.json"
        os.environ["GMAP_PS_SPEC"] = str(self.spec)
        self.executable("ps", FAKE_PS)
        self.ps()
        os.environ["GMAP_PLATFORM"] = "darwin"
        self.addCleanup(os.environ.pop, "GMAP_PLATFORM", None)

    # Helpers -------------------------------------------------------------
    def ps(self, axo=(), axe=(), fail=False):
        self.spec.write_text(json.dumps(dict(axo=list(axo), axe=list(axe), fail=fail)))

    def name(self):
        return sessions.identity(self.root, "work-a")

    def marker(self, pid):
        return [pid, "sleep 60 HOME=/x GMAP_SESSION=" + self.name()]

    def spawn(self):
        """A fixture child that dies on SIGTERM, reaped as soon as it exits."""
        proc = subprocess.Popen(["sleep", "60"])
        threading.Thread(target=proc.wait, daemon=True).start()
        self.addCleanup(self.reap, proc)
        return proc.pid

    def reap(self, proc):
        if proc.returncode is None:
            try:
                _kill(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait(timeout=5)

    def spy(self, *args, **kwargs):
        command = args[0] if args else kwargs["args"]
        argv = [str(part) for part in command]
        self.events.append(["run", *argv])
        if "new-session" in argv:
            self.events.append(["alive", *sorted(pid for pid in self.watch if exists(pid))])
        return self._run(*args, **kwargs)

    def kill(self, pid, sig):
        self.events.append(["kill", pid, sig])
        if pid in self.refuse:
            raise PermissionError(1, "Operation not permitted")
        if pid in self.gone:
            raise ProcessLookupError(3, "No such process")
        return _kill(pid, sig)

    def observed(self):
        return patch("subprocess.run", side_effect=self.spy), patch("os.kill", side_effect=self.kill)

    def start(self):
        folder = dict(path=self.root / "a", name="a", label="project:a")
        run, kill = self.observed()
        with run, kill:
            return sessions.start(self.root, self.records[0], folder, "claude")

    def live_session(self):
        session = sessions.start(self.root, self.records[0],
                                 dict(path=self.root / "a", name="a", label="project:a"), "claude")
        self.wait_output(session, "NATIVE")
        self.assertEqual(session["state"], "Alive")
        return session

    def close(self):
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        self.events.clear()
        run, kill = self.observed()
        with run, kill:
            bar.select(0)
            bar.ask_close()
            bar.close()
        return bar

    def index(self, *needle):
        return next(i for i, event in enumerate(self.events)
                    if event[0] == "run" and all(part in event for part in needle))

    def runs(self, *needle):
        return [e for e in self.events if e[0] == "run" and all(part in e for part in needle)]

    def signalled(self):
        return {event[1] for event in self.events if event[0] == "kill" and event[2] != 0}

    def gone_session(self):
        self.assertEqual([row for row in sessions.list_panes() if row[1] == self.name()], [])

    def close_with_two_candidates(self):
        session = self.live_session()
        pane_pid = int(session["pid"])
        c, d = self.spawn(), self.spawn()
        self.ps(axo=[[c, pane_pid], [d, 1]], axe=[self.marker(d)])
        return c, d

    # AC3 -----------------------------------------------------------------
    def test_close_reads_before_kill_and_sweeps_both(self):  # AC3-r1
        c, d = self.close_with_two_candidates()
        bar = self.close()
        kill_session = self.index("kill-session")
        self.assertLess(self.index("ps", "-axo"), kill_session)
        self.assertLess(self.index("ps", "-axE"), kill_session)
        first_term = next(i for i, e in enumerate(self.events)
                          if e[0] == "kill" and e[2] == signal.SIGTERM)
        self.assertGreater(first_term, kill_session)
        self.assertEqual(self.signalled(), {c, d})
        self.assertFalse(exists(c))
        self.assertFalse(exists(d))
        self.gone_session()
        self.assertEqual(bar.message, "Closed session for work-a; swept 2 processes")

    def test_close_reports_survivor(self):  # AC3-r2
        c, d = self.close_with_two_candidates()
        self.refuse.add(d)
        bar = self.close()
        self.assertFalse(exists(c))
        self.assertTrue(exists(d))
        self.gone_session()
        self.assertEqual(bar.message, f"Closed session for work-a; 1 owned processes still running: {d}")

    def test_close_reports_failed_ps_and_signals_nothing(self):  # AC3-r3
        c, d = self.close_with_two_candidates()
        self.ps(fail=True)
        bar = self.close()
        self.gone_session()
        self.assertTrue(bar.message.startswith("Closed session for work-a; sweep failed: ps: "),
                        bar.message)
        self.assertEqual(self.signalled() & {c, d}, set())
        self.assertTrue(exists(c) and exists(d))

    def test_close_with_no_candidates_has_plain_message(self):  # AC3-r4
        self.live_session()
        bar = self.close()
        self.gone_session()
        self.assertEqual(bar.message, "Closed session for work-a")

    def test_close_never_signals_gmap_itself(self):  # AC3-r5
        self.live_session()
        d = self.spawn()
        self.ps(axe=[self.marker(os.getpid()), self.marker(d)])
        bar = self.close()
        self.assertNotIn(os.getpid(), self.signalled())
        self.assertEqual(self.signalled(), {d})
        self.assertEqual(bar.message, "Closed session for work-a; swept 1 processes")

    def test_close_counts_vanished_candidate_as_swept(self):  # AC3-r6
        session = self.live_session()
        c = self.spawn()
        self.ps(axo=[[c, int(session["pid"])]])
        self.gone.add(c)
        bar = self.close()
        self.assertEqual(bar.message, "Closed session for work-a; swept 1 processes")

    def test_close_kill_failure_propagates_and_sweeps_nothing(self):  # AC3, FR 5 kill failure
        c, d = self.close_with_two_candidates()
        tmux = sessions.tmux

        def failing(*args):
            if "kill-session" in args:
                raise ValueError("tmux: fixture kill failure")
            return tmux(*args)

        with patch("gmap.sessions.tmux", side_effect=failing):
            bar = self.close()
        self.assertEqual(bar.message, "Close failed for work-a: tmux: fixture kill failure")
        self.assertEqual(self.signalled() & {c, d}, set())

    def test_readme_documents_platform_binary_gap(self):  # AC3-r7
        passages = README.read_text().split("\n\n")
        self.assertEqual(len([p for p in passages
                              if "ps -E" in p and "Apple platform binaries" in p]), 1)

    # AC4 -----------------------------------------------------------------
    def test_launch_sweeps_marked_leftover_before_new_session(self):  # AC4-r1
        leftover = self.spawn()
        self.watch = {leftover}
        self.ps(axe=[self.marker(leftover)])
        session = self.start()
        new_session = self.index("new-session")
        self.assertLess(self.index("ps", "-axE"), new_session)
        self.assertEqual(self.events[new_session + 1], ["alive"])  # L gone at new-session
        self.assertEqual(self.signalled(), {leftover})
        self.assertEqual(session["state"], "Alive")
        self.assertEqual([row[0] for row in sessions.list_panes() if row[1] == self.name()],
                         [session["pane"]])

    def test_launch_fails_when_leftover_survives(self):  # AC4-r2
        leftover = self.spawn()
        self.watch = {leftover}
        self.refuse.add(leftover)
        self.ps(axe=[self.marker(leftover)])
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertEqual(str(caught.exception),
                         f"launch: owned processes still running: {leftover}")
        self.assertEqual(self.runs("new-session"), [])
        self.gone_session()

    def test_launch_with_nothing_marked_reads_marker_only(self):  # AC4-r3
        session = self.start()
        self.assertEqual(len(self.runs("ps", "-axE")), 1)
        self.assertEqual(self.runs("ps", "-axo"), [])
        self.assertEqual(self.signalled(), set())
        self.assertEqual(session["state"], "Alive")


DETACHED = """import os, sys, time
from pathlib import Path
if os.fork() == 0:
    os.setsid()
    Path(sys.argv[1]).write_text(str(os.getpid()))
    time.sleep(60)
"""

PARENT = """import subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(60)
"""


@unittest.skipUnless(sys.platform == "darwin", "needs the real macOS ps")
class RealPs(unittest.TestCase):
    """FR 10: the real `ps` reads find the test's own fixture children.  The
    child is Python (sys.executable), not an Apple platform binary such as
    /bin/sleep, whose environment ps -E hides."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gmap-ps-")
        self.addCleanup(temp.cleanup)
        self.pid_file = Path(temp.name) / "pid"

    def read_pid(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if self.pid_file.exists() and self.pid_file.read_text():
                return int(self.pid_file.read_text())
            time.sleep(0.05)
        self.fail("fixture child never wrote its PID")

    def stop(self, pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_marked_finds_setsid_detached_child_of_exited_parent(self):  # FR10-r1
        unique = f"gmap-test-{os.getpid()}-{time.monotonic_ns()}"
        subprocess.run([sys.executable, "-c", DETACHED, str(self.pid_file)],
                       env=dict(os.environ, GMAP_SESSION=unique), check=True, timeout=10)
        child = self.read_pid()
        self.addCleanup(self.stop, child)
        deadline = time.monotonic() + 3
        while child not in sessions.marked(unique) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertIn(child, sessions.marked(unique))

    def test_descendants_finds_live_grandchild(self):  # FR10-r2
        parent = subprocess.Popen([sys.executable, "-c", PARENT, str(self.pid_file)])
        self.addCleanup(parent.wait, 5)
        self.addCleanup(parent.kill)
        grandchild = self.read_pid()
        self.addCleanup(self.stop, grandchild)
        self.assertIn(grandchild, sessions.descendants(parent.pid))
