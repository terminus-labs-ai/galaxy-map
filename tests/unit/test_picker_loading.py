"""FR 18: picker loading (B3), abandoned-topic results (B3a) and the
runner-less synchronous picker (B10), driven through the
Sidebar(root, viewer, runner) constructor input.

`n` opens the picker at once; a topic's candidate read (``tracker.candidates``)
runs through the runner.  Until it completes the record step shows
``loading…``, then the records.  A failed read shows its error in the picker.
Esc while loading returns to the topic list, and a second Esc closes the
picker (J10).  A candidate result for a topic whose record step is no longer
showing is discarded: it never appears in any frame and never ends the chosen
topic's ``loading…``.  An abandoned read is exercised both still pending, so
it can be cancelled, and already started, as on a real worker, so it cannot.
A sidebar built without a runner reads candidates synchronously, as before.

The fake runner runs submitted work only when the script completes it, and
asking an unfinished future for its result fails the test: the loop must never
wait on background work.  Boundaries substituted: tracker reads, tmux state,
other tmux commands and the curses terminal (a cell-grid screen).  Manifest
discovery runs on a temporary root."""
import curses
import os
import tempfile
from concurrent.futures import Future
from contextlib import nullcontext
from pathlib import Path
from unittest import TestCase
from unittest.mock import call, patch

from gmap import sessions, sidebar

ENTER, ESC = 10, 27
LOADING = "loading…"
RECORD_STEP = "New: record"  # Header line of the picker's record step.
TOPIC_STEP = "New: topic"  # Header line of the picker's topic step.
DRAIN = object()  # Script key: complete pending work, tick, until none is pending.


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
    def __init__(self):
        self.pending, self.running = [], False  # running: the fake is running work.

    def submit(self, fn, /, *args, **kwargs):
        job = Job()
        self.pending.append((job, fn, args, kwargs))
        return job

    def run(self, job, fn, args, kwargs):
        """Finish one job as a worker would; a cancelled, unstarted job is skipped."""
        if not job.running() and not job.set_running_or_notify_cancel():
            return
        self.running = True
        try:
            job.set_result(fn(*args, **kwargs))
        except BaseException as exc:  # The read's failure travels in the future.
            job.set_exception(exc)
        finally:
            self.running = False

    def finish_all(self):
        batch, self.pending = self.pending, []
        for item in batch:
            self.run(*item)

    def shutdown(self, wait=True, *, cancel_futures=False):
        pass


class Script:
    """Cell-grid curses window.  Each key read records the drawn frame; keys
    may be DRAIN or a callable (run, then a timeout tick)."""
    def __init__(self, runner, keys, height=24, width=sidebar.WIDTH):
        self.runner, self.keys, self.height, self.width = runner, list(keys), height, width
        self.frames, self.rounds = [], 0
        self.erase()

    def erase(self):
        self.cells = [[" "] * self.width for _ in range(self.height)]

    def getmaxyx(self):
        return self.height, self.width

    def addnstr(self, y, x, text, n, attr=0):
        if not (0 <= y < self.height and 0 <= x < self.width):
            raise curses.error("write outside window")
        for i, ch in enumerate(str(text)[:max(n, 0)]):
            if x + i < self.width:
                self.cells[y][x + i] = ch

    def refresh(self):
        pass

    def timeout(self, ms):
        pass

    def get_wch(self):
        self.frames.append("\n".join("".join(row) for row in self.cells))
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


