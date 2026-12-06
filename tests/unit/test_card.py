"""gmap.card: a bead as the right pane's card.  A status band, the boxed title
and properties (with the latest comment), the agent-session hint, then
description, conversation and a timeline grouped by minute and actor, with
gmap's own labels left out.  Colors are stripped to compare text."""
import os
import re
import time
import unittest

from gmap import card

ANSI = re.compile(r"\x1b\[[0-9;]*m")
RECORD = dict(id="ops-7", title="Backups stopped", status="blocked", priority=1, issue_type="bug",
              labels=["area:infra", "gmap:show", "urgent"], created_by="shepard", assignee="garrus",
              parent="infra-0", created_at="2026-12-01T10:00:00Z", updated_at="2026-12-02T11:30:00Z",
              description="The nightly job fails.\n\nSince Monday.", close_reason="")
COMMENTS = [dict(author="garrus", created_at="2026-12-01T12:00:00Z", text="Looking."),
            dict(author="tali", created_at="2026-12-02T11:30:00Z", text="Disk was full; pruned.")]
EVENTS = [
    dict(event_type="label_added", actor="shepard", comment="Added label: gmap:show",
         created_at="2026-12-01T10:00:00Z"),
    dict(event_type="created", actor="shepard", created_at="2026-12-01T10:00:00Z"),
    dict(event_type="label_added", actor="shepard", comment="Added label: urgent",
         created_at="2026-12-01T10:00:20Z"),
    dict(event_type="updated", actor="garrus", old_value='{"priority":2,"status":"open","owner":"a@b"}',
         new_value='{"priority":1,"status":"blocked","owner":"c@d"}', created_at="2026-12-01T12:00:00Z"),
]


class Card(unittest.TestCase):
    def setUp(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "UTC"
        time.tzset()
        self.addCleanup(lambda: (os.environ.__setitem__("TZ", old) if old else os.environ.pop("TZ"),
                                 time.tzset()))

    def text(self, **kwargs):
        lines = card.render(dict(RECORD, **kwargs), COMMENTS, EVENTS, 80, "No agent session · start one: c Claude")
        return [ANSI.sub("", line) for line in lines]

    def test_band_box_hint_and_sections(self):
        lines = self.text()
        self.assertTrue(lines[0].startswith(" ops-7 ▏ ● BLOCKED  P1  bug  infra"), lines[0])
        self.assertTrue(lines[0].endswith("ago ") and len(lines[0]) == 80, lines[0])
        self.assertEqual(lines[1], "╭" + "─" * 78 + "╮")
        self.assertTrue(all(len(line) == 80 for line in lines[1:lines.index("╰" + "─" * 78 + "╯") + 1]))
        box = " ".join(lines[2:8])
        self.assertIn("Backups stopped", box)
        self.assertIn("by shepard 01/12 10:00 · assignee garrus · parent infra-0", box)
        self.assertIn("tags urgent", box)
        self.assertNotIn("gmap:show", box)
        self.assertIn('Latest: tali,', box)
        self.assertIn('"Disk was full; pruned."', box)
        self.assertIn("  ○ No agent session · start one: c Claude", lines)
        self.assertIn("  Description · Conversation (2) · Timeline (2)   / search", lines)
        self.assertIn("  The nightly job fails.", lines)
        self.assertIn("  ┃ Looking.", lines)

    def test_timeline_groups_by_minute_and_actor_without_gmap_labels(self):
        lines = self.text()
        rows = lines[lines.index(next(l for l in lines if l.startswith("  ── Timeline"))) + 1:]
        self.assertEqual(len(rows), 2, rows)
        self.assertRegex(rows[0], r"^  01/12 10:00  ✚ created, \+urgent ·+ shepard$")
        self.assertRegex(rows[1], r"^  01/12 12:00  ✎ status open→blocked, P2→P1 ·+ garrus$")
        self.assertNotIn("a@b", " ".join(lines))

    def test_closed_beads_show_the_reason_and_a_session_hint_shows_its_agent(self):
        lines = self.text(status="closed", close_reason="Pruned.", closed_at="2026-12-02T11:31:00Z")
        self.assertTrue(lines[0].startswith(" ops-7 ▏ ✓ CLOSED"))
        self.assertIn("  ✓ Closed 02/12 11:31: Pruned.", lines)
        hinted = card.render(RECORD, [], [], 60, "Claude session: Idle · q returns to it")
        self.assertIn("  ▶ Claude session: Idle · q returns to it", [ANSI.sub("", l) for l in hinted])
        self.assertIn("  (no comments)", [ANSI.sub("", l) for l in hinted])


if __name__ == "__main__":
    unittest.main()
