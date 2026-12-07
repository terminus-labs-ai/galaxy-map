"""FR 13, 16, 17: the two read kinds (B12, B10), driven through the
Sidebar(root, viewer, runner) constructor input.

The reconciliation and the post-launch refresh request only the tmux-state
read: no tracker read and no bd process.  A due reconciliation never waits
behind an in-flight tracker read.  A tracker read's rows get their tmux state
from a separate job, so no job reads both kinds.  A sidebar without a runner
keeps its synchronous reconciliation.

The fake runner follows tests/unit/test_background_reads.py: work runs only
when the test completes it, and every completion checks that at most one job
of each kind ran and that no single job read both the tracker and tmux state.

Boundaries substituted: the tracker read (``tracker.selected``), every other
bd invocation (``tracker.invoke``), the batched tmux state read
(``sessions.status_all``), other tmux commands, the launch, the clock and the
curses terminal.  Manifest discovery runs on a temporary root."""
import copy
import curses
import os
import tempfile
from concurrent.futures import Future
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from tests.unit.test_row_format import Screen, line
from gmap import mapping, sessions, sidebar

SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
DRAIN = object()  # Script key: complete pending work, tick, until no work is pending.


class Job(Future):
    def result(self, timeout=None):
        if timeout is None and not self.done():
            raise AssertionError("the loop waited on unfinished background work")
        return super().result(timeout)

    def exception(self, timeout=None):
        if timeout is None and not self.done():
            raise AssertionError("the loop waited on unfinished background work")
        return super().exception(timeout)


class FakeRunner:
    """Executor-shaped runner whose work runs only when the test completes it."""
    def __init__(self, reads):
        self.pending, self.submitted = [], 0
        self.running = False  # True only while the fake runs submitted work.
        self.reads = reads  # () -> (tracker read count, tmux read count)

    def submit(self, fn, /, *args, **kwargs):
        job = Job()
        self.pending.append((job, fn, args, kwargs))
        self.submitted += 1
        return job

    def finish(self, batch):
        self.pending = [item for item in self.pending if item not in batch]
        in_flight = [0, 0]
        for job, fn, args, kwargs in batch:
            if not job.set_running_or_notify_cancel():
                continue  # Cancelled by the sidebar.
            before = self.reads()
            self.running = True
            try:
                job.set_result(fn(*args, **kwargs))
            except BaseException as exc:  # The read's failure travels in the future.
                job.set_exception(exc)
            finally:
                self.running = False
            kinds = [new > old for old, new in zip(before, self.reads())]
            if all(kinds):
                raise AssertionError("one job read both the tracker and tmux state")
            for kind, read in enumerate(kinds):
                in_flight[kind] += read
        if max(in_flight) > 1:
            raise AssertionError(f"reads of one kind in flight together (tracker, tmux): {in_flight}")

    def finish_all(self):
        self.finish(list(self.pending))

    def shutdown(self, wait=True, *, cancel_futures=False):
        pass


class Script(Screen):
    """Cell-grid terminal.  Keys may be DRAIN or a callable (run, then a timeout
    tick); each key read records the frame and the current key-read timeout."""
    def __init__(self, runner, keys, height=24):
        super().__init__(keys, height=height)
        self.runner, self.tick, self.ticks, self.rounds = runner, None, [], 0

    def timeout(self, ms):
        self.tick = ms

    def get_wch(self):
        self.frames.append([row[:] for row in self.cells])
        self.ticks.append(self.tick)
        if not self.keys:
            raise AssertionError("Scripted screen input exhausted; sidebar did not exit")
        key = self.keys[0]
        if key is DRAIN and self.runner is not None and self.runner.pending:
            self.rounds += 1
            if self.rounds > 50:
                raise AssertionError("background reads never settle")
            self.runner.finish_all()
            raise curses.error("no input")
        self.keys.pop(0)
        if key is DRAIN or callable(key):
            if key is not DRAIN and key() is not None:
                raise AssertionError("script callables only observe or act")
            raise curses.error("no input")  # Real get_wch raises on a timeout tick.
        return key


def text(frame):
    return "\n".join(line(frame, y) for y in range(len(frame)))


def row_line(frame, title):
    rows = [line(frame, y) for y in range(len(frame)) if title in line(frame, y)]
    return rows[0] if rows else ""


class FakeClock:
    def __init__(self):
        import time
        self.now = time.monotonic()

    def advance(self, seconds):
        self.now += seconds

    def __call__(self):
        return self.now


