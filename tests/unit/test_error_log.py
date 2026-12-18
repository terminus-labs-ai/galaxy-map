"""gmap-151 (AC1, AC4): every tracker-read failure appends its full context
to a gmap error log.

The log file is $XDG_STATE_HOME/gmap/errors.log, defaulting to
~/.local/state/gmap/errors.log when XDG_STATE_HOME is unset (Wanted 1;
Acceptance 3).  One entry is appended per failure and carries, at minimum:
an ISO timestamp, the resolved tracker root, the full bd argv verbatim and
every line of bd's stderr verbatim.  The log is append-only -- a second
failure leaves the first entry intact -- and nothing is ever written inside
the tracker root.

The read is exercised through the real producer, gmap.tracker.invoke, whose
failure is a real child process: a `bd` stand-in on a scratch PATH that exits
nonzero with a multi-line stderr.  The stderr the log must carry is therefore
what the real subprocess plumbing captured.  Everything else the read touches
(the beads client directory) is a temp dir.
"""
import os
import re
import sys
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from gmap import tracker  # noqa: E402


def stdline(i):
    return "line-%02d " % i + "x" * 40  # ~48 chars per line.


STDERR = "\n".join(stdline(i) for i in range(1, 4))  # 3 lines, ~300 chars.

ISO = re.compile(r"\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}")


