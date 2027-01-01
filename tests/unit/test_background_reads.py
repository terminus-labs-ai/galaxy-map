"""FR 16, 17, 23: background reads, one read of each kind in flight, held
results and the busy spinner, driven through the Sidebar(root, viewer, runner)
constructor input (B2, B4, B10, B11 tick timeout).

Runner protocol (the minimal contract these tests drive)
--------------------------------------------------------
The sidebar receives a runner with the ``concurrent.futures.Executor`` submit
call: ``runner.submit(fn, *args, **kwargs)`` returns a
``concurrent.futures.Future``.  ``fn`` is the background work (a read); the
loop learns of completion only through that future (``done()``, ``result()``,
``exception()`` or ``add_done_callback``) and applies completed results on a
later loop iteration.  The installed entry point may pass any executor, for
example ``ThreadPoolExecutor``.  The fake runner below runs nothing until the
test completes the pending work, so completion is deterministic.  Asking an
unfinished future for its result without a timeout fails the test: the loop
must never wait on background work.  ``shutdown`` is accepted but optional.
Every completion checks B2's invariant: among the work pending at the same
time, at most one job reads the tracker and at most one reads tmux state.
Every tracker or tmux read made by a runner-backed sidebar outside the fake's
completion of pending work is a read on the loop and fails the test.

Boundaries substituted: the tracker read (``tracker.selected``), the batched
tmux state read (``sessions.status_all``), other tmux commands, the clock and
the curses terminal.  Manifest discovery runs on a temporary root."""
import copy
import curses
import os
import tempfile
from concurrent.futures import Future
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from tests.unit.test_row_format import Screen, line
from gmap import errlog, mapping, sessions, sidebar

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
        self.pending, self.submitted, self.shutdowns = [], 0, []
        self.running = False  # True only while the fake runs submitted work.
        self.reads = reads  # () -> (tracker read count, tmux read count)

    def submit(self, fn, /, *args, **kwargs):
        job = Job()
        self.pending.append((job, fn, args, kwargs))
        self.submitted += 1
        return job

    def finish_all(self):
        batch, self.pending = self.pending, []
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
            for kind, (old, new) in enumerate(zip(before, self.reads())):
                in_flight[kind] += new > old
        if max(in_flight) > 1:
            raise AssertionError(f"reads of one kind in flight together (tracker, tmux): {in_flight}")

    def shutdown(self, wait=True, *, cancel_futures=False):
        self.shutdowns.append((wait, cancel_futures))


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


def header(frame):
    return line(frame, 0)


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


