"""FR 19, 21, 22: the background write queue for hide, driven through the
Sidebar(root, viewer, runner) constructor input (B5a, B8, B10).

B5a: a failed hide with another hide queued behind it undoes only its own
change, the queued write still runs, and the red error shows, after the
modal closes when one is open.  B8: writes run one at a time in issue order,
and a tracker read that started before a write completed never restores the
hidden row.  B10: a sidebar without a runner hides synchronously, as before.
gmap-44: the message line turns red while a failure is displayed and a later
non-failure message with the identical text renders plain until the next failure.

The step runner below runs submitted work only when the test says.  A begun
job has already run its work on the "worker" but not yet reported, so it can
no longer be cancelled, as on a real ThreadPoolExecutor.  It fails the test
when a write is submitted while another write is still pending.  Boundaries
substituted: the tracker read (``tracker.selected``), the hide write
(``tracker.hide``), the batched tmux state read, other tmux commands, colour
support and the curses terminal.  Manifest discovery runs on a temporary root."""
import copy
import curses
import os
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import call, patch

from tests.unit.test_background_reads import DRAIN, Job, Script
from tests.unit.test_row_format import line
from gmap import sessions, sidebar

ESC = 27


class StepRunner:
    """Executor-shaped runner whose work runs only when the test completes it."""
    def __init__(self, write):
        self.write, self.pending, self.begun = write, [], {}

    def submit(self, fn, /, *args, **kwargs):
        if fn is self.write and any(item[1] is self.write for item in self.pending):
            raise AssertionError("a write was submitted while an earlier write was pending")
        job = Job()
        self.pending.append((job, fn, args, kwargs))
        return job

    def begin_read(self):
        """Run the oldest pending tracker read now and report it later."""
        job, fn, args, kwargs = next(item for item in self.pending
                                     if getattr(item[1], "__name__", "") == "fetch")
        if not job.set_running_or_notify_cancel():
            raise AssertionError("the read to begin was already cancelled")
        try:
            self.begun[job] = (True, fn(*args, **kwargs))
        except BaseException as exc:
            self.begun[job] = (False, exc)
        return self.begun[job][1]

    def report(self, item):
        self.pending.remove(item)
        job, fn, args, kwargs = item
        if job not in self.begun:
            if not job.set_running_or_notify_cancel():
                return  # Cancelled by the sidebar before it started.
            try:
                self.begun[job] = (True, fn(*args, **kwargs))
            except BaseException as exc:  # The failure travels in the future.
                self.begun[job] = (False, exc)
        ok, value = self.begun.pop(job)
        job.set_result(value) if ok else job.set_exception(value)

    def finish_write(self):
        self.report(next(item for item in self.pending if item[1] is self.write))

    def finish_reads(self):
        for item in [item for item in self.pending if item[1] is not self.write]:
            self.report(item)

    def finish_all(self):
        for item in list(self.pending):
            self.report(item)

    def shutdown(self, wait=True, *, cancel_futures=False):
        pass


def text(frame):
    return "\n".join(line(frame, y) for y in range(len(frame)))