class ReconcileReadKinds(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gmap-kinds-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "a").mkdir()
        (self.root / "a" / ".gmap.yaml").write_text("label: project:a\nname: alpha\n")
        env = self.enterContext(patch.dict(os.environ))
        env.pop("TMUX_PANE", None)
        self.records = [dict(id=f"work-{k}", title=title, status="open",
                             labels=["gmap:show", "project:a"])
                        for k, title in (("a", "Current A"), ("b", "Current B"), ("c", "Quiet C"))]
        self.states = {"work-a": self.session("work-a", "Alive"),
                       "work-b": self.session("work-b", "Exited"),
                       "work-c": (None, sessions.NOT_STARTED, "")}
        self.loop_reads, self.watch = [], False  # watch: a runner-backed sidebar exists.
        def tracker_read(root):
            self.on_loop("tracker")
            return copy.deepcopy(self.records)
        def tmux_read(root, ids):
            self.on_loop("tmux")
            return {i: self.states.get(i, (None, sessions.NOT_STARTED, "")) for i in ids}
        self.tracker_read = self.enterContext(patch("gmap.tracker.selected", side_effect=tracker_read))
        self.tmux_read = self.enterContext(patch("gmap.sessions.status_all", side_effect=tmux_read))
        self.bd = self.enterContext(patch("gmap.tracker.invoke"))  # Any other bd process.
        self.discover = self.enterContext(patch("gmap.mapping.discover", wraps=mapping.discover))
        self.enterContext(patch("gmap.sessions.tmux", return_value=""))
        for name in ("mousemask", "mouseinterval", "curs_set"):
            self.enterContext(patch("gmap.sidebar.curses." + name))
        self.runner = FakeRunner(lambda: (self.tracker_read.call_count, self.tmux_read.call_count))
        self.clock = FakeClock()
        for name in ("monotonic", "time", "perf_counter"):
            self.enterContext(patch("time." + name, new=self.clock))

    def on_loop(self, kind):
        if self.watch and not self.runner.running:
            self.loop_reads.append(kind)

    def session(self, work_id, state):
        return (dict(name="$" + work_id, pane="%" + work_id, state=state, pid="1",
                     workspace=str(self.root), harness="claude"), state, "")

    def drive(self, bar, *keys, runner="default"):
        runner = self.runner if runner == "default" else runner
        screen = Script(runner, [*keys, "q"], height=24)
        bar.run(screen)
        if runner is self.runner:
            self.assertEqual(self.loop_reads, [], "no tracker or tmux read runs on the loop")
        return screen

    def settled(self):
        self.watch = True
        bar = sidebar.Sidebar(self.root, "%viewer", runner=self.runner)
        self.drive(bar, DRAIN)
        self.assertEqual(self.runner.pending, [], "startup reads settle")
        self.assertEqual(self.shown_states(bar), {"work-b": "Exited", "work-a": "Alive"})
        return bar

    def counts(self):
        return (self.tracker_read.call_count, self.discover.call_count,
                self.tmux_read.call_count, self.bd.call_count)

    def shown_states(self, bar):
        return {row["record"]["id"]: row["state"] for row in bar.rows}

    def due(self):
        self.clock.advance(sidebar.reconcile_seconds() + 1)

    # -- B12: reconciliation and post-launch read tmux state only ----------
    def test_due_reconciliation_reads_only_tmux_state(self):
        bar = self.settled()
        tracker, discover, tmux, bd = self.counts()
        jobs = self.runner.submitted
        self.states["work-a"] = self.session("work-a", "Exited")
        self.drive(bar, self.due, DRAIN)
        self.assertEqual(self.runner.submitted - jobs, 1, "the reconciliation submits one job")
        self.assertEqual(self.counts(), (tracker, discover, tmux + 1, bd),
                         "the reconciliation reads tmux state once: no tracker read, "
                         "no manifest discovery and no bd process")
        self.assertEqual(self.shown_states(bar)["work-a"], "Exited", "its states are applied")

    def test_repeated_reconciliations_never_read_the_tracker(self):
        bar = self.settled()
        tracker, discover, tmux, bd = self.counts()
        self.drive(bar, self.due, DRAIN, self.due, DRAIN, self.due, DRAIN)
        self.assertEqual(self.counts(), (tracker, discover, tmux + 3, bd))

    def test_post_launch_refresh_reads_only_tmux_state(self):
        bar = self.settled()
        self.assertEqual(bar.selected()["record"]["id"], "work-b")
        launched = self.session("work-b", "Alive")
        self.states["work-b"] = launched
        tracker, discover, tmux, bd = self.counts()
        with patch("gmap.sessions.launch", return_value=launched[0]) as launch:
            self.drive(bar, "c", DRAIN)
        launch.assert_called_once()
        self.assertEqual(self.counts(), (tracker, discover, tmux + 1, bd),
                         "the post-launch refresh reads tmux state only")
        self.assertEqual(self.shown_states(bar)["work-b"], "Alive")

    def test_due_reconciliation_does_not_wait_behind_an_in_flight_tracker_read(self):
        bar = self.settled()
        tracker = self.tracker_read.call_count
        r_jobs, seen = [], []
        def reconcile_now():
            r_jobs.extend(self.runner.pending)  # The r read, still in flight.
            self.states["work-a"] = self.session("work-a", "Exited")
            self.due()
        def finish_reconciliation():
            later = [item for item in self.runner.pending if item not in r_jobs]
            self.assertTrue(later, "the due reconciliation is submitted while the tracker read runs")
            self.runner.finish(later)
        observe = lambda: seen.append((self.shown_states(bar)["work-a"], self.tracker_read.call_count,
                                       all(item in self.runner.pending for item in r_jobs)))
        self.drive(bar, "r", reconcile_now, finish_reconciliation, observe, DRAIN)
        self.assertTrue(r_jobs, "r submits a tracker read")
        self.assertEqual(seen, [("Exited", tracker, True)],
                         "the reconciliation's states apply while the tracker read is still in flight")
        self.assertEqual(self.tracker_read.call_count, tracker + 1, "r reads the tracker once")
        self.assertEqual(self.shown_states(bar)["work-a"], "Exited")

    def test_tracker_read_gets_its_tmux_state_from_a_separate_job(self):
        bar = self.settled()
        tracker, discover, tmux, bd = self.counts()
        jobs = self.runner.submitted
        self.states["work-a"] = self.session("work-a", "Exited")
        self.drive(bar, "r", DRAIN)  # FakeRunner fails a job that reads both kinds.
        self.assertEqual(self.runner.submitted - jobs, 2, "one tracker job, then one tmux-state job")
        # The tracker job also lists every bead's parent (the ▸ markers): one bd.
        self.assertEqual(self.counts(), (tracker + 1, discover + 1, tmux + 1, bd + 1))
        self.assertEqual(self.shown_states(bar)["work-a"], "Exited")

    def test_reconciliation_during_a_tmux_read_schedules_exactly_one_follow_up(self):
        bar = self.settled()
        tracker, discover, tmux, bd = self.counts()
        jobs, marks = self.runner.submitted, []
        mark = lambda: marks.append(self.runner.submitted)
        self.drive(bar, self.due, mark, self.due, self.due, mark, DRAIN)
        self.assertEqual(marks[0], marks[1], "no second tmux read starts while one is in flight")
        self.assertEqual(self.runner.submitted - jobs, 2, "exactly one follow-up")
        self.assertEqual(self.counts(), (tracker, discover, tmux + 2, bd))

    def test_held_tracker_rows_never_replace_a_later_synchronous_refresh(self):
        # The picker launch refreshes synchronously, then requests only tmux
        # state; rows an earlier background read holds must not drop its row.
        bar = self.settled()
        def select_and_refresh():
            self.records.append(dict(id="work-d", title="Picked D", status="open",
                                     labels=["gmap:show", "project:a"]))
            self.states["work-d"] = self.session("work-d", "Alive")
            self.watch = False  # The picker's synchronous refresh reads on the loop.
            bar.refresh_now()
            self.watch = True
        seen = []
        self.drive(bar, "r", "?", DRAIN, select_and_refresh, "?", DRAIN,
                   lambda: seen.append(self.shown_states(bar).get("work-d")))
        self.assertEqual(seen, ["Alive"], "the older held rows only update states in place")

    def test_tmux_read_in_flight_shows_the_spinner_and_short_tick(self):
        bar = self.settled()
        screen = self.drive(bar, self.due, lambda: None, DRAIN)
        self.assertTrue(any(ch in SPINNER for ch in line(screen.frames[1], 0)),
                        "a pending tmux-state read shows the busy spinner")
        self.assertEqual(screen.ticks[1], sidebar.BUSY_TICK_MS)
        self.assertFalse(any(ch in SPINNER for ch in line(screen.frames[-1], 0)))
        self.assertEqual(screen.ticks[-1], sidebar.RECONCILE_TICK_MS)

    # -- B10: no runner keeps the synchronous reconciliation --------------
    def test_sidebar_without_runner_reconciles_synchronously(self):
        bar = sidebar.Sidebar(self.root, "%viewer")
        self.assertEqual(self.shown_states(bar), {"work-b": "Exited", "work-a": "Alive"},
                         "rows are read during construction")
        self.states["work-a"] = self.session("work-a", "Exited")
        screen = self.drive(bar, self.due, lambda: None, runner=None)
        self.assertIn("▶", row_line(screen.frames[0], "Current A"))
        self.assertIn("■", row_line(screen.frames[1], "Current A"),
                      "the due reconciliation reads on the loop: the next frame shows the new state")
        self.assertTrue(all(tick == sidebar.RECONCILE_TICK_MS for tick in screen.ticks), screen.ticks)
        self.assertFalse(any(ch in SPINNER for frame in screen.frames for ch in line(frame, 0)))

    # -- Beads change outside the sidebar: the tracker is re-read every ----
    # [sidebar] tracker_seconds, and when a session's turn ends.
    def active(self, activity):
        session, state, reason = self.session("work-a", "Alive")
        self.states["work-a"] = (dict(session, activity=activity), state, reason)

    def test_tracker_cadence_is_off_by_default(self):
        bar = self.settled()
        tracker = self.tracker_read.call_count
        self.clock.advance(3600)
        self.drive(bar, DRAIN, self.due, DRAIN)  # Reconciliations: tmux only.
        self.assertEqual(self.tracker_read.call_count, tracker)

    def test_tracker_is_re_read_on_its_cadence(self):
        with patch("gmap.sidebar.reconcile_seconds",
                   side_effect=lambda field="reconcile_seconds", default=5, off=False:
                   30 if field == "tracker_seconds" else 5):
            bar = self.settled()  # [sidebar] tracker_seconds = 30
        tracker = self.tracker_read.call_count
        self.drive(bar, self.due, DRAIN)  # A reconciliation alone: tmux only.
        self.assertEqual(self.tracker_read.call_count, tracker)
        self.clock.advance(30)
        self.records[0]["status"] = "closed"
        self.drive(bar, DRAIN, DRAIN)
        self.assertEqual(self.tracker_read.call_count, tracker + 1)
        self.assertEqual(next(r for r in bar.all_rows if r["record"]["id"] == "work-a")
                         ["record"]["status"], "closed")

    def test_a_turn_ending_re_reads_the_tracker(self):
        self.active("running")
        bar = self.settled()
        tracker = self.tracker_read.call_count
        self.active("running")
        self.drive(bar, self.due, DRAIN)  # Still running: tmux only.
        self.assertEqual(self.tracker_read.call_count, tracker)
        self.active("idle")  # The Stop hook ended the turn.
        self.drive(bar, self.due, DRAIN)
        self.assertEqual(self.tracker_read.call_count, tracker + 1)
        self.drive(bar, self.due, DRAIN)  # Idle stays idle: no further read.
        self.assertEqual(self.tracker_read.call_count, tracker + 1)


