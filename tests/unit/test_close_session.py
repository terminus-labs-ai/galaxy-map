"""Close the selected gmap work session from the sidebar (Ctrl+D, inline confirm).

Boundaries substituted: the curses terminal (scripted keys), the tracker (fixture
`bd`) and tmux (a private socket server). tmux argv is observed by wrapping
subprocess.run, never replaced, so the real ownership checks run."""
import curses
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))
from fixtures import Fixture
from tests.test_sidebar_keys import Screen as KeysScreen
from gmap import sessions, sidebar

CTRL_D = "\x04"  # What get_wch returns for Ctrl+D (curses code 4).
RUN = subprocess.run
BASE_KEYS = ["Keys (? or Esc closes)",
             "j/k, arrows, click  select work",
             "Enter               focus its terminal",
             "Ctrl-b ; or click   back to this sidebar",
             "Ctrl-b Ctrl-b       send Ctrl-b to work terminal",
             "Ctrl-b 0            recover sidebar window",
             "c / x / s           start Claude / Codex / Spectre",
             "w                   Warmup: ON",
             "n                   pick topic and work to start",
             "r                   refresh",
             "a                   active / show / open",
             "h                   hide work unless Alive",
             "v                   read the bead; q closes",
             "/                   search id/title; Esc clears",
             "→ / ←               show / hide children",
             "q                   quit sidebar; work runs",
             "",
             "Icons  ▶ Running  □ Idle  ! Question  ✋ Blocked  ■ Exited",
             "       ⧗ Waiting  · Not started  ? Unknown",
             "       ○ open  ◐ in_progress  ● blocked",
             "       ‖ deferred  ✓ closed  ▪ pinned",
             "       ◇ hooked  - any other status",
             "       ⚑ P0 (red)  ⚑ P1 (yellow; ⚐ without color)"]
CTRL_D_LINE = re.compile(r"^Ctrl[-+ ]?[dD]\s{2,}close selected session$")
CLOSED = re.compile(r"(?i)\b(clos(e|ed|ing)|kill(ed)?|ended|stopped)\b")
NOT_FOUND = re.compile(r"(?i)(not found|no longer|gone|missing|disappeared|no (such|managed )?"
                       r"(tmux )?session)")
NOT_OWNED = re.compile(r"(?i)(foreign|not owned|unverifiable|ownership|uncertain|ambiguous)")


class Script(KeysScreen):
    """Scripted keys; a callable entry runs between keys. Running out of keys fails
    the test instead of looping, so every script must make the sidebar quit."""
    def getch(self):
        while self.keys and callable(self.keys[0]):
            self.keys.pop(0)()
        if not self.keys:
            raise AssertionError("key script exhausted: the sidebar did not quit")
        return self.keys.pop(0)

    get_wch = getch


def tail(frame):
    """Status and footer area: the last four lines, whitespace collapsed."""
    return re.sub(r"\s+", " ", " ".join(frame[-4:]))


