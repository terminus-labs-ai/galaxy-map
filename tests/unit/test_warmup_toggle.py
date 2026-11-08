"""gmap-94 (AC16): the sidebar's warmup toggle and its start path.

The `warmup` action (default w) flips the briefing for the current sidebar
run; the title line ends with ` · <key> Warmup: ON|OFF` and the Keys overlay
shows `<key> Warmup: ON|OFF`, each with the effective key, while the main
help line stays today's literal (FR 31).  A sidebar start honors `inject`
like `gmap start`: argv appends the briefing, paste is polled by the sidebar
loop (FR 28-30), and its warmup warnings land in the sidebar status, never on
its stderr (FR 30, FR 32).  Reused sessions and starts while OFF are bare
and silent (FR 28).

Boundaries substituted: the tracker (fixture `bd`), the native harnesses
(fixture CLIs on PATH that log their argv or the bytes they read), tmux (a
private socket server) and the curses terminal (a scripted Screen).  Each test
writes its own XDG_CONFIG_HOME (FR 23).  Expected strings are spelled out here,
never read from gmap.sidebar.
"""
import contextlib
import curses
import io
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from test_sidebar_keys import Screen as KeysScreen  # noqa: E402
from tests.unit.test_spectre_choice import SynchronousRunner  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402

ENTER = 10
ESC = 27
PRESETS = "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
# The claude preset (inject "argv") with a command override, so the bare argv
# is visibly non-empty and the briefing lands after it.
CLAUDE = '[harness.claude]\ncommand = ["claude", "--model", "opus"]\n[harness.codex]\n'
# A paste harness: its idle rule is a bare "ready>" bottom line.
HERMES = ('[harness.hermes]\nkey = "p"\ncommand = ["hermes-cli"]\n'
          "idle = '^ready>\\s*$'\ninject = \"paste\"\n")
ARGV_RECORDER = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'Path(os.environ["GMAP_ARGV_LOG"]).write_text(json.dumps(sys.argv[1:]))\n'
    'print("NATIVE", flush=True)\n'
    "for line in sys.stdin:\n"
    '    print("USER:" + line.strip(), flush=True)\n'
)
READ_STDIN = (
    'with open(os.environ["GMAP_STDIN_LOG"], "ab") as log:\n'
    "    while True:\n"
    "        chunk = os.read(0, 4096)\n"
    "        if not chunk:\n"
    "            break\n"
    "        log.write(chunk)\n"
    "        log.flush()\n"
)
IDLE_CLI = ("import os, time\nprint(\"booting\", flush=True)\ntime.sleep(1)\n"
            'print("ready> ", end="", flush=True)\n' + READ_STDIN)
NEVER_IDLE_CLI = 'import os\nprint("working", flush=True)\n' + READ_STDIN

# FR 14/22: today's help line, unchanged by the toggle.
HELP = "Enter open n New c Claude x Codex s Spectre ? Keys q Quit"
TITLE_ON = "Galaxy Map: active · w Warmup: ON"
TITLE_OFF = "Galaxy Map: active · w Warmup: OFF"
START_LINE = "c / x / s           start Claude / Codex / Spectre"
# FR 25-27: the default template over fixture records work-a and work-c (no
# description, no notes, so Body: and Latest notes: drop and blanks collapse).
BRIEF_A = (
    "New gmap session for work-a — status: open, assignee: liara.\n"
    "Current A\n"
    "Labels: gmap:show, project:a\n"
    "\n"
    "State may be stale — run `bd show work-a` to verify, read the area's"
    " source NOW.md, and confirm your plan before acting."
)
BRIEF_C = (
    "New gmap session for work-c — status: deferred, assignee: diego.\n"
    "Hidden idea\n"
    "Labels: project:a, gmap:show\n"
    "\n"
    "State may be stale — run `bd show work-c` to verify, read the area's"
    " source NOW.md, and confirm your plan before acting."
)
TOKEN = "warmup: unknown token {bead_foo} left as-is"


