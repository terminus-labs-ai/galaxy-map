"""gmap-47: a failed or slow resize keeps the sidebar loop running; a failed
viewer kill-pane on exit still exits main() cleanly with a short report.

AC1: KEY_RESIZE -> resize-pane failure (non-zero exit or timeout) leaves the
loop running (the next key is consumed, q still quits) and shows the error in
the drawn frame; the next KEY_RESIZE retries the resize-pane call, and
timeout ticks touch tmux not at all (no per-tick retry while tmux is down).
AC2: other tmux failures raised inside run() (the open action's select-pane)
still propagate out of run(); KEY_RESIZE alone is tolerant.
AC3: main() returns 0 and reports that the viewer pane may remain (no
traceback) when the exit kill-pane times out or the tmux binary is gone; the
existing "gmap: <error>" ValueError path is unchanged.
AC4: tmux is faked at the process boundary (gmap.sidebar.subprocess.run) and
run() is driven through the scripted cell-grid screen.

Boundaries substituted: the tmux process (subprocess.run in gmap.sidebar),
the tracker read, curses.wrapper and the curses terminal."""
import contextlib
import curses
import io
import os
import subprocess
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from tests.fixtures import pin_config_home
from tests.unit.test_background_reads import Script
from tests.unit.test_row_format import Screen, line
from gmap import sessions, sidebar

CALLS = []  # Every patched subprocess.run, in order: ("who", argv).


def calls(op):
  return [argv for _who, argv in CALLS if op in argv]


def fake_process(broken):
  """Process-boundary fake for gmap.sidebar.subprocess.run.  broken maps a
  tmux operation to a raises(...) marker.  A check=True call (sessions.tmux)
  fails as a non-zero exit, which sessions.tmux turns into
  ValueError('tmux: ...').  A check-less call (main()'s kill-pane) raises the
  marker's own exception instance — TimeoutExpired or OSError travel exactly
  as the real subprocess.run would raise them.  Any other call succeeds with
  empty stdout."""

  def run(argv, **kwargs):
    CALLS.append(("run", list(argv)))
    op = argv[1] if argv[0] == "tmux" else argv[0]
    handler = broken.get(op)
    if handler is not None:
      if kwargs.get("check"):  # sessions.tmux: a non-zero exit becomes ValueError.
        raise subprocess.CalledProcessError(1, argv, "", "fixture: tmux rejected")
      _mode, factory = handler
      raise factory(list(argv))
    return subprocess.CompletedProcess(argv, 0, "", "")

  return run


def raises(factory):
  """A broken-map factory marker: this operation makes subprocess.run raise
  factory(argv), the exception instance the real boundary would raise."""
  return ("raises", factory)


