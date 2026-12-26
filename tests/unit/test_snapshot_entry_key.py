"""gmap-188 (AC1, AC3): the shared _entry_key match predicate behind
snapshot_upsert, snapshot_remove and snapshot_sync.

Malformed snapshot entries -- non-dict items and dicts missing "root" or
"work_id" -- never match a (root, work_id) target, so every operation keeps
them unchanged while touching only the exact pair.  The snapshot lives under
a per-test XDG_STATE_HOME, so the tests never touch the developer's
~/.local/state.
"""
import json
import os
from pathlib import Path

from tests.fixtures import Fixture
from gmap import sessions


class SnapshotEntryKey(Fixture):
    def setUp(self):
        super().setUp()
        self.state_dir = Path(self.temp.name) / "state"
        prior = os.environ.get("XDG_STATE_HOME")
        os.environ["XDG_STATE_HOME"] = str(self.state_dir)
        self.addCleanup(lambda: os.environ.pop("XDG_STATE_HOME", None)
                        if prior is None else os.environ.__setitem__("XDG_STATE_HOME", prior))
        self.malformed = [42, {"root": "r"}, {"work_id": "w"}]

    def snapshot(self):
        return self.state_dir / "gmap" / "sessions.json"

    def seed(self):
        """The snapshot file holding the malformed items plus one exact entry."""
        self.snapshot().parent.mkdir(parents=True)
        self.snapshot().write_text(json.dumps(dict(version=1, sessions=[
            *self.malformed,
            dict(root=str(self.root), work_id="work-a", harness="claude",
                 agent=None),
        ])), encoding="utf-8")

    def row(self, work_id, harness="claude", agent=""):
        """A fresh read_panes row this root owns, in snapshot_sync's shape."""
        return ["%1", sessions.identity(self.root, work_id),
                json.dumps(str(self.root)), json.dumps(work_id), harness,
                json.dumps(str(self.root)), "yes", "0", "123", "$1", "",
                agent]

    # AC1-r1 / AC3-r1: upsert replaces only the exact (root, work_id) entry.
    def test_upsert_keeps_malformed_entries(self):
        self.seed()
        sessions.snapshot_upsert(dict(root=str(self.root), work_id="work-a",
                                      harness="spectre", agent="miranda"))
        entries = sessions.snapshot_read()
        self.assertEqual(entries[:3], self.malformed)
        self.assertEqual(entries[3], dict(root=str(self.root),
                                          work_id="work-a", harness="spectre",
                                          agent="miranda"))
        self.assertEqual(len(entries), 4)

    # AC1-r2 / AC3-r1: remove drops only the exact pair.
    def test_remove_keeps_malformed_entries(self):
        self.seed()
        sessions.snapshot_remove(self.root, "work-a")
        self.assertEqual(sessions.snapshot_read(), self.malformed)

    # AC1-r3 / AC3-r1: sync replaces held entries whose key is fresh and
    # keeps the malformed items.
    def test_sync_keeps_malformed_entries(self):
        self.seed()
        sessions.snapshot_sync(self.root, [self.row("work-a")])
        entries = sessions.snapshot_read()
        self.assertEqual(entries[:3], self.malformed)
        self.assertEqual(entries[3], dict(root=str(self.root),
                                          work_id="work-a", harness="claude",
                                          agent=None))
        self.assertEqual(len(entries), 4)


if __name__ == "__main__":
    import unittest
    unittest.main()
