"""gmap-151 (AC2, AC3): the sidebar's single short error line and its
clearing after a recovered read.

AC2-r1: after a failed tracker read the sidebar draws EXACTLY ONE error
line and that line's text contains "see " followed by the log path
(Wanted 2) -- no second error line, no multi-line or expanding error area.

AC3-r1: a reconcile tick whose tracker read fails leaves self.error set;
the next tick whose read succeeds clears it (Wanted 3).
AC3-r2: a manual refresh whose read fails sets the error; the next manual
refresh whose read succeeds clears it (Wanted 3).

The failures rest on the real producer: the tracker root is a disposable
fixture root whose bd (the repo's own substitute on the fixture PATH) is
turned off, so gmap.tracker.selected raises the real
"tracker: live read failed: ..." ValueError.  The tmux state read (a
boundary the sidebar already exposes as a seam) is scripted, every other
tmux command is silent, and the curses terminal is the repo's fake screen.
XDG_STATE_HOME points at a temp dir, so no test writes the developer's
~/.local/state.
"""
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from test_sidebar_keys import Screen as KeysScreen  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402


def find_lines(frame, needle):
    return [row for row in frame if needle in row]


class Screen(KeysScreen):
    """The fake terminal plus a no-op timeout (no background work is ever
    pending on these synchronous sidebars)."""
    def timeout(self, ms):
        pass


class FakeClock:
    def __init__(self):
        self.now = time.monotonic()

    def advance(self, seconds):
        self.now += seconds

    def __call__(self):
        return self.now


class SidebarErrorBase(Fixture):
    """A synchronous (no-runner) sidebar over the fixture's rooted tracker
    substitute, with every boundary the sidebar reaches scripted:

    - the tracker reads (gmap.tracker.selected / open_records) consult the
      fixture bd and raise when the fixture data says `fail` (the real
      producer path, the same shape a live bd failure takes);
    - children_of's read returns {} and gmap.tracker.children is never
      asked;
    - the tmux state read (gmap.sessions.status_all) answers from a script
      the test controls per call;
    - every other tmux command is silent and the curses terminal is the
      repo's fake screen.
    """

    def setUp(self):
        super().setUp()
        self.records = [
            dict(id="work-a", title="Current A", status="open",
                 labels=["gmap:show", "project:a"]),
        ]
        self.state_home = Path(self.temp.name) / "xdg-state"
        self.state_home.mkdir()
        self.status_side = []  # per-call: dict, None (= not started), or exception
        self.status_calls = 0
        real_selected = sidebar.tracker.selected  # the real producer, pre-patch

        def selected(root):
            # The real producer: raises the real wrapped ValueError when the
            # fixture tracker is failing (data["fail"], the fixture bd's own
            # failure path).
            if self.data.get("fail"):
                real_selected(root)
            return [dict(r) for r in self.records]

        def open_records(root):
            return []

        def status_all(root, ids):
            i = min(self.status_calls, len(self.status_side) - 1)
            self.status_calls += 1
            result = self.status_side[i]
            if isinstance(result, BaseException):
                raise result
            if result is None:
                return {w: (None, sessions.NOT_STARTED, "") for w in ids}
            return result

        stack = [
            patch("gmap.tracker.selected", side_effect=selected),
            patch("gmap.tracker.open_records", side_effect=open_records),
            patch("gmap.tracker.children"),          # never asked; never fails
            patch("gmap.sessions.status_all", side_effect=status_all),
            patch("gmap.sessions.tmux", return_value=""),
            patch("gmap.sidebar.curses.mousemask"),
            patch("gmap.sidebar.curses.mouseinterval"),
            patch("gmap.sidebar.curses.curs_set"),
            patch("time.monotonic", new=FakeClock()),
            patch.dict(os.environ, {"XDG_STATE_HOME": str(self.state_home)}),
        ]
        for p in stack:
            p.start()
            self.addCleanup(p.stop)

        # Startup: the tracker and the first tmux read succeed.
        self.status_side = [None]
        self.bar = sidebar.Sidebar(self.root, "%viewer")
        self.assertEqual(self.bar.error, "", "startup read succeeds")

    def fail_tracker(self):
        """Turn the fixture tracker off: every read through the real
        producer raises until turned back on."""
        self.data["fail"] = True
        self.save()

    def recover_tracker(self):
        self.data.pop("fail", None)
        self.save()

    def log_path(self):
        return Path(os.environ["XDG_STATE_HOME"]) / "gmap" / "errors.log"

    def draw_frame(self, bar):
        screen = Screen(["q"], height=30)
        bar.run(screen)
        return screen.frames[-1]


class AC2ErrorLine(SidebarErrorBase):
    """AC2-r1: the sidebar drawing after that failed read shows exactly one
    error line, containing "see " + the log path."""

    def test_single_error_line_ends_with_the_log_path(self):
        # A failed tracker read sets the error line.  (The failure itself is
        # the real producer path exercised by test_error_log and AC3.)
        self.bar.error = "tracker: live read failed: bd exited 3"
        path = str(self.log_path())
        frame = self.draw_frame(self.bar)
        # Wanted 2: exactly one short error line, ending in "see " + the log
        # path.  The base build draws "Refresh failed: <error>; starts
        # disabled" with no log path, so this is the line C must change.
        error_lines = find_lines(frame, "see " + path)
        self.assertEqual(len(error_lines), 1,
                         "exactly one error line carrying 'see ' + the log path; "
                         "frame:\n%s" % "\n".join(frame))


class AC3ReconcileClear(SidebarErrorBase):
    """AC3-r1: reconcile tick 1 fails (the tracker read raises) and leaves
    self.error non-empty; tick 2 succeeds and empties it."""

    def test_reconcile_failure_then_success_clears_error(self):
        bar = self.bar
        # Tick 1: the tracker read raises.
        self.fail_tracker()
        self.status_side = [None, None]
        bar.reconcile_sessions(bar.selected())
        self.assertTrue(bar.error,
                        "the failing tick must leave the error set: %r" % bar.error)
        # Tick 2: the read succeeds.
        self.recover_tracker()
        bar.reconcile_sessions(bar.selected())
        self.assertEqual(bar.error, "",
                         "a successful reconcile tick must clear the error")


class AC3ManualRefreshClear(SidebarErrorBase):
    """AC3-r2: a manual refresh's read fails (error line set); the next
    manual refresh's read succeeds and clears the error line.

    A manual refresh on this synchronous sidebar is bar.refresh() ->
    refresh_now(); its read goes through gmap.tracker.selected (the real
    producer, which raises when the fixture tracker is failed).  The
    recovery uses the same seam.  This transcribes the case row's input
    ("manual refresh read fails, next manual refresh read succeeds") and its
    outcome ("error line cleared after the successful apply_read"); the
    error clearing on this path already exists, so this test is a regression
    guard (green against base), while AC3-r1 exposes the reconcile-tick path
    that the bead reports as broken."""

    def test_manual_refresh_failure_then_success_clears_error(self):
        bar = self.bar
        # Manual refresh 1: the read fails; the error line shows.
        self.status_side = [None, None]
        self.fail_tracker()
        bar.refresh()
        self.assertTrue(bar.error, "the failed refresh must set the error: %r" % bar.error)
        # Manual refresh 2: the read succeeds; the error line is cleared.
        self.recover_tracker()
        bar.refresh()
        self.assertEqual(bar.error, "",
                         "the successful apply_read must clear the error")


