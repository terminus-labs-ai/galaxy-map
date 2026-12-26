"""gmap-189 (AC 4, 5, 8): restore-list dismiss and skipped-row activation
report a snapshot_remove ValueError through the once-per-root status-line
snapshot warning path (spec FR 10), instead of overwriting and then clearing
self.message.

Boundaries substituted: the platform (GMAP_PLATFORM=linux with fake
systemd-run and systemctl), the native harnesses (fixtures) and tmux (a
private socket server).  The snapshot lives under a per-test XDG_STATE_HOME,
so the tests never touch the developer's ~/.local/state.  The sidebar itself,
its curses UI, its tracker reads and its tmux pane reads are real; the only
substitution inside the sidebar run is the curses terminal (Screen).
"""
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/ for standalone discovery.
from tests.fixtures import Fixture
from gmap import sessions, sidebar

from test_sidebar_keys import Screen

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


class RestoreSnapshotWarning(Fixture):
    def setUp(self):
        super().setUp()
        self.pin("GMAP_PLATFORM", "linux")
        self.state_dir = Path(self.temp.name) / "state"
        self.pin("XDG_STATE_HOME", str(self.state_dir))
        self.executable("systemd-run", FAKE_SYSTEMD_RUN)
        self.executable("systemctl", FAKE_SYSTEMCTL)
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        sessions.tmux("set-option", "-w", "-t", self.viewer, "remain-on-exit", "on")
        # The per-root warning episode is module state: no test may inherit
        # another test's pending warning or warned root.
        sessions._snapshot_warnings.clear()
        sessions._snapshot_warned.clear()
        self.addCleanup(sessions._snapshot_warnings.clear)
        self.addCleanup(sessions._snapshot_warned.clear)

    # Helpers -------------------------------------------------------------
    def pin(self, key, value):
        prior = os.environ.get(key)
        os.environ[key] = value
        self.addCleanup(lambda: os.environ.pop(key, None) if prior is None
                        else os.environ.__setitem__(key, prior))

    def entry(self, work_id, root=None, harness="claude", agent="miranda"):
        return dict(root=str(self.root if root is None else root),
                    work_id=work_id, harness=harness, agent=agent)

    def write_snapshot(self, *entries):
        sessions.snapshot_write(list(entries))

    def snapshot(self):
        return sessions.snapshot_path()

    def make_snapshot_unwritable(self):
        """Make the snapshot path unwritable for writes while reads still
        succeed: the snapshot's parent directory becomes read-only (the
        row's unwritable path; snapshot_remove then raises
        `snapshot: cannot write <path>`)."""
        self.snapshot().parent.chmod(0o555)
        self.addCleanup(self.snapshot().parent.chmod, 0o700)

    def restore_writable(self):
        """Remove the read-only mode so snapshot IO succeeds again."""
        self.snapshot().parent.chmod(0o700)

    def bar(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        # No timed reconcile may run behind the modal during these scenarios:
        # every refresh below is an explicit `r` key in the scenario.
        bar._reconcile = None
        return bar

    def run_keys(self, bar, *keys):
        """Replay real sidebar input, substituting only the curses terminal.

        No key list ends the run: every scenario ends in q/Esc, and a key the
        scenario never supplied raises IndexError instead of repeating the
        last one."""
        codes = [ord(k) if isinstance(k, str) else k for k in keys]
        self.assertTrue(codes, "a scenario must supply its terminating key")
        screen = Screen(codes, height=30)
        with patch("gmap.sidebar.curses.mousemask"), \
                patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"):
            bar.run(screen)
        return screen

    def frame(self, screen, index=-1):
        return "\n".join(screen.frames[index])

    def footer(self, screen, index=-1):
        return " ".join(screen.frames[index][-4:]).strip()

    def warning_text(self):
        """The status-line warning FR 10 wants: `snapshot: cannot write
        <path>` for this root, pending on the sidebar's warning path.  The
        status line clips at the sidebar width, so the drawn text is the
        warning up to that clip."""
        return sidebar.clipped(f"snapshot: cannot write {self.snapshot()}",
                               sidebar.WIDTH - 1)

    def warning_frames(self, screen):
        """Frames whose status line carries this root's snapshot warning."""
        text = self.warning_text()
        return [i for i, frame in enumerate(screen.frames)
                if any(text in line for line in frame)]

    def tracebacks(self, screen):
        return [i for i, frame in enumerate(screen.frames)
                if "Traceback" in "\n".join(frame)]

    def close_record(self, index):
        self.records[index]["status"] = "closed"
        self.save()

    def delete_record(self, work_id):
        self.data["records"] = [r for r in self.records if r["id"] != work_id]
        self.save()

    # AC 4 ----------------------------------------------------------------
    def test_closed_row_drops_its_entry_when_the_snapshot_is_writable(self):  # AC4-r1
        self.close_record(0)
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "\r", "q", "q")
        listing = self.frame(screen, 1)
        self.assertIn("work-a", listing)
        self.assertIn("closed", listing)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])

    def test_missing_row_drops_its_entry_when_the_snapshot_is_writable(self):  # AC4-r1
        self.delete_record("work-a")
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "\r", "q", "q")
        listing = self.frame(screen, 1)
        self.assertIn("work-a", listing)
        self.assertIn("missing", listing)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])

    # AC 5 ----------------------------------------------------------------
    def test_dismiss_removes_all_listed_entries_and_offers_nothing_next(self):  # AC5-r1
        self.write_snapshot(self.entry("work-a"), self.entry("work-b"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "\x1b", "u", "q")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])
        after = self.frame(screen, 3)
        self.assertNotIn("work-a", after)
        self.assertNotIn("work-b", after)
        self.assertNotIn("restore", self.footer(screen, 3).lower())
        # A fresh sidebar (a simulated reboot) offers nothing for them either.
        rebooted = self.bar()
        screen2 = self.run_keys(rebooted, "u", "q")
        self.assertNotIn("restore", self.footer(screen2, 0).lower())
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])

    # AC 8 ----------------------------------------------------------------
    def test_dismiss_with_an_unwritable_snapshot_warns_once_and_keeps_retry(self):  # AC8-r1
        self.write_snapshot(self.entry("work-a"), self.entry("work-b"))
        bar = self.bar()
        self.make_snapshot_unwritable()
        screen = self.run_keys(bar, "u", "\x1b", "r", "q")
        warning_frames = self.warning_frames(screen)
        self.assertTrue(warning_frames,
                        "the dismiss must leave exactly one snapshot warning visible")
        self.assertEqual(len(warning_frames), 1,
                         f"expected one warning frame, got {warning_frames}")
        self.assertEqual(self.tracebacks(screen), [])
        # The list and its entries remain available for retry: the dismiss
        # stopped at the failed write and the sidebar is still usable.
        self.assertIsNotNone(bar.restore)
        self.assertEqual([e["work_id"] for e in bar.restore["rows"]],
                         ["work-a", "work-b"])
        self.assertEqual([e["work_id"] for e in bar.restore_entries],
                         ["work-a", "work-b"])
        # `r` refresh completes (no refresh error is raised); the warning is
        # the status line, not a refresh failure.
        self.assertEqual(bar.error, "")
        # Retry: once the path is writable again the same dismiss removes
        # both entries permanently (the retained list is still open).
        self.restore_writable()
        screen2 = self.run_keys(bar, "\x1b", "u", "q")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])
        self.assertNotIn("restore", self.footer(screen2, 2).lower())
        self.close_record(0)
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        self.make_snapshot_unwritable()
        screen = self.run_keys(bar, "u", "\r", "r", "q")
        warning_frames = self.warning_frames(screen)
        self.assertTrue(warning_frames,
                        "the skipped-row activation must leave one snapshot warning visible")
        self.assertEqual(len(warning_frames), 1,
                         f"expected one warning frame, got {warning_frames}")
        self.assertEqual(self.tracebacks(screen), [])
        # FR 8 + FR 10: the skipped row and its entry remain for retry.
        self.assertIsNotNone(bar.restore)
        self.assertEqual([e["work_id"] for e in bar.restore["rows"]], ["work-a"])
        self.assertEqual([e["work_id"] for e in bar.restore_entries], ["work-a"])
        self.assertIn("closed", self.frame(screen, 1))
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertEqual(bar.error, "")
        # Retry: once the path is writable again the same activation drops
        # the entry permanently (the retained list is still open).
        self.restore_writable()
        screen2 = self.run_keys(bar, "\r", "q", "q")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])

    def test_missing_row_with_an_unwritable_snapshot_warns_once_and_keeps_the_entry(self):  # AC8-r2
        self.delete_record("work-a")
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        self.make_snapshot_unwritable()
        screen = self.run_keys(bar, "u", "\r", "r", "q")
        warning_frames = self.warning_frames(screen)
        self.assertTrue(warning_frames,
                        "the skipped-row activation must leave one snapshot warning visible")
        self.assertEqual(len(warning_frames), 1,
                         f"expected one warning frame, got {warning_frames}")
        self.assertEqual(self.tracebacks(screen), [])
        self.assertIsNotNone(bar.restore)
        self.assertEqual([e["work_id"] for e in bar.restore["rows"]], ["work-a"])
        self.assertEqual([e["work_id"] for e in bar.restore_entries], ["work-a"])
        self.assertIn("missing", self.frame(screen, 1))
        self.assertEqual(bar.error, "")
        # Retry: once the path is writable again the same activation drops
        # the entry permanently (the retained list is still open).
        self.restore_writable()
        screen2 = self.run_keys(bar, "\r", "q", "q")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])

    def test_repeated_refresh_warns_once_per_episode_and_success_rearms(self):  # AC8-r3
        self.write_snapshot(self.entry("work-a"), self.entry("work-b"))
        bar = self.bar()
        self.make_snapshot_unwritable()
        # Esc dismisses into the failure episode, then `r` refreshes repeat it.
        screen = self.run_keys(bar, "u", "\x1b", "r", "r", "r", "q")
        warning_frames = self.warning_frames(screen)
        self.assertTrue(warning_frames)
        # One warning episode: the status line never shows two warnings at
        # once, and no frame carries a duplicated warning text.
        for index in warning_frames:
            self.assertEqual(sum(line.count(self.warning_text())
                                 for line in screen.frames[index]), 1,
                             f"frame {index} duplicates the warning")
        self.assertEqual(self.tracebacks(screen), [])
        self.assertEqual(bar.error, "")
        # The list survives the whole failed episode for retry.
        self.assertIsNotNone(bar.restore)
        self.assertEqual([e["work_id"] for e in bar.restore["rows"]],
                         ["work-a", "work-b"])
        # A successful write starts a new episode: make the path writable and
        # dismiss for real (both entries removed), then break the path again
        # so the next failure is a later episode that may warn again.
        self.restore_writable()
        screen2 = self.run_keys(bar, "\x1b", "q")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])
        self.write_snapshot(self.entry("work-a"), self.entry("work-b"))
        bar2 = self.bar()
        self.assertEqual([e["work_id"] for e in bar2.restore_entries],
                         ["work-a", "work-b"])
        self.make_snapshot_unwritable()
        screen3 = self.run_keys(bar2, "u", "\x1b", "q")
        warning_frames3 = self.warning_frames(screen3)
        self.assertTrue(warning_frames3,
                        "a failure after a successful write can warn again")
        self.assertEqual(self.tracebacks(screen3), [])
