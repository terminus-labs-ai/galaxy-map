"""gmap-152 (AC17, AC18, AC19): a launch whose respawn-pane hits tmux's fork
failure retries within a bound, and a finally-failed launch cleans up the
half-launched owned session and surfaces the underlying tmux error instead of
the uncertain-launch guard.

The observed failure (spec Amendment 3): on a private macOS tmux socket the
launch sequence (new-session placeholder, tag options, remain-on-exit,
respawn-pane -k) failed 4/20 with `respawn pane failed: fork failed: Device
not configured` (ENXIO).  launch() handled nothing, so the owned session kept
empty pane_pid, pane_dead=0 and @gmap-ready=unknown — inspect() read Unknown
and every retry stopped at the uncertain-launch guard.  Amendment 3 fixes the
mechanism, platform-neutrally in the launch path: pause briefly (within the
observed-effective 0.05–2 s window) before the respawn step, retry
respawn-pane at most twice on the fork failure, and on final failure kill the
half-launched owned session and raise the underlying tmux error.

Case rows (transcribed from the bead's case table; all unit layer):

  r1 (AC17)  darwin-pinned launch on a private socket; the deterministic
             substitute makes the first respawn-pane fail with the fork
             failure and the second attempt succeed: launch returns success,
             the pane runs the harness, no state read is Unknown, no leftover
             owned session.
  r2 (AC17)  darwin-pinned launch; every respawn attempt fails (bounded
             retries exhausted): launch reports failure, the half-launched
             owned session is cleaned up (no owned session left that reads
             Unknown), and a following launch is not blocked by the
             uncertain-launch guard.
  r3 (AC18)  the same exhausted-failure input through the launch-failure
             reporting paths: the reported error carries the underlying tmux
             fork-failure message, not only the guard text.
  r4 (AC19)  all of the above run over a private tmux socket with the
             deterministic respawn-failure substitute, on Linux
             (GMAP_PLATFORM=darwin pins behavior only, per AGENTS.md): the
             named file passing under the documented suite command is this
             row's evidence.

The pause's exact length, the retry pacing, helper shape and private
attributes are never pinned; only the bound the Mechanism names (at most two
retries) and the ordering the rows name.  No test waits for a mechanism that
does not exist yet: against the unmodified implementation the scripted
failing respawn returns at once and the reserved pane keeps its sleep
placeholder, so the bounded harness wait (SPAWN_TIMEOUT) reports the miss —
every test completes in bounded time red, green, or anywhere between.

Boundaries substituted: the platform (GMAP_PLATFORM=darwin pins behavior on
Linux), the native harness (a fixture executable printing NATIVE that fails
its own first GMAP_HARNESS_FAIL spawns — the deterministic respawn-failure
substitute, scripted per launch via a counter file a test arms through the
real boundary below), the tracker (the fixture `bd`), the darwin sweep's `ps`
(a fixture answering an empty spec) and, at the subprocess boundary, a spy
that keeps every tmux argv under observation and raises the scripted fork
failure on the first N respawn-pane -k attempts of each scripted pane (what
tmux's exit 1 raises there, its stderr carrying the observed message, since a
real tmux 3.x prints exactly that text and sessions.tmux reads the captured
stream; "all" never ends the sequence).  Between scripted attempts the real
tmux server, real ownership checks and real respawn semantics run, and the
pane script is keyed to the pane the failed attempt reserved — the pane the
retry reuses.  The
shared Fixture's real-socket teardown is the only guarantee no session
survives a test, so no path here bypasses it.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402

FORK = "respawn pane failed: fork failed: Device not configured"
GUARD = "uncertain launch"
# Seconds.  SOCKET_TIMEOUT mirrors the 10 s every production tmux call
# carries; SPAWN_TIMEOUT bounds the waits for the respawned harness's banner,
# which against the unimplemented launch can never arrive (the pane keeps its
# sleep placeholder) — it bounds the failure, it never rescues a hang.
SOCKET_TIMEOUT = 10
SPAWN_TIMEOUT = 4


class ForkedRespawn(subprocess.CalledProcessError):
    """The error a scripted failing respawn-pane raises at the process
    boundary: the class a real `respawn-pane` exit 1 raises, its captured
    stderr (the stream sessions.tmux reads, check=True) carrying the
    observed fork-failure text.  str() carries the text too — a faithful
    stand-in for the stderr a real tmux prints into the operator's terminal,
    which the 3.12 CalledProcessError formatting folds into str — so a
    message assertion can only pass when the implementation surfaces the
    tmux failure (AC18), never when it reports the argv alone.
    Any OTHER failed call — a cleanup kill, a state read — raises the plain
    CalledProcessError, argv message only: the fork text cannot leak."""

    def __str__(self):
        return f"{super().__str__()}: {FORK}"

# The harness the respawned pane runs.  Like the shared fixture harness it
# prints NATIVE and feeds stdin; additionally it is the deterministic
# respawn-failure substitute: while GMAP_HARNESS_FAIL names a counter file
# holding N > 0, the harness decrements it and exits 1 printing the fork
# failure — exactly the command a respawning tmux runs and what tmux reports
# as `respawn pane failed: <its output>` — so the first N respawns of a
# pane fail and the rest succeed, with no clock or race in the script.
HARNESS = (
    "import os, sys\n"
    'print("NATIVE", os.getcwd(), repr(sys.argv[1:]), flush=True)\n'
    "for line in sys.stdin:\n"
    '    print("USER:" + line.strip(), flush=True)\n'
)


class RespawnFailure(Fixture):
    """Shared setup: private socket (the Fixture's GMAP_TMUX_SOCKET),
    GMAP_PLATFORM=darwin pinning behavior only (the suite runs on Linux,
    AC19), the fixture harness, and the boundary spy that scripts the fork
    failure.  SPAWN_FAILURES scripts the class's launches — int (the first
    N respawn attempts of each launched pane fail) or "all" (the sequence
    never ends while armed); a test may script per call via
    self.launch(fails=...).

    Each test's class script arms every launch it starts, so an
    implementation that looped start() itself instead of respawning inside
    one launch still meets the fork failure (the r2/r3 tests launch more
    than once)."""

    SPAWN_FAILURES = None  # int or "all" or None; per class and per test.

    def setUp(self):
        # The real tmux binary is resolved while the ambient PATH still
        # holds it: the spy forwards real calls by absolute path.
        real = shutil.which("tmux")
        if real is None:
            self.skipTest("tmux is not on PATH")
        self.real_tmux = str(Path(real).resolve())
        super().setUp()
        # The shared Fixture's teardown runs the REAL subprocess.run with a
        # bare "tmux" argv after its own cleanups and after Fixture.restore
        # replaces the environment; keep tmux resolvable at teardown by
        # linking it into this test's fixture bin (whose directory the
        # restored PATH always holds).
        link = self.bin / "tmux"
        if not link.exists():
            link.symlink_to(Path(self.real_tmux))
        self._run = subprocess.run
        self.argv = []  # Every observed subprocess.run argv, in order.
        self.lock = threading.Lock()
        self.mode = None  # Current script: int, "all", or None (disarmed).
        self.active = None  # The running launch's script dir.
        self.inactive = None  # The next launch's, armed by launch().
        self.reserved_pane = None  # The running launch's reserved pane id.
        # The plain harness (the shared fixture's behavior); the pane script
        # lives in the spy, not in the harness, so the scripted attempt and
        # the real respawn semantics stay separately observable.
        harness = self.bin / "claude"
        harness.write_text("#!" + sys.executable + "\n" + HARNESS)
        harness.chmod(0o700)
        # The darwin launch's pre-reserve sweep reads ps (sessions.marked): a
        # fixture ps whose spec holds no rows, so launch always finds no
        # survivor (the substitute the darwin suites use).  This class's PATH
        # holds it, so the bare name resolves to the substitute.
        self.ps_spec = Path(self.temp.name) / "ps.json"
        self.ps_spec.write_text(json.dumps({"axe": [], "axo": []}))
        self.executable("ps", (
            "import json, os, sys\n"
            "from pathlib import Path\n"
            'spec = json.loads(Path(os.environ["GMAP_PS_SPEC"]).read_text())\n'
            'for row in spec["axe" if "-axE" in sys.argv else "axo"]:\n'
            '    print(" ".join(str(part) for part in row))\n'
            "sys.exit(0)\n"
        ))
        os.environ.update(GMAP_PS_SPEC=str(self.ps_spec), GMAP_PLATFORM="darwin")
        # PATH holds this fixture's bin (tmux link, bd, claude, ps) plus
        # sleep only: no systemd-run, honoring the darwin branch for free.
        # Fixture.restore puts the old environment back.
        tools = Path(self.temp.name) / "tools"
        tools.mkdir()
        (tools / "sleep").symlink_to(Path(shutil.which("sleep")).resolve())
        os.environ["PATH"] = str(self.bin) + ":" + str(tools)

    # The substitute --------------------------------------------------------
    def spy(self, *args, **kwargs):
        command = args[0] if args else kwargs["args"]
        argv = [str(part) for part in command]
        # A fresh launch (its first observed call) activates its script;
        # a finished launch's script is gone for good, so only the launch
        # armed for a pane can script that pane's attempts.
        fresh = self.inactive is not None
        forked = False
        with self.lock:
            self.argv.append(argv)
            if fresh:
                self.active, self.inactive = self.inactive, None
            if "respawn-pane" in argv and "-k" in argv:
                # A launch respawn-pane (the sidebar's viewer respawn passes
                # no -k).  Pane script: while this pane's counter file holds
                # N > 0, the attempt fails and the counter drops — the first
                # N respawn attempts of the pane tmux reserved hit the fork
                # failure, the rest run for real.  "all": never ends.
                pane = self.attempted_pane(argv)
                path = self.pane_file(pane)
                if path is not None and path.exists():
                    left = path.read_text()
                    if left == "all" or int(left) > 0:
                        if left != "all":
                            path.write_text(str(int(left) - 1))
                        forked = True
        if forked:
            raise ForkedRespawn(1, argv, stderr=FORK.encode())
        # Every call carries a terminal timeout: nothing here can block
        # forever, even against a future implementation.
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = SOCKET_TIMEOUT
        # The spy answers the call itself — the real tmux binary for every
        # operation and every scripted-past respawn attempt.
        if Path(argv[0]).name == "tmux":
            kwargs["executable"] = self.real_tmux
        return self._run(*args, **kwargs)

    def attempted_pane(self, argv):
        """The pane a launch respawn-pane -k targets: the -t argument when
        it is a pane id; otherwise the pane this root/work launch reserved
        (the darwin wrapper's GMAP_SESSION=<identity> marks it, and the
        reserve is armed under its returned id, decoded or not)."""
        target = argv[argv.index("-t") + 1] if "-t" in argv else None
        if target and target.startswith("%"):
            return target
        if any(part.startswith("GMAP_SESSION=") for part in argv):
            return self.reserved_pane
        return target

    def pane_file(self, pane):
        """The script file for a pane id (tmux ids are %N) in the running
        launch's script dir, or None when no script is armed."""
        if not pane or self.active is None:
            return None
        path = self.active / pane.replace("%", "p")
        return path if path.exists() else None

    # Scripting and observation ----------------------------------------------
    def launch(self, work_id="work-a", warmup=False, fails=None):
        """One scripted launch: `fails` (int, or "all" for a sequence that
        never ends) arms the pane this launch reserves to fail its first
        that many respawn attempts; None falls back to the class script
        SPAWN_FAILURES (None: unscripted).  Only the pane this launch
        reserves is armed — the sidebar's own viewer respawn is never
        armed and so never scripted."""
        if fails is None:
            fails = self.SPAWN_FAILURES
        self.mode = None if fails == 0 else fails
        # One script dir per launch, activated by the launch's first
        # observed call (in the spy): a pane armed for one launch can never
        # script another's respawns.
        self.reserved_pane = None
        self.inactive = None
        if self.mode is not None:
            self.launch_number = getattr(self, "launch_number", 0) + 1
            self.inactive = (
                Path(self.temp.name) / ("pane-script-" + str(self.launch_number))
            )
            self.inactive.mkdir()
        record = next(r for r in self.records if r["id"] == work_id)
        folder = dict(path=self.root / "a", name="a", label="project:a")

        def arm_spy(*args, **kwargs):
            result = self.spy(*args, **kwargs)
            argv = [str(part) for part in (args[0] if args else kwargs.get("args", []))]
            if "new-session" in argv:
                # The reserve returned its pane id (launch passes -P -F
                # #{pane_id}); arm it for the scripted failures.
                pane = result.stdout if hasattr(result, "stdout") else result
                if isinstance(pane, bytes):
                    pane = pane.decode()
                if isinstance(pane, (str, bytes)) and self.mode is not None:
                    text = pane.decode(errors="replace") if isinstance(pane, bytes) else pane
                    directory = self.active or self.inactive
                    if text.strip().startswith("%"):
                        self.reserved_pane = text.strip()
                        (directory / text.strip().replace("%", "p")).write_text(
                            "all" if self.mode == "all" else str(self.mode))
                return result
            return result

        with patch("subprocess.run", side_effect=arm_spy):
            try:
                return sessions.start(self.root, record, folder, "claude",
                                      warmup=warmup)
            finally:
                # A launch that returned (or raised) is over: its script
                # deactivates, so a retry loop around start() — an
                # implementation's own — respawns for real like tmux would
                # serve a fresh attempt, bounded by the retry cap.
                with self.lock:
                    self.active = None

    def start(self, work_id="work-a", warmup=False):
        """Launch with the class script."""
        return self.launch(work_id, warmup)

    def respawns(self):
        """The launch respawn-pane -k argvs this test ran, in order
        (observed)."""
        return [argv[argv.index("respawn-pane"):] for argv in self.argv
                if "respawn-pane" in argv and "-k" in argv]

    def panes_for(self, name):
        return [row for row in self.read(sessions.list_panes) if row[1] == name]

    def sessions_left(self, exclude=()):
        """The private server's session names, minus `exclude` (a test's own
        viewer pane's session is not a leftover of the launch under test; a
        server with no sessions is no sessions, whatever the socket holds)."""
        if not self.server_alive():
            return []
        out = self.read(sessions.tmux, "list-sessions", "-F", "#{session_name}")
        return [line for line in (out.splitlines() if out else [])
                if line not in exclude]

    def server_alive(self):
        """True when this fixture's private tmux server answers."""
        return self._run(sessions.command("has-session"), capture_output=True,
                         timeout=SOCKET_TIMEOUT).returncode == 0

    def ensure_server(self):
        """Let reads of a state the failed launch left behind (the half-
        launched session was cleaned up with the server, so the server may
        be gone) proceed instead of dying on the unreachable-server read."""
        if not self.server_alive():
            self.read(sessions.tmux, "new-session", "-d", "-s", "bare-server",
                      "sleep", "60")

    def read(self, fn, *args):
        """A tmux-reading helper call observed through the spy."""
        with patch("subprocess.run", side_effect=self.spy):
            return fn(*args)

    def tmux_calls(self, marker):
        return [argv for argv in self.argv
                if Path(argv[0]).name == "tmux" and marker in argv]

    def harness_started(self, session, timeout=SPAWN_TIMEOUT):
        """True when the pane runs the harness: NATIVE on screen within the
        bounded window.  Unpatched — an external reader keeps the pane
        boundary honest while a launch is scripted."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if "NATIVE" in sessions.output(session):
                return True
            time.sleep(0.05)
        return False

    def wait_state(self, work_id, wanted, timeout=SPAWN_TIMEOUT):
        """Poll the batched read until the state is in `wanted` (fail at the
        bounded timeout); tolerates the harness's first render racing the
        first poll, so it never waits on a state only a pane draw brings."""
        deadline = time.monotonic() + timeout
        session = state = reason = None
        while time.monotonic() < deadline:
            session, state, reason = self.read(sessions.status, self.root, work_id)
            if state in wanted:
                return session, state, reason
            time.sleep(0.05)
        self.fail(f"state never became {wanted}: {(session, state, reason)}")

    def settle(self, bar, expected, timeout=SPAWN_TIMEOUT):
        """Run the sidebar's collect loop until bar.message carries the
        expected text or the bounded settle window ends (the runner drains
        its read jobs through the same spy).  Outside this loop the sidebar
        reads tmux unpatched — never scripted — so only launch failures
        reach the report."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.read(bar.collect)
            if expected in bar.message:
                return
            time.sleep(0.05)


