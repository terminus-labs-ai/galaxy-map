"""gmap-1: beads created by gmap take the topic's next <prefix>-<N>
explicitly (BEADS-CONVENTIONS Rule 1b), never an auto-generated ID.

Boundaries substituted: the tracker (fixed bd responses per subcommand, plus
a capture of every argv bd received).  The picker creation path runs the real
tracker.create against those fixed responses."""
import json
from concurrent.futures import Future
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from gmap import sidebar, tracker

OPEN_VIEW = "open,in_progress,blocked,deferred,pinned"


def recording_invoke(records, candidates=(), fail_list=None):
    """An invoke fake answering each bd subcommand: `context` for verify, the
    --all list (next-ID computation) from records, the label-filtered list
    (candidates) from candidates, and create as an echo of its argv.  Every
    argv is recorded in order."""
    calls = []

    def fake(root, *args, readonly=True):
        calls.append(args)
        if args[0] == "context":
            return dict(beads_dir=str(tracker.beads_dir(root)), is_redirected=False)
        if args[0] == "list":
            if fail_list is not None:
                raise ValueError(f"tracker: live read failed: {fail_list}")
            return records if "--all" in args else list(candidates)
        if args[0] == "create":
            return dict(id=args[args.index("--id") + 1] if "--id" in args else "auto-1",
                        title=args[args.index("create") + 1],
                        status="open", issue_type=args[args.index("-t") + 1],
                        labels=args[args.index("-l") + 1].split(","))
        raise AssertionError("unexpected bd call: " + repr(args))

    return fake, calls


class NextId(TestCase):
    """tracker.next_id: the next free <prefix>-<N> the tracker can see."""

    def setUp(self):
        self.root = "/somewhere/root"

    def test_next_free_is_one_after_the_highest_existing_number(self):
        records = [dict(id="a-1", title="A", status="open", labels=[]),
                   dict(id="a-3", title="C", status="in_progress", labels=[]),
                   dict(id="work-a", title="W", status="open", labels=[]),
                   dict(id="a-2", title="B", status="closed", labels=[])]
        fake, calls = recording_invoke(records)
        with patch("gmap.tracker.invoke", side_effect=fake):
            self.assertEqual(tracker.next_id(self.root, "a"), "a-4")
        self.assertEqual(calls, [("list", "--all", "--flat", "--limit", "0")])

    def test_the_highest_number_wins_over_order_and_padding(self):
        records = [dict(id="a-9", title="Nine", status="open", labels=[]),
                   dict(id="a-03", title="Padded", status="open", labels=[]),
                   dict(id="a-x", title="Not numeric", status="open", labels=[]),
                   dict(id="ab-12", title="Other prefix", status="open", labels=[])]
        fake, _ = recording_invoke(records)
        with patch("gmap.tracker.invoke", side_effect=fake):
            self.assertEqual(tracker.next_id(self.root, "a"), "a-10")

    def test_no_matching_record_starts_at_one(self):
        fake, _ = recording_invoke([])
        with patch("gmap.tracker.invoke", side_effect=fake):
            self.assertEqual(tracker.next_id(self.root, "a"), "a-1")

    def test_blank_prefix_names_the_cause_instead_of_an_id(self):
        with self.assertRaisesRegex(ValueError, "no manifest id_prefix"):
            tracker.next_id(self.root, "   ")

    def test_unreadable_records_fail_instead_of_an_auto_id(self):
        fake, _ = recording_invoke([], fail_list="database locked")
        with patch("gmap.tracker.invoke", side_effect=fake):
            with self.assertRaisesRegex(ValueError, "tracker: live read failed: database locked"):
                tracker.next_id(self.root, "a")


class CreateExplicitId(TestCase):
    """tracker.create passes the computed ID explicitly to bd create."""

    def setUp(self):
        self.root = "/somewhere/root"
        self.records = [dict(id="a-3", title="Three", status="closed", labels=[])]

    def test_create_passes_the_next_topic_id_explicitly(self):
        fake, calls = recording_invoke(self.records)
        with patch("gmap.tracker.invoke", side_effect=fake):
            record = tracker.create(self.root, "Title", "project:a", id_prefix="a")
        self.assertEqual(record["id"], "a-4")
        self.assertEqual(calls[-1], ("create", "Title", "--id", "a-4", "-t", "task",
                                     "-l", "project:a,gmap:show,gmap:session"))

    def test_create_fails_when_the_next_id_cannot_be_determined(self):
        fake, _ = recording_invoke(self.records, fail_list="database locked")
        with patch("gmap.tracker.invoke", side_effect=fake):
            with self.assertRaisesRegex(ValueError, "tracker: live read failed"):
                tracker.create(self.root, "Title", "project:a", id_prefix="a")

    def test_create_without_a_prefix_passes_no_explicit_id(self):
        # Direct callers without a topic prefix keep the legacy auto-ID; the
        # gmap creation paths always pass the manifest prefix (the tests
        # through the picker below pin that).
        fake, calls = recording_invoke(self.records)
        with patch("gmap.tracker.invoke", side_effect=fake):
            record = tracker.create(self.root, "Title", "project:a")
        self.assertEqual(record["id"], "auto-1")
        self.assertNotIn("--id", calls[-1])


