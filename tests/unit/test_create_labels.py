"""gmap-27: tracker.create gives a topic: scope label the matching project:
compatibility label (BEADS-CONVENTIONS Rule 1 for the tracker migration).

Boundaries substituted: the tracker (fixture `bd`, which logs every argv to
reads.log)."""
import json

from tests.fixtures import Fixture
from gmap import tracker


class CreateLabels(Fixture):
    def creates(self):
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        return [c[c.index("create"):] for c in calls if "create" in c]

    def test_topic_scope_gains_the_matching_project_compat_label(self):
        record = tracker.create(self.root, "t", "topic:galaxy-map")
        self.assertEqual(record["labels"],
                         ["topic:galaxy-map", "project:galaxy-map", "gmap:show", "gmap:session"])
        self.assertEqual(self.creates()[-1][-4:], ["-t", "task", "-l",
                         "topic:galaxy-map,project:galaxy-map,gmap:show,gmap:session"])

    def test_project_scope_is_unchanged(self):
        record = tracker.create(self.root, "t", "project:a")
        self.assertEqual(record["labels"], ["project:a", "gmap:show", "gmap:session"])
        self.assertEqual(self.creates()[-1][-4:], ["-t", "task", "-l",
                         "project:a,gmap:show,gmap:session"])

    def test_existing_project_label_is_not_duplicated(self):
        record = tracker.create(self.root, "t", "topic:galaxy-map",
                                labels=["project:galaxy-map", "triage"])
        self.assertEqual(record["labels"],
                         ["topic:galaxy-map", "gmap:show", "gmap:session",
                          "project:galaxy-map", "triage"])
        self.assertEqual(record["labels"].count("project:galaxy-map"), 1)
        self.assertEqual(self.creates()[-1][-4:], ["-t", "task", "-l",
                         "topic:galaxy-map,gmap:show,gmap:session,project:galaxy-map,triage"])

    def test_blank_remainder_adds_no_compat_label_and_does_not_crash(self):
        for label in ("topic:", "topic:  "):
            with self.subTest(label=label):
                record = tracker.create(self.root, "t", label)
                self.assertEqual(record["labels"], [label, "gmap:show", "gmap:session"])
                self.assertEqual(self.creates()[-1][-4:], ["-t", "task", "-l",
                         label + ",gmap:show,gmap:session"])
