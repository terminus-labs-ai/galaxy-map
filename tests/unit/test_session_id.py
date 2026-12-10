"""gmap-158: the {session_id} placeholder.

A dispatch-slot bead (label gmap:pinned) has a fixed ID, so a session id equal
to it makes every launch share one spctr frame.  {session_id} is the bead ID
for ordinary beads (resume keeps working) and the bead ID plus a per-launch
suffix for pinned ones."""
import unittest

from gmap import harnesses

SPECTRE = {"command": ("spctr", "--agent", "{agent}", "--session-id", "{session_id}")}


def session_id(record):
  words = harnesses.argv(SPECTRE, record, "miranda")
  return words[words.index("--session-id") + 1]


class SessionId(unittest.TestCase):

  def test_pinned_bead_gets_distinct_id_per_launch(self):
    record = {"id": "miranda-pinned", "labels": ["gmap:pinned"]}
    first, second = session_id(record), session_id(record)
    self.assertNotEqual(first, second)
    self.assertTrue(first.startswith("miranda-pinned-"))
    self.assertTrue(second.startswith("miranda-pinned-"))

  def test_normal_bead_keeps_bead_id(self):
    self.assertEqual(session_id({"id": "gmap-158", "labels": ["topic:galaxy-map"]}), "gmap-158")
    self.assertEqual(session_id({"id": "gmap-158"}), "gmap-158")

  def test_work_id_unchanged_on_pinned_bead(self):
    harness = {"command": ("x", "{work_id}")}
    self.assertEqual(harnesses.argv(harness, {"id": "p", "labels": ["gmap:pinned"]}), ["x", "p"])

  def test_validation_accepts_session_id_token(self):
    value, reason = harnesses._field("command", ["spctr", "--session-id", "{session_id}"])
    self.assertEqual(reason, "")
    self.assertEqual(value, ("spctr", "--session-id", "{session_id}"))

  def test_preset_spectre_uses_session_id(self):
    self.assertIn("{session_id}", harnesses.PRESETS["spectre"]["command"])


if __name__ == "__main__":
  unittest.main()