class RetrySucceeds(RespawnFailure):
    """r1 (AC17): the fork failure hits the first respawn-pane attempt; a
    bounded retry succeeds and nothing reads Unknown."""
    SPAWN_FAILURES = 1

    def test_first_respawn_fork_failure_retries_into_a_live_session(self):  # AC17-r1, AC19-r1
        session = self.start()
        # Launch returned success and the pane runs the harness.  Against
        # the unimplemented launch this is the first red assertion: today a
        # single failed respawn raises instead of retrying.
        self.assertIsNotNone(session)
        self.assertTrue(self.harness_started(session),
                        "launch returned but the pane never ran the harness")
        # The fork failure hit the first respawn-pane attempt and a bounded
        # retry ran: at least two attempts, never more than the bound
        # (first attempt plus at most two retries).
        respawns = self.respawns()
        self.assertGreaterEqual(len(respawns), 2, respawns)
        self.assertLessEqual(len(respawns), 3, respawns)
        # The retry reused the one reserved pane of the one owned session.
        name = sessions.identity(self.root, "work-a")
        self.assertEqual(len(self.tmux_calls("new-session")), 1)
        for argv in respawns:
            self.assertIn(session["pane"], argv)
        # No read of the owned session says Unknown: neither the session
        # launch returned nor the sidebar-style batched state read.
        self.assertNotEqual(session["state"], sessions.UNKNOWN)
        _, state, reason = self.wait_state("work-a", ("Alive",))
        self.assertEqual(reason, "")
        self.assertEqual([row[0] for row in self.panes_for(name)], [session["pane"]])
        self.assertEqual(self.sessions_left(), [name])
        # The ready mark was written only after the final respawn: the
        # reserve, retry, then mark ordering stays intact.
        last_respawn = max(i for i, argv in enumerate(self.argv)
                           if "respawn-pane" in argv)
        marked_ready = [i for i, argv in enumerate(self.argv)
                        if "set-option" in argv and "@gmap-ready" in argv
                        and "yes" in argv]
        self.assertTrue(marked_ready, "no @gmap-ready yes call observed")
        self.assertGreater(min(marked_ready), last_respawn)