class ErrorLogBase(TestCase):
    """Real tracker.invoke against a failing bd on a scratch PATH; the log
    path is resolved from the live environment, so the default resolution is
    tested end to end rather than from a constant."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gmap-errlog-")
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.root = base / "root"
        (self.root / ".beads").mkdir(parents=True)
        self.bin = base / "bin"
        self.bin.mkdir()
        # The bd stand-in: always fails with the case's stderr.
        (self.bin / "bd").write_text(
            "#!" + sys.executable + "\n"
            "import sys\n"
            "print(" + repr(STDERR) + ", file=sys.stderr)\n"
            "sys.exit(3)\n"
        )
        os.chmod(self.bin / "bd", 0o755)
        self.state_home = base / "xdg-state"
        self.home = base / "home"
        self.home.mkdir()
        # BEADS_DIR must be unset so tracker.beads_dir falls back to
        # root/.beads; the test env is otherwise a copy of the current env.
        env = dict(os.environ)
        env.pop("BEADS_DIR", None)
        env.update({
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "HOME": str(self.home),
            "XDG_STATE_HOME": str(self.state_home),
            "TMPDIR": self.temp.name,
        })
        self.env = env
        # BEADS_DIR must be gone from the PROCESS environment too, not just
        # from the env dict env_patch later applies: tracker.beads_dir (which
        # the test itself calls to compute the expected --db token) reads
        # the live os.environ, and the runner's own BEADS_DIR points at a
        # real ledger the test root has nothing to do with.  Restored on
        # cleanup so no sibling test sees a stripped environment.
        saved = os.environ.get("BEADS_DIR")
        os.environ.pop("BEADS_DIR", None)
        self.addCleanup(lambda: os.environ.__setitem__("BEADS_DIR", saved)
                        if saved is not None else os.environ.pop("BEADS_DIR", None))

    def env_patch(self, state_home=True, home=True):
        """Apply the test env (no BEADS_DIR, scratch PATH, temp HOME /
        XDG_STATE_HOME as requested).  Returns a context manager; on exit
        the environment is restored exactly."""
        env = dict(self.env)
        if not state_home:
            env.pop("XDG_STATE_HOME")
        if not home:
            env.pop("HOME")
        saved = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        import contextlib
        @contextlib.contextmanager
        def _cm():
            yield
            os.environ.clear()
            os.environ.update(saved)
        return _cm()

    def fail_read(self):
        """One tracker read through the real producer; returns the raised
        ValueError."""
        try:
            tracker.invoke(self.root, "list")
        except ValueError as exc:
            return exc
        self.fail("tracker.invoke did not fail")

    def full_argv(self):
        return ["bd", "--readonly", "--sandbox", "--db",
                str(tracker.beads_dir(self.root.resolve())), "--json", "list"]

    def default_log(self):
        """Where the log must land under the environment in effect."""
        xdg = os.environ.get("XDG_STATE_HOME")
        if xdg:
            return Path(xdg) / "gmap" / "errors.log"
        return Path(os.environ["HOME"]) / ".local" / "state" / "gmap" / "errors.log"

    def nothing_in_root(self):
        """The log is never written inside the tracker root."""
        for extra in self.root.rglob("*"):
            self.assertNotEqual(extra.name, "errors.log",
                                "errors.log was written inside the tracker root")
        self.assertFalse((self.root / "errors.log").exists())


class AC1LogEntry(ErrorLogBase):
    """AC1-r1: a tracker.invoke child failing with a 3-line ~300-char stderr,
    with XDG_STATE_HOME at a temp dir, leaves one entry in errors.log holding
    the ISO timestamp, the resolved tracker root, the full bd argv verbatim
    and every stderr line verbatim."""

    def test_failed_read_appends_one_full_context_entry(self):
        with self.env_patch():
            self.fail_read()
            log = self.default_log()  # resolve while env is in effect
        self.assertTrue(log.is_file(), "errors.log was not created at %s" % log)
        text = log.read_text()
        # One entry per failure: the read failed exactly once, so each
        # per-failure marker appears exactly once.
        self.assertEqual(text.count(str(self.root.resolve())), 1,
                         "one entry per failure (tracker root once): %r" % text)
        self.assertEqual(text.count(stdline(1)), 1,
                         "one entry per failure (stderr line once): %r" % text)
        self.assertTrue(ISO.search(text), "no ISO timestamp in the entry: %r" % text)
        # The full bd argv, verbatim, token by token.
        for token in self.full_argv():
            self.assertIn(token, text, "argv token missing from log: %r" % token)
        # Every stderr line, verbatim.
        for line in STDERR.split("\n"):
            self.assertIn(line, text, "stderr line missing from log: %r" % line)
        self.nothing_in_root()


class AC4LogLocationAndAppend(ErrorLogBase):
    """AC4-r1: with XDG_STATE_HOME unset and HOME at a temp dir the entry
    lands at $HOME/.local/state/gmap/errors.log; with XDG_STATE_HOME set it
    lands at $XDG_STATE_HOME/gmap/errors.log.  Neither run writes anything
    inside the tracker root, and a second append leaves the first entry
    intact (append-only)."""

    def test_default_home_path_append_only_and_never_in_root(self):
        with self.env_patch(state_home=False):
            self.fail_read()
            first_log = self.default_log()
        self.assertTrue(first_log.is_file(),
                        "errors.log not at %s (HOME default)" % first_log)
        first = first_log.read_text()
        self.assertTrue(ISO.search(first))
        for line in STDERR.split("\n"):
            self.assertIn(line, first)
        self.nothing_in_root()

        # Second failure: the first entry stays intact (append-only).
        with self.env_patch(state_home=False):
            self.fail_read()
        second = first_log.read_text()
        self.assertTrue(second.startswith(first),
                        "second append overwrote the first entry")
        self.assertEqual(second.count(stdline(1)), 2, "two failures: two entries")
        self.nothing_in_root()

    def test_xdg_state_home_path_wins_and_never_in_root(self):
        with self.env_patch():  # XDG_STATE_HOME set: it wins over HOME.
            self.fail_read()
            log = self.default_log()
        self.assertEqual(log, self.state_home / "gmap" / "errors.log")
        self.assertTrue(log.is_file(), "errors.log not at %s" % log)
        text = log.read_text()
        self.assertTrue(ISO.search(text))
        for line in STDERR.split("\n"):
            self.assertIn(line, text)
        self.nothing_in_root()
        # The HOME default was not used.
        self.assertFalse(
            (self.home / ".local" / "state" / "gmap" / "errors.log").exists())
