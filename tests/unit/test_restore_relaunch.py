"""gmap-187 (AC 6): relaunch semantics of the restore list.

The real sidebar and restore modal are driven with a manual executor.  The
fixture tracker, private tmux server and native fixture commands are real;
only the platform probes and executor are substituted.  The snapshot lives
under this test's XDG_STATE_HOME.
"""
import os
import sys
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.fixtures import Fixture
from test_sidebar_keys import Screen
from gmap import sessions, sidebar

ENTER = 10
FAKE_SYSTEMD_RUN = (
    "import os, sys\n"
    "rest = sys.argv[sys.argv.index('--') + 1:]\n"
    "sys.exit(os.execvpe(rest[0], rest, dict(os.environ)))\n"
)
FAKE_SYSTEMCTL = (
    "import sys\n"
    "if 'show' in sys.argv:\n"
    "    print('inactive')\n"
    "sys.exit(0)\n"
)


class Job(Future):
    def result(self, timeout=None):
        if timeout is None and not self.done():
            raise AssertionError("the sidebar waited on unfinished background work")
        return super().result(timeout)

    def exception(self, timeout=None):
        if timeout is None and not self.done():
            raise AssertionError("the sidebar waited on unfinished background work")
        return super().exception(timeout)


class PendingJobs:
    """Executor-shaped runner whose jobs run only when the test completes them."""

    def __init__(self):
        self.pending = []

    def submit(self, fn, /, *args, **kwargs):
        job = Job()
        self.pending.append((job, fn, args, kwargs))
        return job

    def launches(self):
        return [item for item in self.pending if item[1] is sessions.launch]

    def run(self, target=sessions.launch):
        item = next(item for item in self.pending if item[1] is target)
        job, fn, args, kwargs = item
        if not job.set_running_or_notify_cancel():
            raise AssertionError("the job was already cancelled")
        try:
            job.set_result(fn(*args, **kwargs))
        except BaseException as exc:
            job.set_exception(exc)
        self.pending.remove(item)
        return job

    def shutdown(self, wait=True, *, cancel_futures=False):
        pass


class RestoreRelaunch(Fixture):
    def setUp(self):
        super().setUp()
        self.pin("GMAP_PLATFORM", "linux")
        self.state_dir = Path(self.temp.name) / "state"
        self.pin("XDG_STATE_HOME", str(self.state_dir))
        self.config_dir = Path(self.temp.name) / "config"
        (self.config_dir / "gmap").mkdir(parents=True)
        (self.config_dir / "gmap" / "config.toml").write_text(
            "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
            "[harness.gone-harness]\nkey = \"g\"\ncommand = [\"gone-harness\"]\n"
        )
        self.pin("XDG_CONFIG_HOME", str(self.config_dir))
        self.executable("systemd-run", FAKE_SYSTEMD_RUN)
        self.executable("systemctl", FAKE_SYSTEMCTL)
        self.viewer = sessions.tmux(
            "new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}", "sleep", "60"
        )
        sessions.tmux("set-option", "-w", "-t", self.viewer, "remain-on-exit", "on")
        self.runner = PendingJobs()
        self.bar = sidebar.Sidebar(self.root, self.viewer, self.runner)

    def pin(self, key, value):
        prior = os.environ.get(key)
        os.environ[key] = value
        self.addCleanup(
            lambda: os.environ.pop(key, None) if prior is None
            else os.environ.__setitem__(key, prior)
        )

    def entry(self, work_id, harness="claude", agent=None):
        return dict(root=str(self.root), work_id=work_id, harness=harness, agent=agent)

    def open_restore(self, *entries):
        sessions.snapshot_write(list(entries))
        self.bar.load_restore_candidates()
        self.bar.open_restore()
        self.assertIsNotNone(self.bar.restore)

    def launches(self):
        return [(args, kwargs) for _, fn, args, kwargs in self.runner.launches()]

    def alive(self, work_id):
        session = sessions.inspect(self.root, work_id)
        return session if session and session["state"] == "Alive" else None

    def frame(self):
        screen = Screen([], height=32, width=240)
        with patch("gmap.sidebar.curses.mousemask"), \
                patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"):
            self.bar.draw(screen)
        return "\n".join(screen.frames[-1])

    def test_restore_all_native_harness_absent_keeps_entry_and_isolated(self):  # AC6-r5
        self.open_restore(
            self.entry("work-a", harness="gone-harness"),
            self.entry("work-b", harness="claude"),
        )
        self.bar.restore_key(ord("a"))
        launches = self.launches()
        self.assertEqual(len(launches), 2)
        by_work = {args[1]["id"]: (args, kwargs) for args, kwargs in launches}
        self.assertEqual(set(by_work), {"work-a", "work-b"})
        for work_id, (args, kwargs) in by_work.items():
            self.assertEqual(args[0], str(self.root))
            self.assertEqual(args[3], "gone-harness" if work_id == "work-a" else "claude")
            self.assertIsNone(args[4])
            self.assertEqual(kwargs, {})
        for _ in range(2):
            self.runner.run(sessions.launch)
        self.bar.collect_launches()
        self.assertIsNone(self.alive("work-a"))
        self.assertIsNotNone(self.alive("work-b"))
        self.assertIn("launch: native harness unavailable", self.frame())
        remaining = {entry["work_id"] for entry in sessions.snapshot_read()}
        self.assertIn("work-a", remaining)
        offered = {
            entry["work_id"]
            for entry in sessions.restore_candidates(self.root, sessions.snapshot_read())
        }
        self.assertNotIn("work-b", offered)

    def test_double_activation_reports_starting_guard_without_duplicate(self):  # AC6-r6
        self.open_restore(self.entry("work-a"))
        self.bar.restore_activate()
        self.assertEqual(len(self.launches()), 1)
        self.bar.restore_activate()
        self.assertEqual(self.bar.message, "Starting; wait for its launch")
        self.assertEqual(len(self.launches()), 1)
        self.runner.run(sessions.launch)
        self.assertIsNotNone(self.alive("work-a"))
        self.assertEqual(len(self.launches()), 0)

    def test_agent_pick_from_restore_row_launches_that_row(self):  # gmap-202
        """A restore row without a recorded agent opens the chooser; Enter
        submits that row's launch with the picked agent, not a no-op."""
        self.open_restore(self.entry("work-a", harness="spectre"))
        self.bar.restore_key(10)
        self.assertEqual(self.launches(), [])  # The chooser intercepted the launch.
        self.assertIsNotNone(self.bar.agent_choice)
        self.bar.agent_key(10)  # Enter picks the highlighted (default) agent.
        self.assertIsNone(self.bar.agent_choice)
        self.assertEqual(len(self.launches()), 1)
        args, kwargs = self.launches()[0]
        self.assertEqual(args[1]["id"], "work-a")
        self.assertEqual(args[3], "spectre")
        self.assertEqual(args[4], sessions.default_agent(sessions.spectre_agents()))
        self.assertEqual(kwargs, {})

    def test_agent_pick_from_restore_row_launches_without_runner(self):  # gmap-202
        """Same pick on the synchronous path: the restore row launches."""
        self.open_restore(self.entry("work-a", harness="spectre"))
        bar = sidebar.Sidebar(self.root, self.viewer)
        bar.load_restore_candidates()
        bar.open_restore()
        bar.restore_key(10)
        self.assertIsNotNone(bar.agent_choice)
        bar.agent_key(10)
        self.assertIsNone(bar.agent_choice)
        self.assertIsNotNone(self.alive("work-a"))