class ResizeLoop(TestCase):
  """AC1 and AC2: run()'s resize tolerance, driven through the fake screen."""

  def setUp(self):
    CALLS.clear()
    pin_config_home()
    temp = tempfile.TemporaryDirectory(prefix="gmap-resize-")
    self.addCleanup(temp.cleanup)
    self.root = Path(temp.name).resolve()
    env = self.enterContext(patch.dict("os.environ"))
    env["TMUX_PANE"] = "%7"
    for target in (
      "curses.has_colors",
      "curses.mousemask",
      "curses.mouseinterval",
      "curses.curs_set",
      "curses.doupdate",
    ):
      self.enterContext(patch("gmap.sidebar." + target, return_value=None))

  def sidebar(self):
    bar = sidebar.Sidebar(self.root, "%viewer")
    bar.runner = None  # Synchronous reads only; the loop itself starts idle.
    return bar

  def frames_containing(self, frames, needle):
    return [
      position
      for position, frame in enumerate(frames)
      if needle in "\n".join(line(frame, y) for y in range(len(frame)))
    ]

  def test_resize_timeout_keeps_the_loop_visible_and_retries(self):
    """AC1 (timeout end to end): the timeout arrives as ValueError from
    sessions.tmux; the loop survives it, draws the message, consumes the
    next key ("a" switches to all mode), retries exactly once per later
    KEY_RESIZE, and quits normally."""
    self.enterContext(patch(
      "gmap.sidebar.subprocess.run",
      side_effect=fake_process({"resize-pane": raises(
        lambda argv: subprocess.TimeoutExpired(argv, 10)
      )}),
    ))
    bar = self.sidebar()
    screen = Screen([curses.KEY_RESIZE, "a", curses.KEY_RESIZE, "q"])
    bar.run(screen)  # Returns normally: run() outlived the failed resize.
    self.assertEqual(len(calls("resize-pane")), 2)
    marked = self.frames_containing(screen.frames, "tmux:")
    self.assertTrue(marked, "the resize failure never reached the drawn frame")
    self.assertTrue(all(position >= 1 for position in marked))
    self.assertTrue(self.frames_containing(screen.frames, "Galaxy Map: show"))

  def test_resize_nonzero_exit_keeps_the_loop(self):
    """AC1 (non-zero exit): a check=True failure — the exact path
    sessions.tmux turns into ValueError — leaves the loop running with a
    visible message, and q still exits."""
    self.enterContext(patch(
      "gmap.sidebar.subprocess.run",
      side_effect=fake_process({"resize-pane": raises(
        lambda argv: RuntimeError("fixture")
      )}),
    ))
    bar = self.sidebar()
    screen = Screen([curses.KEY_RESIZE, "a", "q"])
    bar.run(screen)
    self.assertEqual(len(calls("resize-pane")), 1)
    self.assertTrue(self.frames_containing(screen.frames[1:], "tmux:"))

  def test_idle_ticks_do_not_retry_a_failed_resize(self):
    """AC1 (pinned): the retry rides KEY_RESIZE, never the tick.  After a
    failed resize, timeout ticks (get_wch raising curses.error, as real
    curses does) and passed reconcile deadlines produce zero further tmux
    calls."""
    self.enterContext(patch(
      "gmap.sidebar.subprocess.run",
      side_effect=fake_process({"resize-pane": raises(
        lambda argv: RuntimeError("fixture")
      )}),
    ))
    bar = self.sidebar()
    screen = Script(None, [curses.KEY_RESIZE])

    def on_tick(_self):  # After the first idle tick, arm the quit key.
      if not screen.keys:
        screen.keys.append("q")

    self.enterContext(patch.object(sidebar.Sidebar, "reconcile_due", on_tick))
    bar.run(screen)
    self.assertEqual(len(calls("resize-pane")), 1)

  def drag_run(self, sizes):
    """A subprocess fake that answers display-message with scripted
    "window_width pane_width window_panes" strings and records every
    resize-pane -x width."""
    repins = []
    feed = iter(sizes)

    def run(argv, **kwargs):
      CALLS.append(("run", list(argv)))
      if argv[0] == "tmux" and argv[1] == "display-message":
        return subprocess.CompletedProcess(argv, 0, next(feed, sizes[-1]), "")
      if argv[0] == "tmux" and argv[1] == "resize-pane":
        repins.append(argv[argv.index("-x") + 1])
      return subprocess.CompletedProcess(argv, 0, "", "")

    self.enterContext(patch("gmap.sidebar.subprocess.run", side_effect=run))
    return repins

  def test_divider_drag_width_is_adopted(self):
    """A pane resize that leaves the window width unchanged is the user
    dragging the divider: its width is adopted and re-pinned, so it sticks."""
    repins = self.drag_run(["200 70 2"])  # window still 200, pane dragged to 70.
    bar = self.sidebar()
    bar._window_cols = 200  # the window width seen before the drag
    bar.run(Screen([curses.KEY_RESIZE, "q"]))
    self.assertEqual(bar.pane_width, 70)
    self.assertEqual(repins[-1], "70")

  def test_window_resize_keeps_the_pinned_width(self):
    """A resize that changes the window width is a terminal resize, not a drag:
    the pane_width (default WIDTH) is kept and re-pinned, not overwritten."""
    repins = self.drag_run(["150 40 2"])  # window shrank 200->150; pane squeezed.
    bar = self.sidebar()
    bar._window_cols = 200
    bar.run(Screen([curses.KEY_RESIZE, "q"]))
    self.assertEqual(bar.pane_width, sidebar.WIDTH)
    self.assertEqual(repins[-1], str(sidebar.WIDTH))

  def test_pane_death_reflow_is_not_adopted_as_a_drag(self):
    """gmap-196: after the viewer pane died, tmux re-flows the window holding
    the window width while the sidebar grows — that is not a divider drag
    (the drag keeps both panes), so the blown-up width is not adopted."""
    repins = self.drag_run(["200 118 1"])  # viewer gone: one pane, grown wide.
    bar = self.sidebar()
    bar._window_cols = 200
    bar.run(Screen([curses.KEY_RESIZE, "q"]))
    self.assertEqual(bar.pane_width, sidebar.WIDTH)
    self.assertEqual(repins[-1], str(sidebar.WIDTH))

  def test_other_tmux_failures_still_propagate(self):
    """AC2: a tmux failure from the open action (its select-pane, on the
    viewer path) is not swallowed — it escapes run() exactly as before; only
    the resize call is tolerant."""
    def alive(root, work_id):  # A live row keeps show() on the viewer path.
      return (
        dict(name="$" + work_id, pane="%" + work_id, state="Alive", pid="1",
             workspace=str(root), harness="claude"),
        "Alive",
        "",
      )

    records = [
      dict(id="work-a", title="Alpha", status="open", labels=["gmap:show"]),
      dict(id="work-b", title="Beta", status="open", labels=["gmap:show"]),
    ]
    # The tracker module attribute, not gmap.sidebar.tracker.selected: the
    # latter would bleed into other unit tests sharing the process.
    self.enterContext(patch.object(sidebar.tracker, "selected", return_value=records))
    self.enterContext(patch("gmap.mapping.discover", return_value=([], [])))
    self.enterContext(patch("gmap.sessions.status", side_effect=alive))
    self.enterContext(patch(
      "gmap.sidebar.subprocess.run",
      # select-pane (the open action, after show()) always fails; anything
      # else at this boundary succeeds, so the raised ValueError can only
      # come from the open action.
      side_effect=fake_process({"select-pane": raises(
        lambda argv: RuntimeError("fixture: select refused")
      )}),
    ))
    bar = self.sidebar()
    self.assertEqual(len(bar.rows), 2)  # Constructor refresh sync-loads rows.
    self.assertEqual(bar.shown, "$work-a")  # Alive at load: show() ran, and
    self.assertEqual(len(calls("respawn-pane")), 1)  # the viewer now shows it.
    screen = Screen([10, "q"])  # Enter opens; it must not be reached.
    with self.assertRaises(ValueError) as raised:
      bar.run(screen)
    self.assertTrue(str(raised.exception).startswith("tmux:"))
    self.assertEqual(screen.keys, ["q"], "run() must exit at the failure")
    self.assertEqual(calls("resize-pane"), [])