class BackgroundReads(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gmap-bg-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "a").mkdir()
        (self.root / "a" / ".gmap.yaml").write_text("label: project:a\nname: alpha\n")
        env = self.enterContext(patch.dict(os.environ))
        env.pop("TMUX_PANE", None)
        prior = os.environ.get("GMAP_PLATFORM")
        os.environ["GMAP_PLATFORM"] = "linux"
        self.addCleanup(lambda: os.environ.pop("GMAP_PLATFORM", None) if prior is None
                        else os.environ.__setitem__("GMAP_PLATFORM", prior))
        self.records = [dict(id=f"work-{k}", title=title, status="open",
                             labels=["gmap:show", "project:a"])
                        for k, title in (("a", "Current A"), ("b", "Current B"), ("c", "Quiet C"))]
        self.states = {"work-a": self.session("work-a", "Alive"),
                       "work-b": self.session("work-b", "Exited"),
                       "work-c": (None, sessions.NOT_STARTED, "")}
        self.loop_reads, self.watch = [], False  # watch: a runner-backed sidebar exists.
        self.tracker_error = self.tmux_error = None
        def tracker_read(root):
            self.on_loop("tracker")
            if self.tracker_error is not None:
                raise self.tracker_error
            return copy.deepcopy(self.records)
        def tmux_read(root, ids):
            self.on_loop("tmux")
            if self.tmux_error is not None:
                raise self.tmux_error
            return {i: self.states.get(i, (None, sessions.NOT_STARTED, "")) for i in ids}
        self.tracker_read = self.enterContext(patch("gmap.tracker.selected", side_effect=tracker_read))
        self.tmux_read = self.enterContext(patch("gmap.sessions.status_all", side_effect=tmux_read))
        self.enterContext(patch("gmap.sessions.tmux", return_value=""))
        for name in ("mousemask", "mouseinterval", "curs_set"):
            self.enterContext(patch("gmap.sidebar.curses." + name))
        self.runner = FakeRunner(lambda: (self.tracker_read.call_count, self.tmux_read.call_count))

    def on_loop(self, kind):
        if self.watch and not self.runner.running:
            self.loop_reads.append(kind)

    def session(self, work_id, state):
        return (dict(name="$" + work_id, pane="%" + work_id, state=state, pid="1",
                     workspace=str(self.root), harness="claude"), state, "")

    def bar(self, **kwargs):
        if kwargs.get("runner") is not None:
            self.watch = True
        bar = sidebar.Sidebar(self.root, "%viewer", **kwargs)
        if kwargs.get("runner") is not None:
            self.assertEqual(self.loop_reads, [], "construction reads nothing on the loop")
        return bar

    def drive(self, bar, *keys, runner="default"):
        runner = self.runner if runner == "default" else runner
        screen = Script(runner, [*keys, "q"], height=24)
        bar.run(screen)
        if runner is self.runner:
            self.assertEqual(self.loop_reads, [], "no tracker or tmux read runs on the loop")
        return screen

    def settled(self):
        bar = self.bar(runner=self.runner)
        self.drive(bar, DRAIN)
        self.assertEqual(self.runner.pending, [], "startup reads settle")
        return bar

    def ids(self, bar):
        return [row["record"]["id"] for row in bar.rows]

    def shown_states(self, bar):
        return {row["record"]["id"]: row["state"] for row in bar.rows}

    def clock(self):
        fake = FakeClock()
        for name in ("monotonic", "time", "perf_counter"):
            self.enterContext(patch("time." + name, new=fake))
        return fake

    # -- FR 16/17: reads go through the runner, never on the loop ----------
    def test_startup_read_is_submitted_to_the_runner_not_run_on_construction(self):
        discover = self.enterContext(patch("gmap.mapping.discover", wraps=mapping.discover))
        bar = self.bar(runner=self.runner)
        self.assertEqual((self.tracker_read.call_count, self.tmux_read.call_count), (0, 0),
                         "constructing with a runner performs no tracker or tmux read")
        self.assertEqual(discover.call_count, 0,
                         "constructing with a runner performs no manifest discovery")
        seen = []
        screen = self.drive(bar, lambda: seen.append(self.runner.submitted), DRAIN)
        self.assertGreaterEqual(seen[0], 1, "the startup read is requested by the first frame")
        self.assertNotIn("Current A", text(screen.frames[0]), "no rows before the read completes")
        self.assertIn("Current A", text(screen.frames[-1]))
        self.assertIn("Current B", text(screen.frames[-1]))

    def test_keys_are_handled_and_q_exits_while_a_read_is_pending(self):
        bar = self.settled()
        self.assertEqual(self.ids(bar), ["work-b", "work-a"])  # Exited sorts above Alive.
        reads, moved = self.tracker_read.call_count, []
        self.drive(bar, "r", "j", lambda: moved.append(bar.selected()["record"]["id"]))
        self.assertEqual(moved, ["work-a"], "j moves the selection while the read is pending")
        self.assertEqual(self.tracker_read.call_count, reads, "r does not read on the loop; q exits with the read still pending")

    def test_post_write_refresh_after_hide_goes_through_the_runner(self):
        bar = self.settled()
        reads, during = self.tracker_read.call_count, []
        def hide(root, work_id):
            self.records = [r for r in self.records if r["id"] != work_id]
        with patch("gmap.tracker.hide", side_effect=hide) as write:
            self.drive(bar, "h", lambda: during.append(self.tracker_read.call_count), DRAIN)
        self.assertEqual(during, [reads], "the post-write read never runs on the loop")
        write.assert_called_once_with(self.root, "work-b")
        self.assertNotIn("work-b", self.ids(bar))

    def test_refresh_after_closing_a_session_goes_through_the_runner(self):
        bar = self.settled()
        self.assertEqual(bar.selected()["record"]["id"], "work-b")
        session = self.session("work-b", "Exited")[0]
        self.states["work-b"] = (None, sessions.NOT_STARTED, "")  # The session is gone once killed.
        reads, during = self.tracker_read.call_count, []
        with patch("gmap.sessions.inspect", return_value=session) as inspect, \
                patch("gmap.sessions.tmux", return_value="") as tmux, \
                patch("gmap.sessions.scope_unit", return_value="gmap-work-b.scope"), \
                patch("gmap.sessions.stop_scope") as stop:
            screen = self.drive(bar, 4, "y", lambda: during.append(self.tracker_read.call_count), DRAIN)
        self.assertEqual(during, [reads], "the post-close read never runs on the loop")
        inspect.assert_called_once_with(self.root, "work-b")
        tmux.assert_any_call("kill-session", "-t", session["name"])
        stop.assert_called_once_with("gmap-work-b.scope")
        self.assertNotIn("work-b", self.ids(bar), "the refreshed rows drop the closed, not-started work")
        self.assertIn("Closed session for work-b", text(screen.frames[-1]))

    # -- B2: one read of each kind; exactly one follow-up ------------------
    def test_r_during_a_read_schedules_exactly_one_follow_up_read(self):
        bar = self.settled()
        reads, jobs = self.tracker_read.call_count, self.runner.submitted
        self.drive(bar, "r", DRAIN)
        one_reads, one_jobs = self.tracker_read.call_count - reads, self.runner.submitted - jobs
        self.assertGreaterEqual(one_reads, 1, "r reads the tracker")
        self.assertGreaterEqual(one_jobs, 1, "r submits its read to the runner")
        reads, jobs, marks = self.tracker_read.call_count, self.runner.submitted, []
        mark = lambda: marks.append(self.runner.submitted)
        self.drive(bar, "r", mark, "r", "r", mark, DRAIN)
        self.assertEqual(marks[0], marks[1], "no second read starts while one is in flight")
        self.assertEqual(self.tracker_read.call_count - reads, 2 * one_reads,
                         "repeated r during a read yields exactly one follow-up read")
        self.assertEqual(self.runner.submitted - jobs, 2 * one_jobs)

    def test_follow_up_read_reflects_data_changed_during_the_first_read(self):
        bar = self.settled()
        def change():
            self.states["work-a"] = self.session("work-a", "Exited")
        self.drive(bar, "r", "r", self.runner.finish_all, change, DRAIN)
        self.assertEqual(self.shown_states(bar)["work-a"], "Exited")

    def test_reconciliation_due_during_a_read_causes_exactly_one_follow_up(self):
        clock = self.clock()
        bar = self.settled()
        before = self.tmux_read.call_count
        self.drive(bar, "r", DRAIN)
        one = self.tmux_read.call_count - before
        self.assertGreaterEqual(one, 1, "r reads tmux state")
        before = self.tmux_read.call_count
        self.drive(bar, "r", lambda: clock.advance(bar.reconcile_seconds + 1), DRAIN)
        self.assertIn(self.tmux_read.call_count - before, {one + 1, 2 * one},
                      "the due reconciliation becomes exactly one follow-up read")
        submitted = self.runner.submitted
        self.drive(bar, lambda: None, lambda: None)
        self.assertEqual(self.runner.submitted, submitted, "no further read is due")

    # -- B4: held while a modal is open; failures keep the last rows ------
    def held(self, open_keys, close_keys):
        bar = self.settled()
        self.assertEqual(self.shown_states(bar)["work-a"], "Alive")
        self.states["work-a"] = self.session("work-a", "Exited")
        seen = []
        self.drive(bar, "r", *open_keys, DRAIN,
                   lambda: seen.append(self.shown_states(bar).get("work-a")),
                   *close_keys, DRAIN,
                   lambda: seen.append(self.shown_states(bar).get("work-a")))
        self.assertEqual(seen, ["Alive", "Exited"],
                         "the read result is held while the modal is open and applied on close")

    def test_read_result_held_while_keys_panel_open(self):
        self.held(("?",), ("?",))

    def test_read_result_held_while_picker_open(self):
        self.held(("n",), (27,))

    def test_read_result_held_while_close_prompt_open(self):
        self.held((4,), ("z",))

    def test_applied_result_keeps_selection_on_the_same_record(self):
        bar = self.settled()
        self.drive(bar, "j")
        self.assertEqual(bar.selected()["record"]["id"], "work-a")
        self.states["work-c"] = self.session("work-c", "Exited")
        self.drive(bar, "r", DRAIN)
        self.assertEqual(self.ids(bar), ["work-b", "work-c", "work-a"])
        self.assertEqual(bar.selected()["record"]["id"], "work-a")

    def failing(self, read, *modal):
        bar = self.settled()
        before = (self.ids(bar), self.shown_states(bar))
        if read == "tracker":
            self.tracker_error, message = OSError("tracker down"), "tracker down"
        else:
            self.tmux_error, message = ValueError("tmux down"), "tmux down"
        open_keys, close_keys = modal or ((), ())
        screen = self.drive(bar, "r", *open_keys, DRAIN, *close_keys, DRAIN)
        self.assertEqual((self.ids(bar), self.shown_states(bar)), before,
                         "a failed background read keeps the last rows")
        self.assertIn(message, bar.error)
        # gmap-151 (Wanted 2): the frame never draws the failure text; it
        # draws the single short error line ending with "see " + the log
        # path (the pane is the full 58-col width, so the whole line fits).
        frame = text(screen.frames[-1])
        self.assertIn("see " + str(errlog.log_path()), frame, "the pointer line is shown")
        self.assertNotIn(message, frame, "the failure text is not drawn on screen")

    def test_failed_background_read_keeps_rows_and_shows_error(self):
        self.failing("tracker")

    def test_failed_read_while_modal_open_keeps_rows_and_shows_error_on_close(self):
        self.failing("tracker", ("?",), ("?",))

    def test_failed_tmux_read_keeps_rows_and_shows_error(self):
        self.failing("tmux")

    def test_failed_tmux_read_while_modal_open_keeps_rows_and_shows_error_on_close(self):
        self.failing("tmux", ("?",), ("?",))

    # -- B11: spinner and key-read timeout --------------------------------
    def test_pending_work_shows_a_moving_spinner_and_short_tick(self):
        clock = self.clock()
        bar = self.bar(runner=self.runner)
        step = lambda: clock.advance(0.11)
        screen = self.drive(bar, step, step, step, DRAIN)
        pending = screen.frames[:4]
        marks = [[ch for ch in header(frame) if ch in SPINNER] for frame in pending]
        self.assertTrue(all(len(m) == 1 for m in marks), f"one spinner cell while pending: {marks}")
        for earlier, later in zip(marks, marks[1:]):
            self.assertNotEqual(earlier, later, "the spinner advances about every 100 ms")
        for tick in screen.ticks[:4]:
            self.assertIsNotNone(tick)
            self.assertTrue(50 <= tick <= 150, f"pending key-read timeout {tick} ms")
        self.assertFalse(any(ch in SPINNER for ch in header(screen.frames[-1])),
                         "no spinner once idle")
        self.assertEqual(screen.ticks[-1], sidebar.RECONCILE_TICK_MS)

    def test_idle_sidebar_has_no_spinner_and_keeps_the_reconcile_tick(self):
        bar = self.settled()
        screen = self.drive(bar, lambda: None, "j", lambda: None)
        self.assertTrue(all(tick == sidebar.RECONCILE_TICK_MS for tick in screen.ticks), screen.ticks)
        self.assertFalse(any(ch in SPINNER for frame in screen.frames for ch in header(frame)))

    # -- B10: no runner keeps the synchronous behavior --------------------
    def synchronous(self, **kwargs):
        bar = self.bar(**kwargs)
        self.assertEqual(self.ids(bar), ["work-b", "work-a"],
                         "rows are read during construction, before any loop iteration")
        self.states["work-a"] = self.session("work-a", "Exited")
        screen = self.drive(bar, "r", runner=None)
        self.assertIn("▶", row_line(screen.frames[0], "Current A"))
        self.assertIn("■", row_line(screen.frames[1], "Current A"),
                      "r reads synchronously: the very next frame shows the new state")
        self.assertTrue(all(tick == sidebar.RECONCILE_TICK_MS for tick in screen.ticks), screen.ticks)
        self.assertFalse(any(ch in SPINNER for frame in screen.frames for ch in header(frame)))

    def test_sidebar_without_runner_reads_synchronously(self):
        self.synchronous()

    def test_sidebar_with_runner_none_reads_synchronously(self):
        self.synchronous(runner=None)
