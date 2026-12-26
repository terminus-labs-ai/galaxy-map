"""gmap-186 (AC 3, 4, 5, 8): restore candidates and the sidebar's restore list.

Boundaries substituted: the platform (GMAP_PLATFORM=linux with fake
systemd-run and systemctl), the native harnesses (fixtures) and tmux (a
private socket server).  The snapshot lives under a per-test XDG_STATE_HOME,
so the tests never touch the developer's ~/.local/state.

The picker conventions these tests transcribe are the existing work-picker
modal's: list navigation keys, Enter activation, Esc/q dismissal, and the
status footer's hint composition.
"""
import json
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


class RestoreCandidates(Fixture):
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

    # Helpers -------------------------------------------------------------
    def pin(self, key, value):
        prior = os.environ.get(key)
        os.environ[key] = value
        self.addCleanup(lambda: os.environ.pop(key, None) if prior is None
                        else os.environ.__setitem__(key, prior))

    def folder(self, name="a"):
        return dict(path=self.root / name, name=name, label="project:" + name)

    def entry(self, work_id, root=None, harness="claude", agent="miranda"):
        return dict(root=str(self.root if root is None else root),
                    work_id=work_id, harness=harness, agent=agent)

    def write_snapshot(self, *entries):
        sessions.snapshot_write(list(entries))

    def config(self, text):
        home = Path(self.temp.name) / "config-home"
        directory = home / "gmap"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "config.toml").write_text(text)
        self.pin("XDG_CONFIG_HOME", str(home))
        self.env["XDG_CONFIG_HOME"] = str(home)

    def snapshot(self):
        return sessions.snapshot_path()

    def record(self, index):
        return self.records[index]

    def bar(self):
        return sidebar.Sidebar(self.root, self.viewer)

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

    def body(self, screen, index=-1):
        return "\n".join(screen.frames[index][1:20])

    def start(self, index=0, harness="claude", agent=None):
        return sessions.start(self.root, self.record(index), self.folder(),
                              harness, agent=agent, warmup=False)

    def candidates(self, entries=None, root=None):
        return sessions.restore_candidates(
            self.root if root is None else root,
            sessions.snapshot_read() if entries is None else entries)

    # AC 3 ----------------------------------------------------------------
    def test_footer_offers_restore_and_u_lists_both_candidates(self):  # AC3-r1
        self.write_snapshot(self.entry("work-a"), self.entry("work-b", harness="spectre"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "q", "q")
        self.assertIn("u: restore 2 sessions", self.footer(screen, 0))
        listing = self.frame(screen, 1)
        self.assertIn("work-a", listing)
        self.assertIn("work-b", listing)
        self.assertIn("claude", listing)
        self.assertIn("spectre", listing)
        self.assertIn("miranda", listing)

    def test_another_roots_entry_never_appears_in_list_or_count(self):  # AC3-r2
        other = Path(self.temp.name) / "other-root"
        other.mkdir()
        self.write_snapshot(self.entry("work-a"), self.entry("work-b", root=other))
        self.assertEqual([e["work_id"] for e in self.candidates()], ["work-a"])
        bar = self.bar()
        screen = self.run_keys(bar, "u", "q", "q")
        self.assertIn("u: restore 1 sessions", self.footer(screen, 0))
        listing = self.frame(screen, 1)
        self.assertIn("work-a", listing)
        self.assertNotIn("work-b", listing)

    def test_a_live_pane_is_not_a_candidate_and_offers_nothing(self):  # AC3-r3
        session = self.start(index=0)
        self.write_snapshot(self.entry("work-a"))
        self.assertEqual(self.candidates(), [])
        bar = self.bar()
        screen = self.run_keys(bar, "q")
        self.assertNotIn("restore", self.footer(screen, 0).lower())
        self.assertIsNotNone(sessions.inspect(self.root, "work-a"))
        self.assertEqual(session["state"], "Alive")

    def test_no_agent_row_and_normal_start_path_activation(self):  # AC3-r4
        self.write_snapshot(self.entry("work-a", harness="spectre", agent=None))
        self.assertEqual(self.candidates()[0]["agent"], None)
        bar = self.bar()
        # Enter on the row renders `(no agent)`; activation then takes the
        # normal start path: the agent chooser for a roster harness.
        screen = self.run_keys(bar, "u", "\r", "q", "q")
        listing = self.frame(screen, 1)
        self.assertIn("(no agent)", listing)
        self.assertIn("work-a", listing)
        self.assertIn("spectre", listing)
        chooser = self.frame(screen, 2)
        self.assertIn("Choose agent", chooser)
        self.assertIn("EDI", chooser)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_no_candidates_at_start_renders_no_offer(self):  # AC3-r5
        bar = self.bar()
        screen = self.run_keys(bar, "q")
        self.assertNotIn("restore", self.footer(screen, 0).lower())

    # gmap-191 AC2/3: the restore key rides the effective action key map.
    def test_default_restore_key_opens_the_list_and_is_noop_without_candidates(self):  # AC2-r1/r2
        """AC2: with two candidates the default footer offers u and u opens
        the real restore list; with no candidates u consumes no action."""
        self.write_snapshot(self.entry("work-a"), self.entry("work-b"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "q", "q")
        self.assertIn("u: restore 2 sessions", self.footer(screen, 0))
        self.assertIn("Restore sessions", self.frame(screen, 1))
        self.assertIn("work-a", self.frame(screen, 1))
        self.assertIn("work-b", self.frame(screen, 1))

        self.write_snapshot()  # No candidates: the same key is a no-op.
        bar = self.bar()
        screen = self.run_keys(bar, "u", "q")
        self.assertIsNone(bar.restore)
        self.assertNotIn("restore", self.footer(screen, 0).lower())

    def test_remap_restore_to_r_and_old_u_does_nothing(self):  # AC3-r1
        """AC3-r1: [keys] restore = "R" changes both the footer offer and
        the main-view key; the old u key no longer opens the list."""
        self.config('[keys]\nrestore = "R"\n')
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "R", "q", "q")
        self.assertIn("R: restore 1 sessions", self.footer(screen, 0))
        self.assertNotIn("u: restore", self.footer(screen, 0))
        self.assertNotIn("Restore sessions", self.frame(screen, 1))
        self.assertIn("Restore sessions", self.frame(screen, 2))
        self.assertIn("work-a", self.frame(screen, 2))

    # AC 4 ----------------------------------------------------------------
    def test_closed_record_row_is_refused_and_drops_its_entry(self):  # AC4-r1
        self.records[0]["status"] = "closed"
        self.save()
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "\r", "q", "q")
        listing = self.frame(screen, 1)
        self.assertIn("work-a", listing)
        self.assertIn("closed", listing)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertEqual(sessions.snapshot_read(), [])

    def test_deleted_record_row_is_missing_and_drops_its_entry(self):  # AC4-r2
        self.data["records"] = [r for r in self.records if r["id"] != "work-a"]
        self.save()
        self.write_snapshot(self.entry("work-a"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "\r", "q", "q")
        listing = self.frame(screen, 1)
        self.assertIn("work-a", listing)
        self.assertIn("missing", listing)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertEqual(sessions.snapshot_read(), [])

    # AC 5 ----------------------------------------------------------------
    def test_dismiss_removes_listed_entries_and_u_reports_nothing(self):  # AC5-r1
        self.write_snapshot(self.entry("work-a"), self.entry("work-b"))
        bar = self.bar()
        screen = self.run_keys(bar, "u", "\x1b", "u", "q")
        self.assertEqual(sessions.snapshot_read(), [])
        after = self.frame(screen, 3)
        self.assertNotIn("work-a", after)
        self.assertNotIn("work-b", after)
        self.assertNotIn("restore", self.footer(screen, 3).lower())

    # AC 8 ----------------------------------------------------------------
    def test_corrupt_snapshot_starts_normally_and_refresh_completes(self):  # AC8-r1
        self.snapshot().parent.mkdir(parents=True)
        self.snapshot().write_bytes(b"{ not json")
        bar = self.bar()
        screen = self.run_keys(bar, "r", "q")
        self.assertIn("Galaxy Map", self.frame(screen, 0))
        self.assertNotIn("Traceback", self.frame(screen, -1))
        self.assertEqual(sessions.snapshot_read(), [])
        self.assertFalse(bar.error)