class RetryExhausted(RespawnFailure):
    """r2 (AC17): every respawn attempt hits the fork failure, the bounded
    retries run out, and the half-launched owned session is cleaned up."""
    SPAWN_FAILURES = "all"

    def test_exhausted_fork_failure_cleans_up_and_leaves_no_guard(self):  # AC17-r2
        with self.assertRaises(ValueError) as caught:
            self.start()
        message = str(caught.exception)
        # The failure surfaces as a raise; its message is r3's assertion.
        self.assertNotIn(GUARD, message)
        # The scripted fork-failure sequence ran and ended: the retry hits
        # the pane the failed attempt reserved — and against the
        # unimplemented launch (no retry) this is the first red assertion.
        respawns = self.respawns()
        self.assertGreaterEqual(len(respawns), 2, respawns)
        self.assertLessEqual(len(respawns), 3, respawns)
        pane = respawns[0][respawns[0].index("-t") + 1]
        for argv in respawns:
            self.assertIn(pane, argv)
        # The half-launched owned session is gone: no pane row, inspect()
        # finds nothing, the batched read says Not started — nothing can
        # read Unknown, so the guard has nothing to stop on.
        name = sessions.identity(self.root, "work-a")
        self.assertEqual(self.panes_for(name), [])
        self.assertIsNone(self.read(sessions.inspect, self.root, "work-a"))
        # The batched read needs a server; if the cleanup took the server
        # with the last session, an empty read over a fresh one is the same
        # verdict a live server's read gives (no server = no rows either).
        self.ensure_server()
        _, state, reason = self.read(sessions.status, self.root, "work-a")
        self.assertEqual((state, reason), ("Not started", ""))
        # The owned session was torn down through the real tmux server: a
        # kill naming exactly that session, observed on the boundary.
        kills = [argv for argv in self.argv if "kill-session" in argv and name in argv]
        self.assertEqual(len(kills), 1, kills)
        self.assertEqual(self.sessions_left(exclude=("bare-server",)), [])
        # A following launch is not blocked by the uncertain-launch guard:
        # it reserves afresh and reaches the fork-failure path again.
        with self.assertRaises(ValueError) as again:
            self.start()
        self.assertNotIn(GUARD, str(again.exception))
        self.assertEqual(self.sessions_left(exclude=("bare-server",)), [])


