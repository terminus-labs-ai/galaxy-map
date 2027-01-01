"""Open-view/search and picker reads include pinned records (gmap-163):
tracker.open_records() and tracker.candidates() filter by every non-closed
bd status except hooked (open,in_progress,blocked,deferred,pinned), so a
pinned record shows in the open view, the / search and the picker candidates,
while a hooked record stays out (Diego's 2026-12-23 ruling, option (c)).

Boundaries substituted: the tracker (fixture `bd`); no tmux reads run.
"""
import json
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from gmap import tracker  # noqa: E402


class OpenViewReads(Fixture):
    def setUp(self):
        super().setUp()
        self.records += [
            dict(id="work-blocked", title="Blocked", status="blocked",
                 labels=["gmap:show", "project:a"]),
            dict(id="work-pin", title="Pinned", status="pinned",
                 labels=["gmap:show", "project:a"]),
            dict(id="work-hook", title="Hooked", status="hooked",
                 labels=["gmap:show", "project:a"]),
            dict(id="work-done", title="Done", status="closed",
                 labels=["gmap:show", "project:a"]),
        ]
        self.save()

    def calls(self):
        return [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]

    def lists(self):
        return [call for call in self.calls() if "list" in call and "mol" not in call]

    def ids(self, records):
        return {r["id"] for r in records}

    def test_open_records_include_pinned_and_exclude_hooked_and_closed(self):
        records = tracker.open_records(self.root)
        # The four base statuses are unchanged; pinned joins; hooked and
        # closed stay out (AC1-r1, AC1-r3, and the ruling's hooked exclusion).
        self.assertEqual(self.ids(records),
                         {"work-a", "work-b", "work-c", "work-blocked", "work-pin"})
        call, = self.lists()
        self.assertEqual(call[call.index("--status") + 1], tracker.OPEN_VIEW)
        self.assertEqual(call[call.index("--status") + 1],
                         "open,in_progress,blocked,deferred,pinned")
        self.assertNotIn("--all", call)

    def test_candidates_include_pinned_per_topic_and_exclude_hooked(self):
        found = tracker.candidates(self.root, "project:a")
        # AC1-r2 as amended by the ruling: pinned appears as a candidate,
        # hooked does not.
        self.assertIn("work-pin", self.ids(found))
        self.assertNotIn("work-hook", self.ids(found))
        self.assertNotIn("work-done", self.ids(found))
        self.assertEqual({r["status"] for r in found},
                         {"open", "deferred", "blocked", "pinned"})
        call, = self.lists()
        self.assertEqual(call[call.index("--status") + 1], tracker.OPEN_VIEW)
        self.assertNotIn("--all", call)