class ReconcileCadence(TestCase):
    """FR 13: the reconciliation cadence is user-configured."""

    def cadence(self, text=None):
        with tempfile.TemporaryDirectory() as home:
            if text is not None:
                (Path(home) / "gmap").mkdir()
                (Path(home) / "gmap" / "config.toml").write_text(text)
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": home}):
                return sidebar.reconcile_seconds()

    def test_missing_config_uses_the_default(self):
        self.assertEqual(self.cadence(), sidebar.RECONCILE_SECONDS)
        self.assertEqual(self.cadence("[scope]\nmemory_max = \"4G\"\n"), sidebar.RECONCILE_SECONDS)

    def test_configured_value_is_used(self):
        self.assertEqual(self.cadence("[sidebar]\nreconcile_seconds = 12\n"), 12)

    def test_invalid_value_is_rejected(self):
        for text in ("[sidebar]\nreconcile_seconds = 0\n", "[sidebar]\nreconcile_seconds = \"5\"\n",
                     "[sidebar]\nreconcile_seconds = true\n", "[sidebar\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.cadence(text)

    def test_tracker_seconds_allows_zero_to_turn_it_off(self):
        with patch("gmap.sessions.config_path") as path:
            path.return_value.read_text.return_value = "[sidebar]\ntracker_seconds = 0\n"
            self.assertEqual(sidebar.reconcile_seconds("tracker_seconds", 30, off=True), 0)
            path.return_value.read_text.return_value = "[sidebar]\n"
            self.assertEqual(sidebar.reconcile_seconds("tracker_seconds", 30, off=True), 30)
