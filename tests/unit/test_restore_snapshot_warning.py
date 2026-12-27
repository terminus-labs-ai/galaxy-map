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

The unwritable-path input keeps snapshot reads working: the snapshot's
parent directory becomes non-writable (mode 0555), so every atomic write
(temp-file create + rename) raises `snapshot: cannot write <path>` while
reads of the existing snapshot still succeed.  (Replacing the parent with a
regular file would instead make every read fail too, `snapshot: cannot
read <path>`, and the entries would no longer be readable in the snapshot —
that is a different scenario than the case table's `cannot write` outcome,
so the non-writable parent is the input that realizes the row.)

Amended dismiss semantics (dec-1338): a failed dismiss CLOSES the list — an
open list consumes every key and would lock the sidebar — keeps the entries
it did not remove in the snapshot and in the offer, and `u` opens the list
again for a retry.  Every key script below therefore ends with `q` pressed
at the top level (the modal is closed by then); no script depends on a key
the open modal would swallow, and the Screen substitute raises IndexError
past the end of the script instead of repeating the last key.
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
        """Make every snapshot write raise `snapshot: cannot write <path>`
        (the case table's AC8 unwritable-write input) while reads still
        succeed: the snapshot's parent directory becomes a non-writable
        directory (mode 0555), so the atomic temp-file create and rename
        both fail with EACCES.  Replaced with a regular file it would
        instead make every read fail too (`snapshot: cannot read <path>`),
        which is a different scenario than the case table's `cannot write`
        outcome with the entries still in the snapshot.
        """
        parent = self.snapshot().parent
        parent.mkdir(parents=True, exist_ok=True)
        parent.chmod(0o555)
        self.addCleanup(parent.chmod, 0o700)

    def restore_snapshot_parent(self):
        """Restore the parent directory's writable mode so snapshot IO
        succeeds again (a later warning episode starts after a success)."""
        self.snapshot().parent.chmod(0o700)

    def bar(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        # No timed reconcile may run behind the modal during these scenarios:
        # every refresh below is an explicit `r` key in the scenario.
        # No background runner: refresh() is synchronous, so an `r` key that
        # reaches the actions map completes within the same loop iteration
        # and its warning is drawn in the next frame. A ThreadPoolExecutor
        # runner would make the refresh async and race with the quit key.
        bar._reconcile = None
        return bar

    def run_keys(self, bar, *keys):
        """Replay real sidebar input, substituting only the curses terminal.

        The script must end the run by itself: every scenario ends in q at
        the top level (the restore modal is closed by then), and a key the
        scenario never supplied raises IndexError instead of repeating the
        last one.  The last key quits, so no key script needs a trailing key
        beyond the quit.
        """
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

    def listing_frames(self, screen, *texts):
        """Frames showing the open restore list (its help line names Enter
        Restore) whose rows contain every given text."""
        return [i for i, frame in enumerate(screen.frames)
                if "Enter Restore" in "\n".join(frame)
                and all(text in "\n".join(frame) for text in texts)]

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

    def assert_warning_visible(self, screen):
        """The warning is drawn on the status line in at least one frame,
        with no duplicated warning text in any single frame."""
        frames = self.warning_frames(screen)
        self.assertTrue(frames,
                        "the scenario must leave the snapshot warning visible")
        for index in frames:
            self.assertEqual(
                sum(line.count(self.warning_text()) for line in screen.frames[index]), 1,
                f"frame {index} duplicates the warning")
        return frames

    def assert_no_warning(self, screen):
        """No frame carries this root's snapshot warning: a later failure in
        the same warning episode must not warn again."""
        self.assertEqual(self.warning_frames(screen), [],
                         "the same failure episode warned again")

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
        screen = self.run_keys(bar, "u", "\r", "q")
        listing = self.frame(screen, 1)
        self.assertIn("work-a", listing)
        self.assertIn("closed", listing)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])

    def test_missing_row_drops_its_entry_when_the_snapshot_is_writable(self):  # AC4-r1
        self.delete_record("work-a")
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "\r", "q")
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
        screen2 = self.run_keys(rebooted, "q")
        self.assertNotIn("restore", self.footer(screen2, 0).lower())
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])

    # AC 8 ----------------------------------------------------------------
    def test_dismiss_with_an_unwritable_snapshot_warns_closes_and_keeps_retry(self):  # AC8-r1
        self.write_snapshot(self.entry("work-a"), self.entry("work-b"))
        bar = self.bar()
        synced_before = bar._synced
        self.make_snapshot_unwritable()
        # Esc dismisses into the failed write: the list CLOSES (an open list
        # would swallow every key), both entries stay in the snapshot and in
        # the offer, and exactly one warning is shown.  With the list closed
        # `r` is a real refresh key: it runs and completes; q then quits.
        screen = self.run_keys(bar, "u", "\x1b", "r", "q")
        self.assert_warning_visible(screen)
        self.assertEqual(self.tracebacks(screen), [])
        self.assertGreater(bar._synced, synced_before,
                           "the `r` refresh must run and complete")
        self.assertEqual(bar.error, "")
        self.assertIsNone(bar.restore, "a failed dismiss closes the list")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()],
                         ["work-a", "work-b"])
        self.assertEqual([e["work_id"] for e in bar.restore_entries],
                         ["work-a", "work-b"])
        self.assertTrue(
            any("u: restore 2 sessions" in line
                for frame in screen.frames for line in frame[-4:]),
            "both entries stay in the offer")
        # `u` opens the list with both retained entries again.  A second
        # failed dismiss is the SAME warning episode: no warning is drawn
        # again, and the list closes once more so q quits at the top level.
        screen2 = self.run_keys(bar, "u", "\x1b", "q")
        self.assertTrue(self.listing_frames(screen2, "work-a", "work-b"),
                        "`u` must reopen the list with both retained entries")
        self.assert_no_warning(screen2)
        self.assertEqual(self.tracebacks(screen2), [])
        self.assertIsNone(bar.restore)
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()],
                         ["work-a", "work-b"])
        # Retry once the path is writable: the same dismiss removes both
        # entries permanently and the next start offers nothing.
        self.restore_snapshot_parent()
        screen3 = self.run_keys(bar, "u", "\x1b", "q")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])
        self.assertEqual(bar.restore_entries, [])
        self.assertNotIn("restore", self.footer(screen3, -1).lower())

    def test_closed_row_with_an_unwritable_snapshot_warns_and_keeps_the_entry(self):  # AC8-r2
        self.close_record(0)
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        synced_before = bar._synced
        self.make_snapshot_unwritable()
        # Enter on the closed row: the skipped row's entry drop fails, exactly
        # one warning is shown, and the list STAYS OPEN with the skipped row
        # and its entry.  Esc then dismisses (the same episode, no duplicate
        # warning) and closes the list; with it closed `r` refreshes for real
        # and completes, and q quits.
        screen = self.run_keys(bar, "u", "\r", "\x1b", "r", "q")
        self.assert_warning_visible(screen)
        self.assertEqual(self.tracebacks(screen), [])
        self.assertGreaterEqual(
            len(self.listing_frames(screen, "work-a", "closed")), 2,
            "the failed activation must leave the list open with the skipped row")
        self.assertGreater(bar._synced, synced_before,
                           "the `r` refresh must run and complete")
        self.assertEqual(bar.error, "")
        self.assertIsNone(bar.restore, "Esc closes the list after the failure")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], ["work-a"])
        self.assertEqual([e["work_id"] for e in bar.restore_entries], ["work-a"])
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        # Retry once the path is writable: the same activation drops the
        # entry permanently.
        self.restore_snapshot_parent()
        self.run_keys(bar, "u", "\r", "q")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])
        self.assertEqual(bar.restore_entries, [])

    def test_missing_row_with_an_unwritable_snapshot_warns_and_keeps_the_entry(self):  # AC8-r2
        self.delete_record("work-a")
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        synced_before = bar._synced
        self.make_snapshot_unwritable()
        screen = self.run_keys(bar, "u", "\r", "\x1b", "r", "q")
        self.assert_warning_visible(screen)
        self.assertEqual(self.tracebacks(screen), [])
        self.assertGreaterEqual(
            len(self.listing_frames(screen, "work-a", "missing")), 2,
            "the failed activation must leave the list open with the skipped row")
        self.assertGreater(bar._synced, synced_before,
                           "the `r` refresh must run and complete")
        self.assertEqual(bar.error, "")
        self.assertIsNone(bar.restore, "Esc closes the list after the failure")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], ["work-a"])
        self.assertEqual([e["work_id"] for e in bar.restore_entries], ["work-a"])
        self.assertIn("missing", self.frame(screen, 1))
        # Retry once the path is writable: the same activation drops the
        # entry permanently.
        self.restore_snapshot_parent()
        self.run_keys(bar, "u", "\r", "q")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])
        self.assertEqual(bar.restore_entries, [])

    def test_repeated_refresh_warns_once_per_episode_and_success_rearms(self):  # AC8-r3
        self.write_snapshot(self.entry("work-a"), self.entry("work-b"))
        bar = self.bar()
        synced_before = bar._synced
        self.make_snapshot_unwritable()
        # Esc dismisses into the failure episode (the list closes, both
        # entries stay), then `r` refreshes repeat the failure: one episode,
        # no duplicated warning, and every refresh completes.
        screen = self.run_keys(bar, "u", "\x1b", "r", "r", "q")
        self.assert_warning_visible(screen)
        self.assertEqual(self.tracebacks(screen), [])
        self.assertGreater(bar._synced, synced_before,
                           "the `r` refreshes must run and complete")
        self.assertEqual(bar.error, "")
        self.assertIsNone(bar.restore, "a failed dismiss closes the list")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()],
                         ["work-a", "work-b"])
        self.assertEqual([e["work_id"] for e in bar.restore_entries],
                         ["work-a", "work-b"])
        # Repeated refresh in the SAME episode warns no again: a fresh run
        # whose only action is another failing refresh draws no warning.
        screen2 = self.run_keys(bar, "r", "q")
        self.assert_no_warning(screen2)
        self.assertEqual(self.tracebacks(screen2), [])
        # A successful write rearms the episode: with the path writable again
        # the refresh's snapshot write succeeds.
        self.restore_snapshot_parent()
        screen3 = self.run_keys(bar, "r", "q")
        self.assertEqual(self.tracebacks(screen3), [])
        self.assertNotIn(str(self.root), sessions._snapshot_warned,
                         "a successful write must start a new warning episode")
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()],
                         ["work-a", "work-b"])
        # A later failure after that success is a new episode and warns again.
        self.make_snapshot_unwritable()
        screen4 = self.run_keys(bar, "u", "\x1b", "r", "q")
        self.assert_warning_visible(screen4)
        self.assertEqual(self.tracebacks(screen4), [])
        self.assertIn(str(self.root), sessions._snapshot_warned)
        self.assertIsNone(bar.restore)
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()],
                         ["work-a", "work-b"])