class PickerLoading(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gmap-picker-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for slug, name in (("a", "alpha"), ("b", "beta")):
            (self.root / slug).mkdir()
            (self.root / slug / ".gmap.yaml").write_text(f"label: project:{slug}\nname: {name}\n")
        env = self.enterContext(patch.dict(os.environ))
        env.pop("TMUX_PANE", None)
        self.candidates = {
            "project:a": [dict(id="a-1", title="Alpha one", status="open", labels=["project:a"])],
            "project:b": [dict(id="b-1", title="Beta one", status="open", labels=["project:b"])]}
        self.errors = {}  # label -> exception its candidate read raises
        self.loop_reads, self.watch = [], False  # watch: a runner-backed sidebar exists.

        def candidate_read(root, label):
            if self.watch and not self.runner.running:
                self.loop_reads.append(label)
            if label in self.errors:
                raise self.errors[label]
            return [dict(r) for r in self.candidates[label]]
        self.read = self.enterContext(patch("gmap.tracker.candidates", side_effect=candidate_read))
        self.enterContext(patch("gmap.tracker.selected", return_value=[]))
        self.enterContext(patch(
            "gmap.sessions.status_all",
            side_effect=lambda root, ids: {i: (None, sessions.NOT_STARTED, "") for i in ids}))
        self.enterContext(patch("gmap.sessions.tmux", return_value=""))
        for name in ("mousemask", "mouseinterval", "curs_set"):
            self.enterContext(patch("gmap.sidebar.curses." + name))
        self.reset()

    def reset(self):
        self.runner, self.errors, self.snaps, self.counts, self.loop_reads = FakeRunner(), {}, [], [], []

    # -- script steps -------------------------------------------------------
    def start_pending(self):
        """A worker picks up every pending job; a started job cannot be cancelled."""
        for job, *_ in self.runner.pending:
            job.set_running_or_notify_cancel()

    def hold(self, held):
        """Keep the pending jobs back from DRAIN."""
        held.extend(self.runner.pending)
        self.runner.pending.clear()

    def complete(self, held):
        for item in held:
            self.runner.run(*item)
        held.clear()

    def snap(self):
        """Record the latest drawn frame and the candidate reads so far."""
        self.snaps.append(self.screen.frames[-1])
        self.counts.append(self.read.call_count)

    # -- helpers ------------------------------------------------------------
    def drive(self, bar, *keys, runner="default"):
        runner = self.runner if runner == "default" else runner
        self.screen = Script(runner, [*keys, "q"])
        bar.run(self.screen)

    def settled(self):
        self.watch = True
        bar = sidebar.Sidebar(self.root, "%viewer", runner=self.runner)
        self.drive(bar, DRAIN)
        self.assertEqual(self.runner.pending, [], "startup reads settle")
        return bar

    def picker_open(self, frame):
        return not frame.splitlines()[0].startswith("Galaxy Map")

    def assert_step(self, frame, step, msg=None):
        self.assertTrue(frame.splitlines()[0].startswith(step), msg or frame)

    def assert_loading(self, frame, msg="the record step shows loading… while the read is pending"):
        self.assert_step(frame, RECORD_STEP, "loading is shown on the record step")
        self.assertIn(LOADING, frame, msg)

    def assert_no_frame_shows(self, needle, msg):
        self.assertFalse(any(needle in frame for frame in self.screen.frames), msg)

    def assert_reads_off_the_loop(self):
        self.assertEqual(self.loop_reads, [], "no candidate read runs on the key/draw loop")

    # -- B3: loading, then records ------------------------------------------
    def test_record_step_shows_loading_until_the_candidate_read_completes(self):
        bar = self.settled()
        self.drive(bar, "n", self.snap, ENTER, self.snap, self.snap, DRAIN, self.snap)
        topics, loading, still, loaded = self.snaps
        self.assert_step(topics, TOPIC_STEP, "n opens the picker")
        self.assertIn("a/", topics)
        self.assertIn("b/", topics)
        self.assertEqual(self.counts[:3], [0, 0, 0], "no candidate read completes before DRAIN")
        for frame in (loading, still):
            self.assert_loading(frame)
            self.assertNotIn("Alpha one", frame)
            self.assertNotIn("No matching records", frame, "pending is not an empty result")
        self.assert_step(loaded, RECORD_STEP)
        self.assertIn("Alpha one", loaded, "the records replace loading… once the read completes")
        self.assertNotIn(LOADING, loaded)
        self.read.assert_any_call(self.root, "project:a")
        self.assert_reads_off_the_loop()

    def test_loaded_records_can_be_chosen(self):
        bar = self.settled()
        self.drive(bar, "n", ENTER, DRAIN, ENTER, self.snap, ESC, ESC, ESC)
        self.assertIn("a-1 Alpha one", self.snaps[0], "Enter on a loaded record reaches the harness step")
        self.assertIn("c Claude", self.snaps[0])
        self.assert_reads_off_the_loop()

    def test_empty_candidate_result_shows_no_matching_records(self):
        self.candidates["project:a"] = []
        bar = self.settled()
        self.drive(bar, "n", ENTER, self.snap, DRAIN, self.snap)
        loading, loaded = self.snaps
        self.assert_loading(loading)
        self.assert_step(loaded, RECORD_STEP, "an empty result stays on the record step")
        self.assertIn("No matching records", loaded)
        self.assertNotIn(LOADING, loaded, "an empty result ends loading…")
        self.assert_reads_off_the_loop()

    def test_failed_candidate_read_shows_its_error_in_the_picker(self):
        for error in (OSError("candidates down"), ValueError("tracker: bad candidates")):
            with self.subTest(error=type(error).__name__):
                self.reset()
                bar = self.settled()
                self.errors["project:a"] = error
                self.drive(bar, "n", ENTER, self.snap, DRAIN, self.snap, ESC, ESC, self.snap)
                loading, failed, closed = self.snaps
                self.assert_loading(loading)
                self.assertTrue(self.picker_open(failed), "the picker stays open on a failed read")
                self.assertIn(str(error), failed, "the failed read's error is shown in the picker")
                self.assertNotIn(LOADING, failed, "a failed read is no longer loading")
                self.assertFalse(self.picker_open(closed), "Esc still leaves the picker after a failure")
                self.assert_reads_off_the_loop()

    # -- gmap-43: a failed read stays visible across the title-step Esc -------
    def test_failed_read_stays_visible_after_the_title_step_esc(self):
        for remap in (None, "*"):
            for error in (OSError("candidates down"), ValueError("tracker: bad candidates")):
                with self.subTest(error=type(error).__name__, remap=remap):
                    self.reset()
                    keys, registry, warnings = sidebar.harnesses.load()
                    if remap is not None:
                        keys = dict(keys, create=remap)
                    load = patch("gmap.sidebar.harnesses.load",
                                 return_value=(keys, registry, warnings)) if remap else nullcontext()
                    with load:
                        bar = self.settled()
                        self.errors["project:a"] = error
                        create = bar.key_map["create"]
                        # The effective create key advances record -> title while the read is loading; the
                        # failed read then leaves the title step showing its error, and
                        # Esc back to the record step must keep that error visible.
                        self.drive(bar, "n", ENTER, create, self.snap, DRAIN, self.snap, ESC, self.snap)
                    loading, failed, at_record = self.snaps
                    self.assert_step(loading, "New: title", f"{create!r} advances before the read completes")
                    self.assertNotIn(LOADING, failed, "the finished read ends loading…")
                    self.assertIn(str(error), failed, "the failure shows on the title step")
                    self.assertIn(str(error), at_record, "the failure stays visible on the frame after Esc")
                    self.assert_step(at_record, RECORD_STEP, "that frame is the record step")
                    self.assert_reads_off_the_loop()

    # -- B3: Esc while loading -----------------------------------------------
    def test_esc_while_loading_returns_to_the_topic_list(self):
        for started in (False, True):
            with self.subTest(abandoned_read_started=started):
                self.reset()
                bar = self.settled()
                held = []
                begin = self.start_pending if started else (lambda: None)
                self.drive(bar, "n", ENTER, begin, self.snap, ESC, lambda: self.hold(held), self.snap,
                           lambda: self.complete(held), DRAIN, self.snap, ESC, self.snap)
                loading, topics, later, closed = self.snaps
                self.assert_loading(loading)
                self.assert_step(topics, TOPIC_STEP, "Esc while loading returns to the topic list (FR 18, J10)")
                self.assertIn("a/", topics)
                self.assertIn("b/", topics)
                self.assertNotIn(LOADING, topics, "the topic list is not loading")
                self.assert_step(later, TOPIC_STEP, "the abandoned read's late result does not reopen the record step")
                self.assertNotIn(LOADING, later)
                self.assertFalse(self.picker_open(closed), "a second Esc closes the picker (J10)")
                self.assert_no_frame_shows("Alpha one", "the abandoned topic's records never appear in any frame")
                self.assert_reads_off_the_loop()

    # -- B3a: an abandoned topic's result is discarded -----------------------
    def test_late_result_for_an_abandoned_topic_is_not_shown(self):
        for started in (False, True):
            with self.subTest(abandoned_read_started=started):
                self.reset()
                bar = self.settled()
                held = []  # The abandoned read is held until the chosen topic's read completes.
                begin = self.start_pending if started else (lambda: None)
                # FR 17 allows deferring the chosen topic's read until the abandoned
                # one finishes; the first DRAIN runs it only if it was pending.
                b_ran = []
                ran = lambda: b_ran.append(call(self.root, "project:b") in self.read.call_args_list)
                self.drive(bar, "n", ENTER, begin, ESC, lambda: self.hold(held), "j", ENTER, self.snap,
                           DRAIN, ran, self.snap, lambda: self.complete(held), DRAIN, self.snap)
                loading, loaded, after_late = self.snaps
                self.assert_loading(loading, "the second topic's record step is loading")
                if b_ran == [True]:
                    self.assertIn("Beta one", loaded, "the chosen topic's records are shown")
                self.assertTrue(self.picker_open(after_late), "a late abandoned result leaves the picker open")
                self.assertIn("Beta one", after_late, "the chosen topic's records stay shown")
                self.assertNotIn(LOADING, after_late)
                self.assert_no_frame_shows("Alpha one", "the abandoned topic's records never appear in any frame")
                self.read.assert_any_call(self.root, "project:b")
                self.assert_reads_off_the_loop()

    def check_abandoned_result_while_chosen_topic_loads(self, abandoned):
        """Script n, Enter, [start], Esc, j, Enter; the abandoned read completes
        while the chosen topic's read is held, then the chosen read completes."""
        for started in (False, True):
            with self.subTest(abandoned_read_started=started):
                self.reset()
                self.errors.update(abandoned)
                bar = self.settled()
                held_a, held_b = [], []
                begin = self.start_pending if started else (lambda: None)
                self.drive(bar, "n", ENTER, begin, ESC, lambda: self.hold(held_a), "j", ENTER, self.snap,
                           lambda: self.hold(held_b), lambda: self.complete(held_a), DRAIN, self.snap,
                           lambda: self.complete(held_b), DRAIN, self.snap)
                loading, after_late, loaded = self.snaps
                self.assert_loading(loading, "the second topic's record step is loading")
                self.assertTrue(self.picker_open(after_late), "a late abandoned result leaves the picker open")
                self.assertNotIn("No matching records", after_late,
                                 "a late abandoned result does not end loading… as an empty result")
                self.assertTrue(LOADING in after_late or "Beta one" in after_late,
                                "after the abandoned result the chosen topic shows loading… or its own records")
                self.assert_step(loaded, RECORD_STEP)
                self.assertIn("Beta one", loaded, "the chosen topic's records are shown")
                self.assertNotIn(LOADING, loaded)
                self.assert_no_frame_shows("Alpha one", "the abandoned topic's records never appear in any frame")
                for error in abandoned.values():
                    self.assert_no_frame_shows(str(error), "the abandoned read's error never appears")
                self.read.assert_any_call(self.root, "project:b")
                self.assert_reads_off_the_loop()

    def test_abandoned_result_arriving_while_the_chosen_topic_loads_is_not_shown(self):
        self.check_abandoned_result_while_chosen_topic_loads({})

    def test_failed_abandoned_read_does_not_end_the_chosen_topics_loading(self):
        self.check_abandoned_result_while_chosen_topic_loads({"project:a": OSError("alpha candidates down")})

    # -- B10: no runner keeps the synchronous picker -------------------------
    def test_sidebar_without_runner_reads_candidates_synchronously(self):
        for kwargs in ({}, {"runner": None}):
            with self.subTest(kwargs=kwargs):
                self.snaps, self.counts = [], []
                calls = self.read.call_count
                bar = sidebar.Sidebar(self.root, "%viewer", **kwargs)
                self.drive(bar, "n", ENTER, self.snap, runner=None)
                self.assertEqual(self.counts, [calls + 1], "Enter on a topic reads its candidates at once")
                self.assertIn("Alpha one", self.snaps[0], "the very next frame shows the records")
                self.assertNotIn(LOADING, self.snaps[0])

    def test_sidebar_without_runner_shows_candidate_error_at_once(self):
        self.errors["project:a"] = OSError("candidates down")
        bar = sidebar.Sidebar(self.root, "%viewer")
        self.drive(bar, "n", ENTER, self.snap, ESC, self.snap, runner=None)
        failed, closed = self.snaps
        self.assertIn("candidates down", failed)
        self.assert_step(failed, TOPIC_STEP, "as before, a failed read keeps the picker at the topic step")
        self.assertNotIn(LOADING, failed)
        self.assertFalse(self.picker_open(closed))