class ViewerCleanupExit(TestCase):
  """AC3: main()'s exit cleanup survives a failing viewer kill-pane."""

  def setUp(self):
    CALLS.clear()
    pin_config_home()
    temp = tempfile.TemporaryDirectory(prefix="gmap-cleanup-")
    self.addCleanup(temp.cleanup)
    self.root = Path(temp.name).resolve()
    self.enterContext(patch.dict("os.environ", {"TMUX_PANE": "%sidebar"}))
    self.enterContext(patch("gmap.sidebar.ThreadPoolExecutor"))
    self.enterContext(patch("gmap.sidebar.curses.mousemask"))
    self.enterContext(patch("gmap.sidebar.curses.mouseinterval"))
    self.enterContext(patch("gmap.sidebar.curses.curs_set"))
    previous = os.getcwd()
    os.chdir(self.root)  # main() takes the root from the working directory.
    self.addCleanup(os.chdir, previous)

  def drive_main(self, broken):
    """Run sidebar.main() over a scripted screen; broken is the {operation:
    factory} map feeding the sidebar's own subprocess boundary.  Returns
    (result, stderr text)."""
    self.enterContext(patch(
      "gmap.sidebar.subprocess.run", side_effect=fake_process(broken)
    ))
    self.enterContext(patch(
      "gmap.sidebar.curses.wrapper",
      side_effect=lambda run, *_args: run(Screen(("q",))),
    ))
    errors = io.StringIO()
    with contextlib.redirect_stderr(errors):
      result = sidebar.main()
    return result, errors.getvalue()

  def test_kill_pane_timeout_exits_cleanly_and_reports(self):
    """AC3: the viewer kill-pane times out — TimeoutExpired is not the
    ValueError main() already handled — yet main() returns 0 and names the
    possibly-remaining viewer pane, without a traceback."""
    result, err = self.drive_main({"kill-pane": raises(
      lambda argv: subprocess.TimeoutExpired(argv, 10)
    )})
    self.assertEqual(result, 0)
    self.assertIn("the viewer pane may remain", err)
    self.assertNotIn("Traceback", err)
    self.assertEqual(len(calls("kill-pane")), 1)

  def test_kill_pane_oserror_exits_cleanly_and_reports(self):
    """AC3 (tmux binary gone at exit): OSError from the kill-pane call."""
    result, err = self.drive_main({"kill-pane": raises(
      lambda argv: FileNotFoundError(2, "No such file or directory: 'tmux'")
    )})
    self.assertEqual(result, 0)
    self.assertIn("the viewer pane may remain", err)
    self.assertNotIn("Traceback", err)

  def test_successful_cleanup_reports_nothing(self):
    """AC3 (unchanged happy path): a working kill-pane keeps the silent 0."""
    result, err = self.drive_main({})
    self.assertEqual(result, 0)
    self.assertEqual(err, "")

  def test_existing_value_error_path_unchanged(self):
    """AC3 (pinned): a startup tmux failure still reports 'gmap: tmux: ...'
    on the existing ValueError path: return 1, no viewer-cleanup report."""
    result, err = self.drive_main({"split-window": raises(
      lambda argv: RuntimeError("fixture: server down")
    )})
    self.assertEqual(result, 1)
    self.assertIn("gmap: tmux: ", err)
    self.assertNotIn("the viewer pane may remain", err)