class Screen(KeysScreen):
    """Scripted keys; a callable entry idles the loop (timeout ticks) until it
    returns True, so the loop's own polls run between keys."""
    def getch(self):
        if not self.keys:
            raise AssertionError("key script exhausted: the sidebar did not quit")
        if callable(self.keys[0]):
            if self.keys[0]():
                self.keys.pop(0)
            else:
                time.sleep(.05)
            return curses.ERR
        return self.keys.pop(0)

    get_wch = getch


class WarmupToggle(Fixture):
    def setUp(self):
        super().setUp()
        self.config_dir = Path(self.temp.name) / "config"
        self.config(PRESETS)
        self.argv_log = Path(self.temp.name) / "argv.json"
        self.stdin_log = Path(self.temp.name) / "stdin.log"
        for env in (os.environ, self.env):
            env.update(GMAP_ARGV_LOG=str(self.argv_log), GMAP_STDIN_LOG=str(self.stdin_log))
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")

    # Helpers -------------------------------------------------------------
    def config(self, text):
        (self.config_dir / "gmap").mkdir(parents=True, exist_ok=True)
        (self.config_dir / "gmap" / "config.toml").write_text(text)
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)
        self.env["XDG_CONFIG_HOME"] = str(self.config_dir)

    def bar(self, runner=None, select="work-a"):
        """A sidebar on the complete work list with `select` chosen."""
        bar = sidebar.Sidebar(self.root, self.viewer, runner)
        self.press(bar, "a", "q")
        ids = [row["record"]["id"] for row in bar.rows]
        bar.select(ids.index(select))
        return bar

    def press(self, bar, *keys, width=200):
        """Replay keys through the real run loop; the last key must quit.  The
        wide screen reads long lines whole.  Returns (frames, stderr text)."""
        screen = Screen(list(keys), 32, width)
        stderr = io.StringIO()
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), contextlib.redirect_stderr(stderr):
            bar.run(screen)
        self.assertEqual(screen.keys, [])
        self.stderr = stderr.getvalue()
        return screen.frames

    def title(self, frame):
        """The title line without the busy spinner a background read draws at
        the header's right end (FR 23)."""
        return frame[0].rstrip(sidebar.SPINNER).rstrip()

    def overlay(self, frame):
        body = frame[1:-3]
        while body and not body[-1].strip():
            body.pop()
        return body

    def until(self, check, seconds=10):
        """A Screen wait entry: True once check() holds; fails past the deadline."""
        deadline = time.monotonic() + seconds

        def wait():
            if check():
                return True
            if time.monotonic() >= deadline:
                raise AssertionError("timed out waiting in the sidebar loop")
            return False
        return wait

    def argv(self, work_id):
        session = sessions.inspect(self.root, work_id)
        self.wait_output(session, "NATIVE")
        return json.loads(self.argv_log.read_text())

    def stdin_bytes(self):
        return self.stdin_log.read_bytes() if self.stdin_log.exists() else b""

    # FR 31: the toggle ------------------------------------------------------
    def test_title_starts_on_and_w_flips_it_across_a_refresh(self):  # AC16-r1, r2
        for runner in (None, SynchronousRunner()):
            with self.subTest(background=runner is not None):
                bar = sidebar.Sidebar(self.root, self.viewer, runner)
                frames = self.press(bar, "w", "r", "w", "q")
                self.assertEqual([self.title(frame) for frame in frames],
                                 [TITLE_ON, TITLE_OFF, TITLE_OFF, TITLE_ON])
                self.assertEqual([frame[-1] for frame in frames], [HELP] * 4)
                self.assertTrue(bar.warmup)

    def test_a_new_sidebar_run_starts_on(self):  # AC16-r3 (in-process half)
        first = sidebar.Sidebar(self.root, self.viewer)
        frames = self.press(first, "w", "q")
        self.assertEqual(self.title(frames[-1]), TITLE_OFF)
        self.assertFalse(first.warmup)
        second = sidebar.Sidebar(self.root, self.viewer)
        frames = self.press(second, "q")
        self.assertEqual((self.title(frames[0]), frames[0][-1]), (TITLE_ON, HELP))
        self.assertTrue(second.warmup)

    def test_keys_overlay_shows_the_state_after_the_start_line(self):  # AC16 overlay
        bar = sidebar.Sidebar(self.root, self.viewer)
        frames = self.press(bar, "?", "w", "?", "q")
        on, off = self.overlay(frames[1]), self.overlay(frames[3])
        at = on.index(START_LINE)
        self.assertEqual(on[at + 1], "w                   Warmup: ON")
        self.assertEqual(off[at + 1], "w                   Warmup: OFF")
        self.assertEqual(off[:at + 1] + off[at + 2:], on[:at + 1] + on[at + 2:])

    def test_remapped_toggle_shows_and_answers_its_effective_key(self):  # AC16 effective key
        self.config(PRESETS + '[keys]\nwarmup = "V"\n')
        bar = sidebar.Sidebar(self.root, self.viewer)
        # An action key closes the overlay, so V is pressed with it closed.
        frames = self.press(bar, "w", "?", ESC, "V", "?", "q")
        self.assertEqual(self.title(frames[1]), "Galaxy Map: active · V Warmup: ON")  # W: no-op.
        self.assertIn("V                   Warmup: ON", self.overlay(frames[2]))
        self.assertEqual(self.title(frames[4]), "Galaxy Map: active · V Warmup: OFF")
        self.assertIn("V                   Warmup: OFF", self.overlay(frames[5]))
        self.assertEqual([frame[-1] for frame in frames], [HELP] * 6)
        self.assertFalse(bar.warmup)

    def test_a_harness_on_the_toggle_key_is_skipped_with_the_clash_warning(self):  # FR 21
        self.config(PRESETS + '[harness.wren]\nkey = "w"\ncommand = ["wren"]\n')
        bar = sidebar.Sidebar(self.root, self.viewer)
        frames = self.press(bar, "q")
        self.assertEqual(frames[0][-3], 'keys: warmup = "w" takes harness wren\'s key; wren skipped. '
                                        "Change the default for warmup or [harness.wren].key")
        self.assertNotIn("wren", bar.registry)

    # FR 28-29: argv injection from the sidebar -------------------------------
    def test_start_while_off_is_bare_and_while_on_appends_the_briefing(self):  # AC16-r4
        self.config(CLAUDE)
        self.executable("claude", ARGV_RECORDER)
        bar = self.bar(select="work-b")
        self.press(bar, "w", "c", "q")
        self.assertEqual(self.argv("work-b"), ["--model", "opus"])
        self.assertEqual(self.stderr, "")
        bar = self.bar(select="work-a")
        self.press(bar, "c", "q")
        self.assertEqual(self.argv("work-a"), ["--model", "opus", BRIEF_A])
        self.assertEqual((self.stderr, bar.message), ("", ""))

    def test_background_start_honors_the_toggle(self):  # AC16-r4, picker launch
        self.config(CLAUDE)
        self.executable("claude", ARGV_RECORDER)
        bar = self.bar(SynchronousRunner())
        # Topic a, its first candidate work-c (no gmap:show: the write runs first).
        self.press(bar, "w", "n", ENTER, ENTER, "c", "q")
        self.assertEqual(self.argv("work-c"), ["--model", "opus"])
        # Topic a again, its second candidate work-a (gmap:show: launched at once).
        self.press(bar, "w", "n", ENTER, curses.KEY_DOWN, ENTER, "c", "q")
        self.assertEqual(self.argv("work-a"), ["--model", "opus", BRIEF_A])
        self.assertEqual((self.stderr, bar.message), ("", ""))

    def test_reused_session_gets_no_briefing_and_no_warning(self):  # FR 28
        self.config(CLAUDE)
        self.executable("claude", ARGV_RECORDER)
        bar = self.bar()
        self.press(bar, "w", "c", "q")
        first = sessions.inspect(self.root, "work-a")
        self.config(CLAUDE + '[warmup]\nprompt = "Brief {bead_id} {bead_foo}"\n')
        self.press(bar, "r", "w", "c", "q")
        self.assertTrue(bar.warmup)
        self.assertEqual(sessions.inspect(self.root, "work-a"), first)
        self.assertEqual(self.argv("work-a"), ["--model", "opus"])
        self.assertEqual((bar.message, self.stderr), ("", ""))

    # FR 26, 30, 32: warnings go to the sidebar status ------------------------
    def test_render_warning_is_the_status_once_per_run(self):  # FR 26, FR 32
        self.config(CLAUDE + '[warmup]\nprompt = "Brief {bead_id} {bead_foo}"\n')
        self.executable("claude", ARGV_RECORDER)
        bar = self.bar(select="work-b")
        frames = self.press(bar, "c", "q")
        self.assertEqual(frames[-1][-3], TOKEN)
        self.assertEqual((bar.message, self.stderr), (TOKEN, ""))
        self.assertEqual(self.argv("work-b"), ["--model", "opus", "Brief work-b {bead_foo}"])
        ids = [row["record"]["id"] for row in bar.rows]
        bar.select(ids.index("work-a"))
        self.press(bar, "c", "q")
        self.assertEqual(self.argv("work-a"), ["--model", "opus", "Brief work-a {bead_foo}"])
        self.assertEqual((bar.message, self.stderr), ("", ""))

    def test_briefing_failure_launches_bare_with_the_warning_in_the_status(self):  # FR 32
        self.config(CLAUDE)
        self.executable("claude", ARGV_RECORDER)
        bar = self.bar()
        with patch("gmap.warmup.render", side_effect=ValueError("forced render failure")):
            frames = self.press(bar, "c", "q")
        warning = "warmup: forced render failure; launched without briefing"
        self.assertEqual(frames[-1][-3], warning)
        self.assertEqual((bar.message, self.stderr), (warning, ""))
        self.assertEqual(self.argv("work-a"), ["--model", "opus"])

    # FR 30: paste polled by the sidebar loop ---------------------------------
    def test_paste_start_types_the_briefing_once_idle(self):  # AC16-r5 (in-process)
        self.config(HERMES)
        self.executable("hermes-cli", IDLE_CLI)
        # The main-view start, then the picker's background start of work-c.
        for runner, keys, work_id, brief in ((None, ("p",), "work-a", BRIEF_A),
                                             (SynchronousRunner(), ("n", ENTER, ENTER, "p"),
                                              "work-c", BRIEF_C)):
            with self.subTest(background=runner is not None):
                self.stdin_log.unlink(missing_ok=True)
                bar = self.bar(runner)
                expected = brief.encode() + b"\n"
                self.press(bar, *keys, self.until(lambda: self.stdin_bytes() == expected), "q")
                session = sessions.inspect(self.root, work_id)
                self.assertEqual(session["state"], "Alive")
                self.assertIn("ready> " + brief,
                              sessions.tmux("capture-pane", "-p", "-J", "-t", session["pane"]))
                self.assertEqual((bar.message, self.stderr), ("", ""))

    def test_paste_timeout_is_the_status(self):  # FR 30
        self.config(HERMES + "[warmup]\npaste_wait = 1\n")
        self.executable("hermes-cli", NEVER_IDLE_CLI)
        bar = self.bar()
        timeout = "warmup: hermes did not reach idle within 1s; briefing not injected"
        frames = self.press(bar, "p", self.until(lambda: bar.message), "q")
        self.assertEqual(frames[-1][-3], timeout)
        self.assertEqual((bar.message, self.stderr), (timeout, ""))
        self.assertEqual(sessions.inspect(self.root, "work-a")["state"], "Alive")
        self.assertEqual(self.stdin_bytes(), b"")

    def test_opening_the_pane_cancels_the_paste_silently(self):  # FR 30
        self.config(HERMES + "[warmup]\npaste_wait = 1\n")
        self.executable("hermes-cli", NEVER_IDLE_CLI)
        bar = self.bar()
        later = time.monotonic() + 2.5  # Well past the 1 s budget.
        self.press(bar, "p", ENTER, self.until(lambda: time.monotonic() >= later), "q")
        self.assertEqual((bar.message, self.stderr), ("", ""))
        self.assertEqual(self.stdin_bytes(), b"")
        self.assertEqual(sessions.inspect(self.root, "work-a")["state"], "Alive")
