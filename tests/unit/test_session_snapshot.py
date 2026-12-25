"""gmap-185 (AC 1, 2, 8): the @gmap-agent option at launch, the pane read's
agent field and the snapshot file's read/write/sync helpers, with
sessions.cleanup removing the closed work's entry.

Boundaries substituted: the platform (GMAP_PLATFORM=linux with fake
systemd-run and systemctl), the native harnesses (fixtures) and tmux (a
private socket server).  The snapshot lives under a per-test XDG_STATE_HOME,
so the tests never touch the developer's ~/.local/state.
"""
import json
import os
from pathlib import Path

from tests.fixtures import Fixture
from gmap import sessions

FAKE_SYSTEMD_RUN = (
    "import os, sys\n"
    "rest = sys.argv[sys.argv.index('--') + 1:]\n"
    "sys.exit(os.execvpe(rest[0], rest, dict(os.environ)))\n"
)

# The launch probe reads the unit's ActiveState (anything but active/failed
# skips the leftover stop) and the close path stops and resets it: both
# succeed without touching the real user manager.
FAKE_SYSTEMCTL = (
    "import sys\n"
    "if 'show' in sys.argv:\n"
    "    print('inactive')\n"
    "sys.exit(0)\n"
)


class SessionSnapshot(Fixture):
    def setUp(self):
        super().setUp()
        self.pin("GMAP_PLATFORM", "linux")
        self.state_dir = Path(self.temp.name) / "state"
        self.pin("XDG_STATE_HOME", str(self.state_dir))
        self.executable("systemd-run", FAKE_SYSTEMD_RUN)
        self.executable("systemctl", FAKE_SYSTEMCTL)

    # Helpers -------------------------------------------------------------
    def pin(self, key, value):
        prior = os.environ.get(key)
        os.environ[key] = value
        self.addCleanup(lambda: os.environ.pop(key, None) if prior is None
                        else os.environ.__setitem__(key, prior))

    def folder(self):
        return dict(path=self.root / "a", name="a", label="project:a")

    def start(self, index=0, harness="claude", agent=None):
        return sessions.start(self.root, self.records[index], self.folder(),
                              harness, agent=agent, warmup=False)

    def option(self, pane, key):
        return sessions.tmux("show-options", "-p", "-t", pane, "-v", key)

    def pane_options(self, pane):
        return sessions.tmux("show-options", "-p", "-t", pane)

    def pane_row(self, pane):
        return next(row for row in sessions.read_panes()[0] if row[0] == pane)

    def snapshot(self):
        """FR 2's path under this test's XDG_STATE_HOME."""
        return self.state_dir / "gmap" / "sessions.json"

    def entry(self, work_id, agent=None):
        return dict(root=str(self.root), work_id=work_id, harness="claude",
                    agent=agent)

    # AC 1 ----------------------------------------------------------------
    def test_launch_with_agent_sets_the_option_and_row_agent(self):  # AC1-r1
        session = self.start(index=0, harness="spectre", agent="miranda")
        self.assertEqual(self.option(session["pane"], "@gmap-agent"), "miranda")
        self.assertEqual(self.pane_row(session["pane"])[11], "miranda")
        self.assertEqual(sessions.inspect(self.root, "work-a")["agent"],
                         "miranda")

    def test_launch_without_agent_leaves_the_option_unset(self):  # AC1-r2
        session = self.start(index=0, harness="claude")
        self.assertNotIn("@gmap-agent", self.pane_options(session["pane"]))
        self.assertEqual(self.pane_row(session["pane"])[11], "")
        self.assertIsNone(sessions.inspect(self.root, "work-a")["agent"])

    # AC 2 ----------------------------------------------------------------
    def test_sync_holds_exactly_one_entry_per_live_owned_pane(self):  # AC2-r1
        self.start(index=0, harness="claude")
        self.start(index=1, harness="spectre", agent="miranda")
        sessions.snapshot_sync(self.root, sessions.read_panes()[0])
        sessions.snapshot_sync(self.root, sessions.read_panes()[0])
        data = json.loads(self.snapshot().read_text(encoding="utf-8"))
        self.assertEqual(set(data), {"version", "sessions"})
        self.assertEqual(data["version"], 1)
        self.assertEqual(len(data["sessions"]), 2)
        entries = {entry["work_id"]: entry for entry in data["sessions"]}
        self.assertEqual(set(entries), {"work-a", "work-b"})
        self.assertEqual(entries["work-a"],
                         dict(root=str(self.root), work_id="work-a",
                              harness="claude", agent=None))
        self.assertEqual(entries["work-b"],
                         dict(root=str(self.root), work_id="work-b",
                              harness="spectre", agent="miranda"))
        self.assertEqual([p.name for p in self.snapshot().parent.iterdir()],
                         ["sessions.json"])

    def test_cleanup_removes_the_works_entry_after_a_successful_kill(self):  # AC2-r2
        session = self.start(index=0, harness="claude")
        sessions.snapshot_sync(self.root, sessions.read_panes()[0])
        sessions.snapshot_write(
            sessions.snapshot_read() + [self.entry("work-c")])
        suffix = sessions.cleanup(
            self.root, "work-a", session,
            lambda: sessions.tmux("kill-session", "-t", session["pane"]))
        self.assertEqual(suffix, "")
        self.assertNotIn(session["pane"],
                         [row[0] for row in sessions.read_panes()[0]])
        self.assertEqual([entry["work_id"] for entry in
                          sessions.snapshot_read()], ["work-c"])

    def test_sync_keeps_the_entry_of_a_directly_killed_pane(self):  # AC2-r3
        session = self.start(index=0, harness="claude")
        sessions.snapshot_sync(self.root, sessions.read_panes()[0])
        sessions.tmux("kill-session", "-t", session["pane"])
        sessions.snapshot_sync(self.root, sessions.read_panes()[0])
        self.assertEqual([entry["work_id"] for entry in
                          sessions.snapshot_read()], ["work-a"])

    def test_sync_writes_agent_none_for_an_absent_agent_option(self):  # AC2-r4
        session = self.start(index=0, harness="spectre", agent="miranda")
        sessions.tmux("set-option", "-p", "-t", session["pane"], "-u",
                      "@gmap-agent")
        sessions.snapshot_sync(self.root, sessions.read_panes()[0])
        self.assertEqual(sessions.snapshot_read(),
                         [dict(root=str(self.root), work_id="work-a",
                               harness="spectre", agent=None)])

    # AC 8 ----------------------------------------------------------------
    def test_corrupt_snapshot_reads_as_empty(self):  # AC8-r1
        self.snapshot().parent.mkdir(parents=True)
        self.snapshot().write_bytes(b"{ not json")
        self.assertEqual(sessions.snapshot_read(), [])

    def test_unwritable_snapshot_path_raises_without_a_partial_file(self):  # AC8-r2
        self.state_dir.mkdir()
        (self.state_dir / "gmap").write_text("a file, not the snapshot directory")
        with self.assertRaises(ValueError) as raised:
            sessions.snapshot_write([self.entry("work-a")])
        self.assertIn(str(self.snapshot()), str(raised.exception))
        self.assertEqual([p.name for p in self.state_dir.iterdir()], ["gmap"])

    def test_missing_snapshot_reads_as_empty(self):  # AC8-r3
        self.assertFalse(self.snapshot().exists())
        self.assertEqual(sessions.snapshot_read(), [])
