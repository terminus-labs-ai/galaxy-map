"""gmap-159 (spec macos-support.md Amendment 4): tmux failures carry tmux's
stderr, and a launch whose reserving new-session fails reports that stderr,
tries new-session once, leaves no owned session and never blocks the next
start.

Case rows transcribed here (all unit layer):

  AC21-r1  sessions.tmux(...) whose process exits 1 with stderr
           "X failed: detail\\n": ValueError, message exactly
           "tmux: X failed: detail".
  AC21-r2  the same with empty stderr: today's message,
           "tmux: " + str(CalledProcessError).
  AC22-r1  darwin launch on a private socket; a subprocess-boundary
           substitute makes the launch's new-session raise a plain
           CalledProcessError whose fork-failure text is only in its stderr:
           launch raises with that text, one new-session, no respawn-pane,
           inspect() finds no session; disarmed, the next start is Alive.
  AC22-r2  the same armed substitute through `gmap start work-a --harness
           claude` (cli.main in-process): the CLI fails and its stderr holds
           "gmap: tmux: create session failed: fork failed: Device not
           configured".

AC20-r4 stays in tests/test_sessions.py (test_failed_launch_reservation_never_
retries).

Boundaries substituted: tmux for AC21 (a fixture `tmux` executable on PATH
that exits 1, printing the scripted stderr), the platform (GMAP_PLATFORM=
darwin), the darwin sweep's ps (a fixture printing no rows), the tracker
(fixture `bd`), the native harness (fixture `claude`) and, for AC22, the
launch's new-session at subprocess.run; every other tmux call reaches the real
server on the Fixture's private socket."""
import contextlib
import io
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from gmap import cli, sessions
from tests.fixtures import Fixture

FORK_STDERR = "create session failed: fork failed: Device not configured\n"
FORK = "fork failed: Device not configured"

# Exits 1, writing GMAP_FAKE_TMUX_STDERR (possibly empty) to stderr.
FAKE_TMUX = (
    "import os, sys\n"
    'sys.stderr.write(os.environ.get("GMAP_FAKE_TMUX_STDERR", ""))\n'
    "sys.exit(1)\n"
)


class TmuxErrorMessage(Fixture):
    """AC21: the message of a failed sessions.tmux call."""

    def setUp(self):
        super().setUp()
        self.executable("tmux", FAKE_TMUX)

    def failing(self, stderr, *args):
        os.environ["GMAP_FAKE_TMUX_STDERR"] = stderr
        with self.assertRaises(ValueError) as caught:
            sessions.tmux(*args)
        return caught.exception

    def test_nonzero_exit_with_stderr_reports_stripped_stderr(self):  # AC21-r1
        error = self.failing("X failed: detail\n", "has-session", "-t", "nothing")
        self.assertEqual(str(error), "tmux: X failed: detail")

    def test_nonzero_exit_without_stderr_keeps_todays_message(self):  # AC21-r2
        args = ("has-session", "-t", "nothing")
        error = self.failing("", *args)
        today = subprocess.CalledProcessError(1, sessions.command(*args))
        self.assertEqual(str(error), "tmux: " + str(today))


class NewSessionForkFailure(Fixture):
    """AC22: the launch's new-session fails with the fork failure in stderr
    only."""

    def setUp(self):
        super().setUp()
        self.executable("ps", "import sys\nsys.exit(0)\n")
        os.environ["GMAP_PLATFORM"] = "darwin"
        self._run = subprocess.run
        self.argv = []
        self.armed = True

    def spy(self, *args, **kwargs):
        command = args[0] if args else kwargs["args"]
        argv = [str(part) for part in command]
        self.argv.append(argv)
        if self.armed and Path(argv[0]).name == "tmux" and "new-session" in argv:
            raise subprocess.CalledProcessError(1, argv, stderr=FORK_STDERR)
        return self._run(*args, **kwargs)

    def tmux_calls(self, marker):
        return [argv for argv in self.argv
                if Path(argv[0]).name == "tmux" and any(marker in part for part in argv)]

    def start(self):
        folder = dict(path=self.root / "a", name="a", label="project:a")
        with patch("subprocess.run", side_effect=self.spy):
            return sessions.start(self.root, self.records[0], folder, "claude", warmup=False)

    def test_launch_reports_fork_failure_once_and_leaves_nothing(self):  # AC22-r1
        # The substitute's error holds the fork text in stderr only.
        self.assertNotIn(FORK, str(subprocess.CalledProcessError(1, ["tmux"], stderr=FORK_STDERR)))
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertIn(FORK, str(caught.exception))
        self.assertEqual(len(self.tmux_calls("new-session")), 1, self.argv)
        self.assertEqual(self.tmux_calls("respawn-pane"), [])
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.armed = False
        session = self.start()
        self.assertEqual(session["state"], "Alive")
        self.wait_output(session, "NATIVE")

    def test_cli_start_prints_the_tmux_stderr(self):  # AC22-r2
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.root)
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(sys, "argv", ["gmap", "start", "work-a", "--harness", "claude"]), \
                patch("subprocess.run", side_effect=self.spy), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main()
        self.assertNotEqual(code, 0, stdout.getvalue())
        self.assertIn("gmap: tmux: create session failed: fork failed: Device not configured",
                      stderr.getvalue())