class BackgroundWrites(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gmap-bgw-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "a").mkdir()
        (self.root / "a" / ".gmap.yaml").write_text("label: project:a\nname: alpha\n")
        env = self.enterContext(patch.dict(os.environ))
        env.pop("TMUX_PANE", None)
        self.records = [dict(id=f"work-{k}", title=title, status="open", labels=[])
                        for k, title in (("a", "Target A"), ("b", "Target B"), ("c", "Live C"))]
        self.reset()
        states = {"work-a": "Exited", "work-b": "Exited", "work-c": "Alive"}
        self.denied = set()

        def tracker_read(root):
            return [copy.deepcopy(r) for r in self.records if "gmap:show" in r["labels"]]

        def tmux_read(root, ids):
            return {i: (dict(name="$" + i, pane="%" + i, state=states[i], pid="1",
                             workspace=str(self.root), harness="claude"), states[i], "")
                    for i in ids}

        def hide(root, work_id):
            if work_id in self.denied:
                raise ValueError(f"tracker: live write failed: denied {work_id}")
            record = next(r for r in self.records if r["id"] == work_id)
            record["labels"].remove("gmap:show")

        self.tracker_read = self.enterContext(patch("gmap.tracker.selected", side_effect=tracker_read))
        self.enterContext(patch("gmap.sessions.status_all", side_effect=tmux_read))
        self.enterContext(patch("gmap.sessions.tmux", return_value=""))
        self.hide = self.enterContext(patch("gmap.tracker.hide", side_effect=hide))
        self.pairs = {}
        for target, kwargs in [
                ("has_colors", dict(return_value=True)), ("start_color", {}),
                ("use_default_colors", {}),
                ("init_pair", dict(side_effect=lambda n, fg, bg: self.pairs.__setitem__(n, fg))),
                ("color_pair", dict(side_effect=lambda n: n << 8)),
                ("mousemask", {}), ("mouseinterval", {}), ("curs_set", {})]:
            self.enterContext(patch("gmap.sidebar.curses." + target, **kwargs))
        self.enterContext(patch.object(curses, "COLORS", 256, create=True))
        self.runner = StepRunner(self.hide)

    def reset(self):
        """Every record selected, as before a subtest's hides."""
        for record in self.records:
            record["labels"] = ["gmap:show", "project:a"]

    def drive(self, bar, *keys):
        """Run the loop; keys may be callables taking the screen (observe or act)."""
        screen = Script(self.runner, [], height=24)
        screen.keys = [(lambda key=key: key(screen)) if callable(key) else key
                       for key in keys] + ["q"]
        bar.run(screen)
        return screen

    def settled(self):
        bar = sidebar.Sidebar(self.root, "%viewer", runner=self.runner)
        self.drive(bar, DRAIN)
        self.assertEqual(self.ids(bar), ["work-a", "work-b", "work-c"])
        self.assertEqual(bar.selected()["record"]["id"], "work-a")
        return bar

    def ids(self, bar):
        return [row["record"]["id"] for row in bar.rows]

    def red(self, frame, message):
        """The message is shown and every one of its cells is red."""
        y = next((y for y in range(len(frame)) if message in line(frame, y)), None)
        if y is None:
            return False
        start = line(frame, y).index(message)
        colours = {self.pairs.get((attr & curses.A_COLOR) >> 8)
                   for _, attr in frame[y][start:start + len(message)]}
        return colours == {curses.COLOR_RED}

    # -- B5a: a failure undoes only its own change; later writes still run --
    def test_failed_hide_undoes_only_itself_and_the_queued_hide_still_runs(self):
        error = "denied work-a"
        for name, open_keys, close_keys in (("no modal", (), ()), ("keys panel", ("?",), ("?",)),
                                            ("picker", ("n",), (ESC,))):
            with self.subTest(name):
                self.reset()
                self.hide.reset_mock()
                self.denied = {"work-a"}
                bar = self.settled()
                during = []

                def observe(screen):
                    frame = screen.frames[-1]
                    during.append(([r["record"]["id"] for r in bar.all_rows], error in text(frame)))

                screen = self.drive(
                    bar, "h", "h",
                    lambda screen: self.assertEqual(self.hide.call_count, 0, "writes run off the loop"),
                    *open_keys, DRAIN, observe, *close_keys, lambda screen: None)
                self.assertEqual(self.hide.call_args_list, [call(self.root, "work-a"), call(self.root, "work-b")],
                                 "the hide queued behind the failed one still runs, in issue order")
                self.assertEqual(self.ids(bar), ["work-a", "work-c"], "only the failed hide is undone")
                self.assertEqual(bar.selected()["record"]["id"], "work-c",
                                 "the selection does not move when the row returns")
                rows, shown = during[0]
                self.assertIn("work-a", rows, "the failure undoes at once")
                self.assertNotIn("work-b", rows)
                if open_keys:
                    self.assertFalse(shown, "the error waits for the modal to close")
                self.assertTrue(self.red(screen.frames[-1], error), "the red error shows")

    # -- B8: one write at a time, in issue order ---------------------------
    def test_hide_writes_run_one_at_a_time_in_issue_order(self):
        bar = self.settled()
        order = []
        self.hide.side_effect = lambda root, work_id: order.append(work_id)
        pending = lambda: sum(item[1] is self.hide for item in self.runner.pending)
        counts = []

        def finish_first(screen):
            self.runner.finish_write()
            counts.append(pending())

        self.drive(bar, "h", "h", lambda screen: counts.append(pending()), finish_first,
                   lambda screen: counts.append(pending()), DRAIN)
        self.assertEqual(counts, [1, 0, 1], "the second write starts only after the first completes")
        self.assertEqual(order, ["work-a", "work-b"])

    # -- B8: a read that started before the write completed is stale -------
    def test_read_started_before_the_write_completed_never_restores_the_hidden_row(self):
        for when in ("after the write completes", "while the write is pending"):
            with self.subTest(when):
                self.reset()
                bar = self.settled()
                stale = []
                begin = lambda screen: stale.append(self.runner.begin_read())
                if when == "after the write completes":
                    steps = (lambda screen: self.runner.finish_write(), lambda screen: None,
                             lambda screen: self.runner.finish_reads())
                else:
                    steps = (lambda screen: self.runner.finish_reads(), lambda screen: None,
                             lambda screen: self.runner.finish_reads(), lambda screen: None)
                screen = self.drive(bar, "r", begin, "h", *steps, DRAIN)
                self.assertIn("work-a", [row["record"]["id"] for row in stale[0][0]],
                              "the stale read saw the row before the hide")
                hidden = next(i for i, frame in enumerate(screen.frames) if "Target A" not in text(frame))
                self.assertFalse(any("Target A" in text(frame) for frame in screen.frames[hidden:]),
                                 "no frame after the hide shows the hidden row")
                self.assertNotIn("work-a", self.ids(bar))
                self.assertEqual(self.runner.pending, [])

    # -- gmap-44: a non-failure message identical to a failure's text -------
    def test_identical_text_after_a_failure_renders_plain_until_the_next_failure(self):
        self.reset()
        self.denied = {"work-a", "work-b", "work-c"}  # every hide write fails
        self.hide.reset_mock()
        bar = self.settled()
        # A failed hide makes collect() display its failure in red; then an
        # ordinary non-failure message whose text is identical to that
        # failure's is assigned exactly as the production non-failure sites
        # assign it; then a fresh failure with the identical text displays
        # again.  Every transition runs through production code — no test
        # statement touches the flag — and each frame is one production
        # draw.  After the first undo work-b is selected and hidden, so a
        # third failure with the same text follows the plain frame.
        error = "denied work-a"
        screen = self.drive(bar, "h", DRAIN,
                            lambda s: setattr(bar, "message", error) or None,
                            DRAIN, "h", "h", DRAIN, DRAIN)
        self.assertEqual(self.hide.call_count, 3, "the three hides ran")
        shown = [error in text(frame) for frame in screen.frames]
        reds = [self.red(frame, error) for frame in screen.frames]
        self.assertIn(error, text(screen.frames[2]), "the failure shows")
        self.assertTrue(reds[2], "the failure renders red")
        frames = [(i, red) for i, red in enumerate(reds) if shown[i]]
        self.assertEqual([red for _, red in frames[:4]], [True, True, False, False],
                         "the first frames show the failure in red and the next frames, "
                         "drawing the identical text of the non-failure assignment, are "
                         "not red: assigning an ordinary message cleared the failure state")
        fresh = next((i for i, red in frames if red and i > frames[3][0]), None)
        self.assertIsNotNone(fresh, "a fresh failure renders red again")
    # -- B10: no runner keeps the synchronous hide -------------------------
    def test_sidebar_without_runner_hides_synchronously(self):
        for failing in (False, True):
            with self.subTest(failing=failing):
                self.reset()
                self.denied = {"work-a"} if failing else set()
                self.hide.reset_mock()
                bar = sidebar.Sidebar(self.root, "%viewer")
                reads = self.tracker_read.call_count
                screen = Script(None, ["h", "q"], height=24)
                bar.run(screen)
                self.hide.assert_called_once_with(self.root, "work-a")
                if failing:
                    self.assertIn("Target A", text(screen.frames[1]), "a failed write keeps the row")
                    self.assertIn("denied work-a", text(screen.frames[1]))
                else:
                    self.assertGreater(self.tracker_read.call_count, reads, "the hide re-reads at once")
                    self.assertNotIn("Target A", text(screen.frames[1]), "the next frame has no row")
