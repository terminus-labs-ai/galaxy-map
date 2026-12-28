"""FR 20-22, 24: background picker writes with starting rows, driven through
the Sidebar(root, viewer, runner) constructor input (B6b, B7a, B8b, B10).

B6b: a launch that fails after its write succeeded removes the starting row
and reports the launch error; the record keeps gmap:show.  B7a: Esc at the
harness step while the create runs launches nothing; the create still
completes.  B8b: a read that started before a starting row's write or launch
completed never removes that starting row.  B10: a sidebar without a runner
writes and launches inside the key handler, as before.

The step runner below runs submitted work only when the test says.  A begun
job has already run its work on the "worker" but not yet reported, so it can
no longer be cancelled, as on a real ThreadPoolExecutor worker.  It fails the
test when a tracker write is submitted while another one is still pending
(FR 21).  Boundaries substituted: the tracker read, candidate read, select,
create and hide writes, the batched tmux state read, the launch, other tmux
commands, colour support and the curses terminal.  Manifest discovery runs on
a temporary root."""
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

ENTER, ESC = 10, 27
WRITES = ("select", "create", "hide")


class StepRunner:
    """Executor-shaped runner whose work runs only when the test completes it."""
    def __init__(self, kinds):
        self.kinds, self.pending, self.begun = kinds, [], {}

    def kind(self, fn):
        for name, target in self.kinds.items():
            if fn is target:
                return name
        name = getattr(fn, "__name__", "")
        return {"fetch": "tracker", "fetch_states": "tmux", "<lambda>": "create"}.get(name, name)

    def submit(self, fn, /, *args, **kwargs):
        if self.kind(fn) in WRITES and any(self.kind(item[1]) in WRITES for item in self.pending):
            raise AssertionError("a tracker write was submitted while an earlier write was pending")
        job = Job()
        self.pending.append((job, fn, args, kwargs))
        return job

    def item(self, kind):
        return next(item for item in self.pending if self.kind(item[1]) == kind)

    def begin(self, kind):
        """Run the oldest pending job of this kind now; it reports later."""
        job, fn, args, kwargs = self.item(kind)
        if not job.set_running_or_notify_cancel():
            raise AssertionError("the job to begin was already cancelled")
        try:
            self.begun[job] = (True, fn(*args, **kwargs))
        except BaseException as exc:
            self.begun[job] = (False, exc)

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

    def finish(self, kind):
        self.report(self.item(kind))

    def finish_all(self):
        for item in list(self.pending):
            self.report(item)

    def shutdown(self, wait=True, *, cancel_futures=False):
        pass


def text(frame):
    return "\n".join(line(frame, y) for y in range(len(frame)))


