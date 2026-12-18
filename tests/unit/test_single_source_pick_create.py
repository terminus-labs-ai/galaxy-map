"""gmap-50: one source of truth for the picker create label set and the
pick launch preconditions (DRY child of obsidian-us7p).

The set itself is tested against tracker.create_labels, the production
helper; the grep-level Done-when review is pinned as a source scan so a
restated literal fails here instead of drifting silently.  The precheck is
tested through its contract: it must call sessions.native_command with the
picked identity and report whether the gmap:show write is owed."""
import json
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import Fixture
from gmap import sidebar, tracker


class CreateLabelSet(Fixture):
    def test_topic_scope_gains_the_matching_project_compat_label(self):
        self.assertEqual(tracker.create_labels("topic:galaxy-map"),
                         ["topic:galaxy-map", "project:galaxy-map", "gmap:show", "gmap:session"])

    def test_project_scope_is_unchanged(self):
        self.assertEqual(tracker.create_labels("project:a"),
                         ["project:a", "gmap:show", "gmap:session"])

    def test_existing_project_label_is_not_duplicated(self):
        self.assertEqual(tracker.create_labels("topic:galaxy-map", ("project:galaxy-map", "triage")),
                         ["topic:galaxy-map", "gmap:show", "gmap:session", "project:galaxy-map", "triage"])

    def test_blank_remainder_adds_no_compat_label(self):
        for label in ("topic:", "topic:  "):
            with self.subTest(label=label):
                self.assertEqual(tracker.create_labels(label), [label, "gmap:show", "gmap:session"])

    def test_create_composes_exactly_the_shared_set(self):
        tracker.create(self.root, "t", "topic:galaxy-map", labels=("triage",))
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        argv = next(c for c in calls if "create" in c)
        self.assertEqual(argv[argv.index("-l") + 1],
                         ",".join(tracker.create_labels("topic:galaxy-map", ("triage",))))


class PreconditionSingleSource(Fixture):
    """Done-when: the create label list and the pick preconditions exist
    exactly once in production code — pinned as the grep-level review."""

    def test_sidebar_restates_neither_the_label_set_nor_the_precheck_call(self):
        src = (Path(__file__).parents[2] / "src" / "gmap" / "sidebar.py").read_text()
        self.assertNotIn('"gmap:session"', src)
        # Both pick paths reach the shared helper; none inlines the native
        # command validation itself.
        self.assertEqual(src.count("pick_precheck(record, harness, agent)"), 3)

    def test_pick_precheck_calls_native_command_and_reports_show_debt(self):
        seen = []

        def fake_native_command(harness, record, agent):
            seen.append((harness, record, agent))

        with patch("gmap.sessions.native_command", side_effect=fake_native_command):
            self.assertTrue(sidebar.pick_precheck(
                dict(id="w-1", labels=["project:a"]), "claude", None))
            self.assertFalse(sidebar.pick_precheck(
                dict(id="w-1", labels=["gmap:show", "project:a"]), "claude", None))
        self.assertEqual(seen, [("claude", {"id": "w-1", "labels": ["project:a"]}, None),
                                ("claude", {"id": "w-1", "labels": ["gmap:show", "project:a"]}, None)])

    def test_pick_precheck_propagates_the_value_error(self):
        with patch("gmap.sessions.native_command",
                   side_effect=ValueError("no native command")):
            with self.assertRaises(ValueError):
                sidebar.pick_precheck(dict(id="w-1", labels=[]), "claude", None)