class ExhaustedReported(RespawnFailure):
    """r3 (AC18): through the launch-failure reporting paths, the operator
    sees the underlying tmux error, not only the uncertain-launch guard."""
    SPAWN_FAILURES = "all"

    def test_start_failure_message_carries_the_tmux_error(self):  # AC18-r1, AC19-r2
        # gmap start reports exactly str(exc) as `gmap: <message>` on stderr
        # with exit 1 (its own formatting, pinned by tests/test_sessions);
        # this is that exception, produced through sessions.start — the same
        # call the CLI makes — against the exhausted substitute.
        with self.assertRaises(ValueError) as caught:
            self.start()
        message = str(caught.exception)
        self.assertIn(FORK, message)
        self.assertNotIn(GUARD, message)
        # The next start is not stopped by the guard either: the
        # half-launched session was cleaned up, so the retry reaches the
        # same fork-failure message instead.
        with self.assertRaises(ValueError) as again:
            self.start()
        self.assertIn(FORK, str(again.exception))
        self.assertNotIn(GUARD, str(again.exception))

    def test_sidebar_launch_failure_report_shows_the_underlying_error(self):  # AC18-r1
        """The sidebar's launch-failure reporting path (FR 20/22): a
        background launch settling in error puts the tmux fork-failure
        message in the status line — the operator sees the tmux error, not
        only the guard.  The runner is a real executor and the launch runs on
        a worker thread against the substitute, as in the product loop.
        Against the unimplemented launch this stays red at the attempt
        bound below (one failed respawn, no retry): the bound is what this
        slice adds, so a report that merely forwards the bare subprocess
        failure never passes the case."""
        viewer = self.read(sessions.tmux, "new-session", "-d", "-s", "viewer",
                           "-P", "-F", "#{pane_id}", "sleep", "60")
        self.viewer = "viewer"  # Excluded from leftover-session checks.
        bar = sidebar.Sidebar(self.root, viewer)
        runner = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(runner.shutdown, wait=True, cancel_futures=True)
        bar.runner = runner
        row = next(r for r in bar.all_rows if r["record"]["id"] == "work-a")
        # One failed background launch, as a starting row holds it.
        row["starting"] = dict(launch=("claude", None))
        job = runner.submit(self.start, "work-a")
        bar._launches = [(job, row)]
        with self.assertRaises(ValueError):
            job.result(timeout=20)
        self.settle(bar, FORK)
        self.assertIn(FORK, bar.message)
        self.assertNotIn(GUARD, bar.message)
        # The reported failure came from the bounded retry path: the launch
        # attempted the respawn more than once against the one reserved pane
        # (the Mechanism this slice adds — without it the report is the bare
        # single-failure subprocess message and this bound fails red).
        launch_attempts = self.respawns()
        self.assertGreaterEqual(len(launch_attempts), 2, launch_attempts)
        self.assertLessEqual(len(launch_attempts), 3, launch_attempts)


class RealServerHandover(RespawnFailure):
    """The producer/consumer seam through its real producer: the retry runs
    against a real tmux server (only the first attempts are scripted), and
    the retried session behaves like any launched one end to end — close,
    then a clean next start."""
    SPAWN_FAILURES = 1

    def test_retried_session_is_fully_usable_then_closes_cleanly(self):  # AC17-r1, AC19-r1
        session = self.start()
        self.assertTrue(self.harness_started(session),
                        "the retried pane never ran the harness")
        with patch("subprocess.run", side_effect=self.spy):
            self.assertIn("NATIVE", sessions.output(session))
        suffix = self.read(
            sessions.cleanup, self.root, "work-a", session,
            lambda: sessions.tmux("kill-session", "-t", session["name"]))
        self.assertEqual(suffix, "")
        self.assertIsNone(self.read(sessions.inspect, self.root, "work-a"))
        # A fresh start after the retried, closed session launches cleanly:
        # the retried session left no state that blocks the next start.
        fresh = self.launch(fails=0)
        self.assertTrue(self.harness_started(fresh))
        self.assertEqual(fresh["state"], "Alive")