class PickerWrites(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gmap-pw-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "a").mkdir()
        (self.root / "a" / ".gmap.yaml").write_text("label: project:a\nname: alpha\n")
        env = self.enterContext(patch.dict(os.environ))
        env.pop("TMUX_PANE", None)
        self.records = [
            dict(id="work-a", title="Exited A", status="open", labels=["gmap:show", "project:a"]),
            dict(id="work-c", title="Hidden C", status="open", labels=["project:a"]),
        ]
        self.states = {"work-a": "Exited"}
        self.launch_error = None

        def tracker_read(root):
            return [copy.deepcopy(r) for r in self.records if "gmap:show" in r["labels"]]

        def tmux_read(root, ids):
            out = {}
            for i in ids:
                state = self.states.get(i, sessions.NOT_STARTED)
                session = None if state == sessions.NOT_STARTED else dict(
                    name="$" + i, pane="%" + i, state=state, pid="1",
                    workspace=str(self.root), harness="claude")
                out[i] = (session, state, "")
            return out

        def candidates(root, label):
            return [copy.deepcopy(r) for r in self.records if r["id"] == "work-c"]

        def select(root, work_id):
            next(r for r in self.records if r["id"] == work_id)["labels"].append("gmap:show")

        def create(root, title, label, id_prefix=None):
            record = dict(id="work-n", title=title, status="open",
                          labels=[label, "gmap:show", "gmap:session"])
            self.records.append(record)
            return copy.deepcopy(record)

        def launch(root, record, folder, harness, agent=None):
            if self.launch_error:
                raise ValueError(self.launch_error)
            self.states[record["id"]] = "Alive"
            return dict(name="$" + record["id"], pane="%" + record["id"], state="Alive", pid="1",
                        workspace=str(self.root), harness=harness)

        self.tracker_read = self.enterContext(patch("gmap.tracker.selected", side_effect=tracker_read))
        self.enterContext(patch("gmap.sessions.status_all", side_effect=tmux_read))
        self.enterContext(patch("gmap.sessions.tmux", return_value=""))
        self.candidates = self.enterContext(patch("gmap.tracker.candidates", side_effect=candidates))
        self.select = self.enterContext(patch("gmap.tracker.select", side_effect=select))
        self.create = self.enterContext(patch("gmap.tracker.create", side_effect=create))
        self.hide = self.enterContext(patch("gmap.tracker.hide"))
        self.launch = self.enterContext(patch("gmap.sessions.launch", side_effect=launch))
        for target, kwargs in [
                ("has_colors", dict(return_value=True)), ("start_color", {}),
                ("use_default_colors", {}), ("init_pair", {}),
                ("color_pair", dict(side_effect=lambda n: n << 8)),
                ("mousemask", {}), ("mouseinterval", {}), ("curs_set", {})]:
            self.enterContext(patch("gmap.sidebar.curses." + target, **kwargs))
        self.enterContext(patch.object(curses, "COLORS", 256, create=True))
        self.runner = StepRunner(dict(select=self.select, hide=self.hide,
                                      candidates=self.candidates, launch=self.launch))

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
        self.assertEqual([r["record"]["id"] for r in bar.rows], ["work-a"])
        return bar

    def step(self, action, kind):
        return lambda screen: getattr(self.runner, action)(kind)

    def to_record_step(self):
        """n, choose the topic, complete its candidate read: the record step."""
        return ("n", ENTER, self.step("finish", "candidates"))

    def row(self, bar, work_id):
        return next((r for r in bar.all_rows if r["record"]["id"] == work_id), None)

    # -- B6b: a launch that fails after its write succeeded -----------------
    def test_b6b_failed_launch_after_write_removes_starting_row_and_keeps_label(self):
        """B6b: the starting row is removed, the launch error is reported and
        the record keeps gmap:show (no remove-label or other write)."""
        bar = self.settled()
        self.launch_error = "launch: native harness unavailable"
        seen = []
        screen = self.drive(
            bar, *self.to_record_step(), ENTER, "c",
            lambda screen: seen.append("starting…" in text(screen.frames[-1])),
            self.step("finish", "select"), lambda screen: None,
            self.step("finish", "launch"), lambda screen: None,
            lambda screen: seen.append(text(screen.frames[-1])), DRAIN)
        self.assertEqual(seen[0], True, "the starting row shows before the write completes")
        self.assertNotIn("starting…", seen[1], "the failed launch removes the starting row")
        self.assertIn("launch: native harness unavailable", seen[1], "the launch error is reported")
        self.select.assert_called_once_with(self.root, "work-c")
        self.launch.assert_called_once()
        self.hide.assert_not_called()
        self.assertIn("gmap:show", self.records[1]["labels"], "the record keeps gmap:show")
        row = self.row(bar, "work-c")
        self.assertIsNotNone(row, "the record, still selected, returns as an ordinary row")
        self.assertNotIn("starting", row)
        self.assertEqual(row["state"], sessions.NOT_STARTED)
        self.assertNotIn("starting…", text(screen.frames[-1]))

    # -- B7a: Esc at the harness step while the create runs -----------------
    def test_b7a_esc_while_create_runs_launches_nothing_and_create_completes(self):
        """B7a: Esc at the harness step while the create runs (queued, or begun
        on the worker so it cannot be cancelled) launches nothing; the create
        still completes."""
        for begun in (False, True):
            with self.subTest(begun=begun):
                self.records[:] = [r for r in self.records if r["id"] != "work-n"]
                self.create.reset_mock()
                self.launch.reset_mock()
                bar = self.settled()
                jobs, harness = [], []
                before = [self.step("begin", "create")] if begun else []
                screen = self.drive(
                    bar, *self.to_record_step(), "+", *"Fresh idea", ENTER,
                    lambda screen: harness.append(text(screen.frames[-1])),
                    lambda screen: jobs.append(self.runner.item("create")[0]),
                    *before, ESC, self.step("finish", "create"), DRAIN, ESC, ESC, DRAIN)
                self.assertIn("New: harness", harness[0], "Enter moves to the harness step at once")
                self.assertIn("Fresh idea", harness[0])
                self.create.assert_called_once_with(self.root, "Fresh idea", "project:a",
                                                    id_prefix="a")
                self.assertFalse(jobs[0].cancelled(), "the create is never cancelled")
                self.assertIn("work-n", [r["id"] for r in self.records], "the create completes")
                self.launch.assert_not_called()
                self.assertFalse(any("starting…" in text(f) for f in screen.frames))
                self.assertEqual(self.runner.pending, [])

    # -- B8b: stale reads never remove a starting row ------------------------
    def test_b8b_reads_started_before_write_or_launch_completed_keep_starting_row(self):
        """B8b: a tracker read begun before the add-label write completed, and a
        tmux-state read begun before the launch completed, both apply without
        removing the starting row; only a tmux read requested after the launch
        completed replaces it with the live row."""
        bar = self.settled()
        marks = {}

        def mark(name):
            return lambda screen: marks.__setitem__(name, len(screen.frames))

        screen = self.drive(
            bar, "r", self.step("begin", "tracker"),  # A tracker read sees no work-c yet.
            *self.to_record_step(), ENTER, "c", mark("start"),
            self.step("finish", "tracker"), lambda screen: None,  # The stale read lands.
            self.step("finish", "tmux"), lambda screen: None,
            self.step("finish", "select"), lambda screen: None,  # Write done; read + launch queued.
            self.step("finish", "tracker"), lambda screen: None,
            self.step("begin", "tmux"),  # This tmux read starts before the launch completes.
            self.step("finish", "launch"), lambda screen: None,
            self.step("finish", "tmux"), lambda screen: None, mark("stale tmux applied"),
            self.step("finish", "tmux"), lambda screen: None, mark("fresh tmux applied"), DRAIN)
        for i in range(marks["start"], marks["stale tmux applied"] + 1):
            self.assertIn("(starting…)", text(screen.frames[i]), f"frame {i} keeps the starting row")
        self.assertEqual(self.tracker_read.call_count, 3, "startup, the stale r read and the post-write read")
        final = text(screen.frames[marks["fresh tmux applied"]])
        self.assertNotIn("starting…", final, "a read after the launch replaces the starting row")
        row = self.row(bar, "work-c")
        self.assertEqual((row["state"], "starting" in row), ("Alive", False))
        self.assertEqual(bar.selected()["record"]["id"], "work-c")

    # -- FR 21 (gmap-11 G1 note): one write queue ----------------------------
    def test_select_write_queues_behind_a_pending_hide(self):
        """B6 with FR 21: the add-label write runs only after an earlier hide
        write completes (the runner fails on two pending writes)."""
        bar = self.settled()
        order = []
        self.hide.side_effect = lambda root, work_id: order.append(("hide", work_id))
        select = self.select.side_effect
        self.select.side_effect = lambda root, work_id: (order.append(("select", work_id)),
                                                         select(root, work_id))
        self.drive(bar, "h", *self.to_record_step(), ENTER, "c",
                   lambda screen: self.assertEqual(order, [], "writes run off the loop"),
                   self.step("finish", "hide"), lambda screen: None, DRAIN)
        self.assertEqual(order, [("hide", "work-a"), ("select", "work-c")])
        self.launch.assert_called_once()

    # -- B10: no runner keeps the synchronous picker writes ------------------
    def test_b10_sidebar_without_runner_writes_and_launches_in_the_key_handler(self):
        """B10: without a runner, select then launch, and create, finish inside
        the key handler; no starting row is shown."""
        for keys, write in (((ENTER, "c"), self.select), (("+", *"Sync idea", ENTER, "c"), self.create)):
            with self.subTest(write=write is self.create):
                self.launch.reset_mock()
                bar = sidebar.Sidebar(self.root, "%viewer")
                calls = []
                screen = Script(None, ["n", ENTER, *keys,
                                       lambda: calls.append((write.call_count, self.launch.call_count)),
                                       "q"], height=24)
                bar.run(screen)
                self.assertEqual(calls, [(1, 1)], "the write and the launch finished in the handler")
                self.assertFalse(any("starting…" in text(f) for f in screen.frames))