class PickerCreation(TestCase):
    """A record created through the sidebar picker carries the topic-prefixed
    ID bd was given, never an auto-generated one."""

    def setUp(self):
        temp = TemporaryDirectory(prefix="gmap-nextid-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "root"
        (self.root / "a").mkdir(parents=True)
        # The constructor's own refresh reads the tracker and tmux state.
        for target, value in (("gmap.tracker.selected", []),
                              ("gmap.sessions.tmux", ""),
                              ("gmap.sessions.status_all", {})):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def manifest(self, text, records=()):
        (self.root / "a" / ".gmap.yaml").write_text(text)
        return recording_invoke(list(records))

    def pick(self, bar, title):
        bar.open_picker()
        bar.picker_key(10)  # Topic step -> record step (its candidate read).
        bar.picker_key("+")
        for character in title:
            bar.picker_key(character)
        bar.picker_key(10)  # Title step -> create.

    def create_calls(self, calls):
        return [args for args in calls if args[0] == "create"]

    def test_picker_created_record_carries_the_manifest_prefix_id(self):
        records = [dict(id="al-9", title="Nine", status="closed", labels=[])]
        fake, calls = self.manifest("label: topic:alpha\nname: Alpha\nid_prefix: al\n", records)
        with patch("gmap.tracker.invoke", side_effect=fake):
            bar = sidebar.Sidebar(self.root, "%viewer")
            self.pick(bar, "New idea")
        self.assertEqual(self.create_calls(calls),
                         [("create", "New idea", "--id", "al-10", "-t", "task", "-l",
                           "topic:alpha,project:alpha,gmap:show,gmap:session")])
        self.assertEqual(bar.picker["records"][0]["id"], "al-10")

    def test_picker_prefix_falls_back_to_the_project_label(self):
        records = [dict(id="a-2", title="Two", status="open", labels=[])]
        fake, calls = self.manifest("label: project:a\nname: Alpha\n", records)
        with patch("gmap.tracker.invoke", side_effect=fake):
            bar = sidebar.Sidebar(self.root, "%viewer")
            self.pick(bar, "New idea")
        self.assertEqual(self.create_calls(calls),
                         [("create", "New idea", "--id", "a-3", "-t", "task", "-l",
                           "project:a,gmap:show,gmap:session")])
        self.assertEqual(bar.picker["records"][0]["id"], "a-3")

    def test_picker_create_without_any_prefix_fails_instead_of_auto_id(self):
        fake, calls = self.manifest("label: topic:alpha\nname: Alpha\n")
        with patch("gmap.tracker.invoke", side_effect=fake):
            bar = sidebar.Sidebar(self.root, "%viewer")
            self.pick(bar, "New idea")
        self.assertEqual(self.create_calls(calls), [], "no write without an explicit ID")
        self.assertIn("no manifest id_prefix", bar.message)
        self.assertEqual(bar.picker["step"], "title")

    def test_queued_picker_create_passes_the_topic_prefix(self):
        records = [dict(id="al-1", title="One", status="open", labels=[])]
        fake, calls = self.manifest("label: topic:alpha\nname: Alpha\nid_prefix: al\n", records)

        class NowRunner:
            """An executor-shaped runner that finishes every job at once."""
            def submit(self, fn, /, *args, **kwargs):
                job = Future()
                job.set_running_or_notify_cancel()
                try:
                    job.set_result(fn(*args, **kwargs))
                except BaseException as exc:
                    job.set_exception(exc)
                return job

            def shutdown(self, wait=True, **_):
                pass

        with patch("gmap.tracker.invoke", side_effect=fake):
            bar = sidebar.Sidebar(self.root, "%viewer", runner=NowRunner())
            bar.open_picker()
            bar.picker_key(10)  # Topic step -> record step.
            bar.picker_key("+")
            for character in "Queued":
                bar.picker_key(character)
            bar.picker_key(10)  # Title step -> queued create, finished at once.
            bar.collect_writes()
        self.assertEqual(self.create_calls(calls),
                         [("create", "Queued", "--id", "al-2", "-t", "task", "-l",
                           "topic:alpha,project:alpha,gmap:show,gmap:session")])
        self.assertEqual(bar.picker["records"][0]["id"], "al-2")
