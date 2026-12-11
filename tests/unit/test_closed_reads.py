"""Refresh reads skip closed records (gmap-162): selected() and children()
filter by every non-closed status, except that a closed selected record with
an owned session in this root still reads as a row, through one extra --all
--id read over just those work IDs.

Boundaries substituted: the tracker (fixture `bd`) and the tmux list-panes
read (sessions.list_panes / read_panes).
"""
import json
import sys
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from gmap import sessions, tracker  # noqa: E402


class SelectedReads(Fixture):
    def setUp(self):
        super().setUp()
        self.records += [
            dict(id="work-done", title="Done", status="closed", labels=["gmap:show"]),
            dict(id="work-pin", title="Pinned", status="pinned", labels=["gmap:show"]),
            dict(id="work-hook", title="Hooked", status="hooked", labels=["gmap:show"]),
            dict(id="work-gone", title="Closed unshown", status="closed", labels=["project:a"]),
        ]
        self.save()

    def calls(self):
        return [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]

    def lists(self):
        return [call for call in self.calls() if "list" in call and "mol" not in call]

    def ids(self, records):
        return {r["id"] for r in records}

    def test_selected_reads_non_closed_selected_records_only(self):
        records = tracker.selected(self.root, live=())
        self.assertEqual(self.ids(records), {"work-a", "work-b", "work-pin", "work-hook"})
        lists = self.lists()
        self.assertEqual(len(lists), 1)
        call = lists[0]
        self.assertEqual(call[call.index("--status") + 1], tracker.SHOWN)
        self.assertNotIn("--all", call)

    def test_live_work_ids_get_one_all_id_read(self):
        records = tracker.selected(self.root, live={"work-done"})
        self.assertIn("work-done", self.ids(records))
        self.assertNotIn("work-gone", self.ids(records))
        lists = self.lists()
        self.assertEqual(len(lists), 2)
        extra = lists[1]
        self.assertIn("--all", extra)
        self.assertEqual(extra[extra.index("--id") + 1], "work-done")
        self.assertEqual(extra[extra.index("--label") + 1], "gmap:show")

    def test_live_work_already_read_costs_no_extra_read(self):
        records = tracker.selected(self.root, live={"work-a", "work-pin"})
        self.assertEqual(self.ids(records), {"work-a", "work-b", "work-pin", "work-hook"})
        self.assertEqual(len(self.lists()), 1)

    def test_extra_read_names_only_the_missing_live_work(self):
        tracker.selected(self.root, live={"work-a", "work-done"})
        extra = self.lists()[1]
        self.assertEqual(extra[extra.index("--id") + 1], "work-done")

    def test_children_read_skips_closed(self):
        self.records[0]["parent"] = "work-b"
        self.records.append(dict(id="work-b.1", title="Closed kid", status="closed",
                                 parent="work-b", labels=["project:b"]))
        self.save()
        kids = tracker.children(self.root)
        self.assertEqual([r["id"] for r in kids["work-b"]], ["work-a"])
        call, = self.lists()
        self.assertEqual(call[call.index("--status") + 1], tracker.SHOWN)
        self.assertNotIn("--all", call)

    def test_live_defaults_to_the_owned_sessions_work_ids(self):
        with patch("gmap.sessions.work_ids", return_value=set()) as work_ids:
            tracker.selected(self.root)
        work_ids.assert_called_once_with(self.root)
        self.assertEqual(len(self.lists()), 1)


class WorkIds(TestCase):
    def row(self, root="/root", work="work-1"):
        return ["%1", "gmap-x", json.dumps(root), json.dumps(work), "claude",
                json.dumps("/root/a"), "yes", "0", "100", "$1", ""]

    def test_only_owned_real_work_ids_of_this_root(self):
        rows = [self.row(),
                self.row(root="/elsewhere"),
                self.row(work="controller"),
                self.row(work="\0internal"),
                self.row()[:-1],  # Malformed: short row.
                self.row() + ["extra"],  # Malformed: long row.
                ["%2", "gmap-y", json.dumps("/root"), "not json"] + [""] * 7,
                self.row(work="work-2"),
                self.row()]  # A second pane of work-1: still one work ID.
        with patch("gmap.sessions.list_panes", return_value=rows):
            self.assertEqual(sessions.work_ids(Path("/root")), {"work-1", "work-2"})

    def test_a_failed_read_is_no_sessions(self):
        with patch("gmap.sessions.read_panes", return_value=([], "no server running")):
            self.assertEqual(sessions.work_ids(Path("/root")), set())