class CloseSession(Fixture):
    def setUp(self):
        super().setUp()
        os.environ.pop("TMUX_PANE", None)  # q must quit rather than detach a frontend.
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        # The viewer outlives a closed work session it was attached to.
        sessions.tmux("set-option", "-w", "-t", self.viewer, "remain-on-exit", "on")
        self.argv = []

    # Helpers -------------------------------------------------------------
    def spy(self, *args, **kwargs):
        command = args[0] if args else kwargs.get("args")
        self.argv.append([str(part) for part in command])
        return RUN(*args, **kwargs)

    def kills(self):
        return [argv for argv in self.argv
                if any(op in argv for op in ("kill-session", "kill-server", "kill-window",
                                             "kill-pane", "unlink-window"))]

    def drive(self, bar, *keys, mouse_y=0):
        screen = Script(list(keys), height=30)
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), \
                patch("gmap.sidebar.curses.getmouse",
                      return_value=(0, 0, mouse_y, 0, curses.BUTTON1_CLICKED)), \
                patch("subprocess.run", side_effect=self.spy):
            bar.run(screen)
        self.assertEqual(screen.keys, [], "the sidebar quit before the script finished")
        return screen.frames

    def writes(self):
        log = self.root / "reads.log"
        calls = [json.loads(row) for row in log.read_text().splitlines()] if log.exists() else []
        return [call for call in calls if "update" in call or "create" in call]

    def reads_after_reset(self):
        log = self.root / "reads.log"
        return log.read_text().splitlines() if log.exists() else []

    def session_ids(self):
        return set(sessions.tmux("list-sessions", "-F", "#{session_id}").splitlines())

    def start(self, work_id, exited=False):
        self.cli("start", work_id, "--harness", "claude")
        native = sessions.inspect(self.root, work_id)
        self.wait_output(native, "NATIVE")
        if exited:
            sessions.tmux("send-keys", "-t", native["pane"], "quit", "Enter")
            deadline = time.monotonic() + 3
            while sessions.status(self.root, work_id)[1] != "Exited" and time.monotonic() < deadline:
                time.sleep(.03)
        native = sessions.inspect(self.root, work_id)
        self.assertEqual(native["state"], "Exited" if exited else "Alive")
        return native

    def bar(self, work_id="work-a", active=True):
        bar = sidebar.Sidebar(self.root, self.viewer)
        if not active:
            bar.toggle_active()
        if work_id:
            bar.select(next(i for i, row in enumerate(bar.rows)
                            if row["record"]["id"] == work_id))
        (self.root / "reads.log").write_text("")
        return bar

    def assert_prompt(self, frame, work_id="work-a", title="Current A"):
        text = tail(frame)
        self.assertIn(f"Close session for {work_id}", text)
        self.assertIn(f'"{title}"?', text)
        self.assertIn("[y]", text)

    def assert_killed_only(self, native, others):
        kills = self.kills()
        self.assertEqual(len(kills), 1, kills)
        self.assertIn("kill-session", kills[0])
        target = kills[0][kills[0].index("-t") + 1]
        name = sessions.identity(self.root, native["work"]) if "work" in native else None
        self.assertIn(target, {native["name"], name, "=" + str(name)})
        self.assertIsNone(sessions.inspect(self.root, native["work"]))
        self.assertTrue(others <= self.session_ids(), "another tmux session was touched")

    # J1 ------------------------------------------------------------------
    def test_j1_ctrl_d_confirm_y_kills_owned_session_refreshes_and_reports(self):
        native = dict(self.start("work-a"), work="work-a")
        other = self.start("work-b")
        others = self.session_ids() - {native["name"]}
        bar = self.bar()
        frames = self.drive(bar, CTRL_D, "y", "q")
        self.assertNotIn("Close session for", tail(frames[0]))
        self.assert_prompt(frames[1])
        self.assert_killed_only(native, others)
        self.assertEqual(sessions.inspect(self.root, "work-b")["state"], "Alive")
        self.assertEqual(other["name"], sessions.inspect(self.root, "work-b")["name"])
        # Refreshed without r: the row is gone from the active view (or no longer Alive).
        self.assertTrue(self.reads_after_reset(), "work list was not re-read after closing")
        self.assertFalse([row for row in bar.rows
                          if row["record"]["id"] == "work-a" and row["state"] == "Alive"])
        self.assertNotIn("Current A", "\n".join(frames[2][1:-4]))
        status = tail(frames[2])
        self.assertNotIn("Close session for", status)
        self.assertIn("work-a", status)
        self.assertRegex(status, CLOSED)
        self.assertEqual(bar.error, "")
        self.assertEqual(self.writes(), [], "closing must not mutate the tracker")

    def test_j1_integer_key_code_4_also_starts_confirmation(self):
        native = dict(self.start("work-a"), work="work-a")
        others = self.session_ids() - {native["name"]}
        frames = self.drive(self.bar(), 4, ord("y"), ord("q"))
        self.assert_prompt(frames[1])
        self.assert_killed_only(native, others)

    # J2 ------------------------------------------------------------------
    def test_j2_any_non_y_key_cancels_without_side_effects(self):
        cancels = ["n", "\x1b", "q", curses.KEY_DOWN, "j", "x", "h", "r", CTRL_D, " ", 10]
        for key in cancels:
            with self.subTest(key=key):
                native = sessions.inspect(self.root, "work-a") or self.start("work-a")
                if sessions.inspect(self.root, "work-b") is None:
                    self.start("work-b")
                before = self.session_ids()
                bar = self.bar()
                frames = self.drive(bar, CTRL_D, key, "y", "q")
                self.assert_prompt(frames[1])
                # Back to normal browsing: prompt gone and a following y does nothing.
                self.assertNotIn("Close session for", tail(frames[2]))
                self.assertNotIn("Close session for", tail(frames[3]))
                self.assertEqual(frames[2][-2:], sidebar.HELP)
                self.assertEqual(self.kills(), [])
                self.assertEqual(self.session_ids(), before)
                self.assertEqual(sessions.inspect(self.root, "work-a")["name"], native["name"])
                self.assertEqual(sessions.inspect(self.root, "work-a")["state"], "Alive")
                self.assertEqual(bar.selected()["record"]["id"], "work-a")
                self.assertEqual(self.writes(), [])
                self.assertFalse(bar.keys or bar.picker or bar.agent_choice)

    def test_j2_mouse_cancels_without_kill(self):
        native = self.start("work-a")
        before = self.session_ids()
        bar = self.bar()
        frames = self.drive(bar, CTRL_D, curses.KEY_MOUSE, "y", "q", mouse_y=0)
        self.assert_prompt(frames[1])
        self.assertNotIn("Close session for", tail(frames[2]))
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.session_ids(), before)
        self.assertEqual(sessions.inspect(self.root, "work-a")["name"], native["name"])

    # J3 ------------------------------------------------------------------
    def assert_refused(self, frames, before, reason):
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.session_ids(), before)
        self.assertEqual(self.writes(), [])
        status = tail(frames[2])
        self.assertNotIn("Close session for", status)
        self.assertRegex(status, reason)

    def test_j3_foreign_pane_joining_before_y_refuses_kill_with_error(self):
        native = self.start("work-a")
        bar = self.bar()

        def foreign_pane():
            sessions.tmux("split-window", "-d", "-t", native["pane"], "sleep", "60")
            self.before = self.session_ids()
        frames = self.drive(bar, CTRL_D, foreign_pane, "y", "q")
        self.assert_prompt(frames[1])
        self.assert_refused(frames, self.before, NOT_OWNED)
        self.assertEqual(sessions.tmux("display-message", "-p", "-t", native["pane"],
                                       "#{session_id}"), native["name"])

    def test_j3_retagged_session_before_y_refuses_kill_with_error(self):
        native = self.start("work-a")
        bar = self.bar()

        def retag():
            sessions.tmux("set-option", "-p", "-t", native["pane"], "@gmap-work",
                          json.dumps("someone-else"))
        before = self.session_ids()
        frames = self.drive(bar, CTRL_D, retag, "y", "q")
        self.assert_prompt(frames[1])
        self.assert_refused(frames, before, NOT_OWNED)
        self.assertEqual(sessions.tmux("show-options", "-p", "-v", "-t", native["pane"],
                                       "@gmap-work"), json.dumps("someone-else"))

    def test_j3_session_gone_before_y_reports_not_found_without_kill(self):
        native = self.start("work-a")
        bar = self.bar()

        def vanish():
            RUN(sessions.command("kill-session", "-t", native["name"]), capture_output=True)
            self.before = self.session_ids()
        frames = self.drive(bar, CTRL_D, vanish, "y", "q")
        self.assert_prompt(frames[1])
        self.assert_refused(frames, self.before, NOT_FOUND)

    def test_j3_unverifiable_row_is_never_killed(self):
        native = self.start("work-a")
        sessions.tmux("set-option", "-p", "-t", native["pane"], "@gmap-root", json.dumps("/elsewhere"))
        bar = self.bar()
        self.assertEqual(bar.selected()["state"], sessions.UNKNOWN)
        before = self.session_ids()

        def check_and_restore():
            self.assertEqual(self.kills(), [])
            self.assertEqual(self.session_ids(), before)
            sessions.tmux("set-option", "-p", "-t", native["pane"], "@gmap-root",
                          json.dumps(str(self.root)))
        # Once ownership verifies again (after r), the same row offers the close prompt.
        frames = self.drive(bar, CTRL_D, "y", check_and_restore, "r", CTRL_D, "\x1b", "q")
        self.assertEqual(self.writes(), [])
        self.assert_prompt(frames[4])
        self.assertEqual(self.kills(), [])

    # J4 ------------------------------------------------------------------
    def test_j4_exited_row_with_retained_session_is_closed_without_error(self):
        native = dict(self.start("work-b", exited=True), work="work-b")
        others = self.session_ids() - {native["name"]}
        bar = self.bar("work-b")
        self.assertEqual(bar.selected()["state"], "Exited")
        frames = self.drive(bar, CTRL_D, "y", "q")
        self.assert_prompt(frames[1], "work-b", "Current B")
        self.assert_killed_only(native, others)
        self.assertNotIn("work-b", [row["record"]["id"] for row in bar.rows
                                    if row["state"] in ("Alive", "Exited")])
        status = tail(frames[2])
        self.assertIn("work-b", status)
        self.assertRegex(status, CLOSED)
        self.assertNotRegex(status, NOT_OWNED)
        self.assertNotRegex(status, NOT_FOUND)
        self.assertEqual(bar.error, "")
        self.assertEqual(self.writes(), [])

    # J5 ------------------------------------------------------------------
    def test_j5_no_selection_is_noop(self):
        before = self.session_ids()
        bar = self.bar(None)  # Active view with no sessions: nothing to select.
        self.assertIsNone(bar.selected())

        def check_and_start():
            self.assertEqual(self.kills(), [])
            self.assertEqual(self.session_ids(), before)
            self.start("work-a")
        # After a session appears (and r), the same key opens the prompt.
        frames = self.drive(bar, CTRL_D, "y", check_and_start, "r", CTRL_D, "\x1b", "q")
        self.assertNotIn("Close session for", tail(frames[1]))
        self.assertNotIn("Close session for", tail(frames[2]))
        self.assert_prompt(frames[4])
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.writes(), [])

    def test_j5_selected_row_without_session_is_noop(self):
        self.start("work-b")
        before = self.session_ids()
        bar = self.bar("work-a", active=False)
        self.assertEqual(bar.selected()["state"], sessions.NOT_STARTED)
        above = [row["record"]["id"] for row in bar.rows].index("work-b") - bar.index
        move = "k" if above < 0 else "j"
        frames = self.drive(bar, CTRL_D, "y", move, CTRL_D, "\x1b", "q")
        self.assertNotIn("Close session for", tail(frames[1]))
        self.assertNotIn("Close session for", tail(frames[2]))
        self.assert_prompt(frames[4], "work-b", "Current B")
        self.assertEqual(self.kills(), [])
        self.assertEqual(self.session_ids(), before)
        self.assertEqual(self.writes(), [])

    # J6 ------------------------------------------------------------------
    def test_j6_keys_list_ctrl_d_once_and_keep_every_other_line(self):
        added = [line for line in sidebar.KEYS if line not in BASE_KEYS]
        self.assertEqual(len(added), 1, added)
        self.assertRegex(added[0], CTRL_D_LINE)
        self.assertEqual([line for line in sidebar.KEYS if line != added[0]], BASE_KEYS)
        self.assertTrue(all(len(line) <= sidebar.WIDTH - 1 for line in sidebar.KEYS))
        self.assertEqual(sidebar.keys_segments(added[0])[0][1], "green")

    def test_j6_question_mark_panel_shows_ctrl_d_binding(self):
        bar = self.bar(None)
        frames = self.drive(bar, "?", "q")
        shown = [line for line in frames[1] if CTRL_D_LINE.match(line)]
        self.assertEqual(len(shown), 1, frames[1])

    def test_close_does_not_wait_for_cleanup(self):
        """gmap-150: with a runner, close() returns before cleanup finishes (the
        Linux scope stop blocks until the scope's processes exit) and the result
        reaches the status line when the cleanup settles."""
        import threading
        from concurrent.futures import ThreadPoolExecutor
        native = self.start("work-a")
        runner = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(runner.shutdown)
        bar = self.bar()
        bar.runner = runner
        release = threading.Event()

        def slow_cleanup(root, work_id, session, kill):
            kill()
            release.wait(5)
            return "; scope stopped"

        with patch("gmap.sidebar.sessions.cleanup", side_effect=slow_cleanup):
            bar.ask_close()
            began = time.monotonic()
            bar.close()
            self.assertLess(time.monotonic() - began, 1)
            release.set()
            deadline = time.monotonic() + 5
            while "scope stopped" not in (bar.message or "") and time.monotonic() < deadline:
                bar.collect()
                time.sleep(.02)
        self.assertIn("Closed session for work-a; scope stopped", bar.message)
        self.assertNotIn(native["name"],
                         sessions.tmux("list-sessions", "-F", "#{session_name}").splitlines())
