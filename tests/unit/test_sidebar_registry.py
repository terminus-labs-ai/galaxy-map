"""gmap-78 (AC6, AC7, AC12): the sidebar built from the harness registry and
the effective action key map, reloaded at startup and on refresh.

Boundaries substituted: the tracker (fixture `bd`), the native harnesses
(fixture executables in the fixture bin), tmux (a private socket server) and
the curses terminal (the scripted Screen).  Every case writes its own
XDG_CONFIG_HOME after Fixture.setUp, so it wins over the FR 23 pin.  Expected
strings are spelled out here, never read from gmap.sidebar.
"""
import importlib.metadata
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from test_sidebar_keys import Screen  # noqa: E402
from tests.unit.test_spectre_choice import SynchronousRunner  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402

PRESETS = "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
DEVIN = '[harness.devin]\nkey = "d"\ncommand = ["devin", "--session", "{work_id}"]\n'
GEMINI = '[harness.gemini]\nkey = "g"\ncommand = ["gemini"]\n'
EDI = ('[harness.edi]\nkey = "e"\nagents = "sr2"\n'
       'command = ["sr2-spectre", "--agent", "{agent}", "--session-id", "{work_id}"]\n')
BAD = '[harness.bad]\nkey = "b"\n'  # No command: skipped with its warning.
NATIVE = (
    "import os, sys\n"
    'print("NATIVE", os.getcwd(), repr(sys.argv[1:]), flush=True)\n'
    "for line in sys.stdin:\n"
    '    print("USER:" + line.strip(), flush=True)\n'
)
ESC = 27
ENTER = 10
WIDTH = 58  # The sidebar width; every Keys overlay line is at most WIDTH - 1.

# Today's literals (FR 14/22): the bare presets and no [keys] table show these.
HELP = ["Enter Select n Open v Details ? Keys q Quit", "c Claude x Codex s Spectre"]
HARNESS_HELP = "c Claude  x Codex  s Spectre  v Details  Esc Back  q Quit"
PLACEHOLDER = "No managed terminal here. Sidebar: c Claude, x Codex, s Spectre"
KEYS = [
    # AC7 (Amendment 1): the panel's first line ends with the running
    # version.  These tests substitute no running build, so it is this
    # checkout's setuptools-scm version, independent of gmap.sidebar;
    # without one (the hand-built sidebar) the line is "Keys (? or Esc closes)".
    (f"Keys (? or Esc closes) · gmap {importlib.metadata.version('galaxy-map')}"
     [: WIDTH - 1]),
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
    "Ctrl-d              close selected session",
    "q                   quit sidebar; work runs",
    "",
    "Icons ▶ Running  □ Idle  ! Question  ✋ Blocked  ■ Exited",
    "       ⧗ Waiting  · Not started  ? Unknown",
    "       ○ open  ◐ in_progress  ● blocked",
    "       ‖ deferred  ✓ closed  ▪ pinned",
    "       ◇ hooked  - any other status",
    "       ⚑ P0 (red)  ⚑ P1 (yellow; ⚐ without color)",
]
BAD_WARNING = "harness: bad: command is required"
CLASH = ('keys: quit = "c" takes harness claude\'s key; claude skipped. '
         "Change [keys].quit or [harness.claude].key")


class SidebarRegistry(Fixture):
    def setUp(self):
        super().setUp()
        os.environ.pop("GMAP_DEFAULT_AGENT", None)  # The roster's default agent is miranda.
        self.config_dir = Path(self.temp.name) / "config"
        self.config(PRESETS)
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        for name in ("devin", "gemini"):
            self.executable(name, NATIVE)

    # Helpers -------------------------------------------------------------
    def config(self, text):
        """This test's own gmap config (FR 23), for the process and the CLI child."""
        (self.config_dir / "gmap").mkdir(parents=True, exist_ok=True)
        (self.config_dir / "gmap" / "config.toml").write_text(text)
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)
        self.env["XDG_CONFIG_HOME"] = str(self.config_dir)

    def no_harnesses(self):
        return ("No harnesses configured: add [harness.<name>] to "
                f"{self.config_dir}/gmap/config.toml")

    def bar(self, runner=None, quit="q"):
        """A sidebar on the complete work list with work-b (no terminal) selected."""
        bar = sidebar.Sidebar(self.root, self.viewer, runner)
        self.press(bar, "a", quit)
        self.select(bar, "work-b")
        return bar

    def select(self, bar, work_id):
        ids = [row["record"]["id"] for row in bar.rows]
        self.assertEqual(sorted(ids), ["work-a", "work-b"])
        bar.select(ids.index(work_id))
        self.assertEqual(bar.selected()["record"]["id"], work_id)

    def press(self, bar, *keys, height=32, width=200):
        """Replay keys through the real run loop; the last key must quit.  The
        screen is wide so long strings are read whole (the real sidebar cuts them
        at its width).  Records every sessions.launch call as (work ID, harness,
        agent) in self.launches."""
        screen = Screen(list(keys), height, width)
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), \
                patch("gmap.sessions.launch", wraps=sessions.launch) as launch:
            bar.run(screen)
        self.assertEqual(screen.keys, [])
        self.launches = [(call.args[1]["id"], call.args[3], call.args[4])
                         for call in launch.call_args_list]
        return screen.frames

    def overlay(self, frame):
        """The Keys overlay: the rows between the title and the message line."""
        body = frame[1:-3]
        while body and not body[-1].strip():
            body.pop()
        return body

    def harness(self, work_id):
        session = sessions.inspect(self.root, work_id)
        return session and session["harness"]

    def placeholder_of(self, bar):
        """The viewer text for work without a terminal: select Alive work-a, then
        move to work-b, which has none, and read the respawned placeholder."""
        ids = [row["record"]["id"] for row in bar.rows]
        bar.select(ids.index("work-a"))
        self.assertTrue(bar.shown, "work-a must own a terminal first")
        with patch("gmap.sessions.tmux", wraps=sessions.tmux) as tmux:
            bar.select(ids.index("work-b"))
        respawns = [call.args for call in tmux.call_args_list if call.args[0] == "respawn-pane"]
        self.assertEqual(len(respawns), 1, respawns)
        return respawns[0][-1]

    def tracker_updates(self):
        log = self.root / "reads.log"
        return [call for call in (json.loads(line) for line in log.read_text().splitlines())
                if "update" in call]

    # AC6 -----------------------------------------------------------------
    def test_bare_presets_show_todays_literals(self):  # AC6-r1
        self.cli("start", "work-a", "--harness", "claude")
        bar = self.bar()
        frames = self.press(bar, "?", "q")
        self.assertEqual(frames[0][-2:], HELP)
        self.assertIn("c / x / s           start Claude / Codex / Spectre", self.overlay(frames[1]))
        picker = self.press(bar, "n", ENTER, ENTER, ESC, ESC, ESC, "q")
        self.assertEqual(picker[3][-1], HARNESS_HELP)
        self.assertEqual(self.placeholder_of(bar), PLACEHOLDER)

    def test_registry_without_spectre_shows_no_spectre(self):  # AC6-r2
        self.config("[harness.claude]\n[harness.codex]\n" + DEVIN)
        self.cli("start", "work-a", "--harness", "claude")
        bar = self.bar()
        frames = self.press(bar, "?", "q")
        self.assertEqual(frames[0][-2:], ["Enter Select n Open v Details ? Keys q Quit", "c Claude x Codex d Devin"])
        self.assertIn("c / x / d           start Claude / Codex / Devin", self.overlay(frames[1]))
        picker = self.press(bar, "n", ENTER, ENTER, ESC, ESC, ESC, "q")
        self.assertEqual(picker[3][-1], "c Claude  x Codex  d Devin  v Details  Esc Back  q Quit")
        self.assertEqual(self.placeholder_of(bar),
                         "No managed terminal here. Sidebar: c Claude, x Codex, d Devin")
        self.assertNotIn("Spectre", "\n".join(line for frame in frames + picker for line in frame))
        self.press(bar, "s", "q")  # work-b is selected; s is no harness now.
        self.assertEqual(self.launches, [])
        self.assertIsNone(bar.agent_choice)
        self.assertIsNone(sessions.inspect(self.root, "work-b"))

    def test_empty_registry_names_the_config_to_edit(self):  # AC6-r3
        self.cli("start", "work-a", "--harness", "claude")
        self.config("")
        bar = self.bar()
        frames = self.press(bar, "n", ENTER, ENTER, ESC, ESC, ESC, "q")
        self.assertEqual(frames[0][-1], "Enter Select n Open v Details ? Keys q Quit")
        self.assertEqual(frames[3][2], self.no_harnesses())
        self.assertEqual(frames[3][-1], "v Details  Esc Back  q Quit")
        self.assertEqual(self.placeholder_of(bar), self.no_harnesses())
        self.press(bar, "c", "x", "s", "q")
        self.assertEqual(self.launches, [])
        self.assertIsNone(bar.agent_choice)
        self.assertIsNone(sessions.inspect(self.root, "work-b"))

    def test_configured_key_starts_its_harness(self):  # AC6-r4
        self.config("[harness.claude]\n[harness.codex]\n" + DEVIN)
        bar = self.bar()
        self.press(bar, "d", "q")
        self.assertEqual(self.launches, [("work-b", "devin", None)])
        self.assertEqual(self.harness("work-b"), "devin")
        self.press(bar, "n", ENTER, ENTER, "d", "q")  # Topic a, its first candidate work-c.
        self.assertEqual(self.launches, [("work-c", "devin", None)])
        self.assertEqual(self.harness("work-c"), "devin")

    def test_harness_with_roster_opens_the_agent_chooser(self):  # AC6-r5
        bar = self.bar()
        frames = self.press(bar, "s", ESC, "q")
        self.assertEqual(frames[1][0], "Spectre: Choose agent · w Warmup: ON")
        self.assertEqual(frames[1][-1], "Up/Down Choose agent  Enter Launch  Esc Back  q Quit")
        self.assertEqual(self.launches, [])
        self.assertIsNone(sessions.inspect(self.root, "work-b"))
        # A configured harness with agents = "sr2" opens the chooser and launches through it.
        self.config(PRESETS + EDI)
        frames = self.press(bar, "r", "e", ENTER, "q")
        self.assertEqual(frames[2][0], "Edi: Choose agent · w Warmup: ON")
        self.assertEqual(self.launches, [("work-b", "edi", "miranda")])
        self.assertEqual(self.harness("work-b"), "edi")

    def test_overflowing_keys_line_lists_one_harness_per_line(self):  # AC6-r6
        self.config(PRESETS + DEVIN + GEMINI)
        bar = self.bar()
        frames = self.press(bar, "?", "q", height=34)
        overlay = self.overlay(frames[1])
        self.assertEqual(overlay, KEYS[:6] + [
            "c                   start Claude",
            "x                   start Codex",
            "s                   start Spectre",
            "d                   start Devin",
            "g                   start Gemini",
        ] + KEYS[7:])
        self.assertTrue(all(len(line) <= WIDTH - 1 for line in overlay), overlay)
        # The footer is cut at the sidebar width, as any long line is; the line itself is whole.
        help = ["Enter Select n Open v Details ? Keys q Quit", "c Claude x Codex s Spectre d Devin g Gemini"]
        self.assertEqual(bar.help, help)
        self.assertEqual(frames[0][-2:], help)

    # AC7 -----------------------------------------------------------------
    def test_registry_warning_is_the_status_at_startup_and_after_refresh(self):  # AC7-r1
        self.config(PRESETS + BAD)
        for runner in (None, SynchronousRunner()):
            with self.subTest(background=runner is not None):
                bar = sidebar.Sidebar(self.root, self.viewer, runner)
                frames = self.press(bar, "a", "r", "q")
                self.assertEqual([frame[-4] for frame in frames],
                                 [BAD_WARNING, BAD_WARNING, BAD_WARNING])
                self.assertEqual(bar.message, BAD_WARNING)

    def test_refresh_applies_an_added_harness(self):  # AC7-r2
        bar = self.bar()
        self.press(bar, "d", "q")
        self.assertEqual(self.launches, [])
        self.config(PRESETS + DEVIN)
        frames = self.press(bar, "r", "d", "q")
        help = ["Enter Select n Open v Details ? Keys q Quit", "c Claude x Codex s Spectre d Devin"]
        self.assertEqual(bar.help, help)
        self.assertEqual(frames[1][-2:], help)
        self.assertEqual(self.launches, [("work-b", "devin", None)])
        self.assertEqual(self.harness("work-b"), "devin")

    def test_refresh_drops_a_removed_harness_and_clears_its_warning(self):  # AC7-r3
        for runner in (None, SynchronousRunner()):
            with self.subTest(background=runner is not None):
                self.config(PRESETS + DEVIN + BAD)
                bar = sidebar.Sidebar(self.root, self.viewer, runner)
                frames = self.press(bar, "a", "q")
                self.assertEqual([frame[-4] for frame in frames], [BAD_WARNING, BAD_WARNING])
                self.select(bar, "work-b")
                self.config(PRESETS)
                frames = self.press(bar, "r", "d", "q")
                self.assertEqual([frame[-3] for frame in frames[1:]], ["", ""])
                self.assertEqual(frames[1][-2:], HELP)
                self.assertEqual(self.launches, [])
                self.assertIsNone(sessions.inspect(self.root, "work-b"))
                self.assertEqual(bar.message, "")

    # AC12 ----------------------------------------------------------------
    def test_remapped_hide_answers_its_new_key_only(self):  # AC12-r1
        self.config(PRESETS + '[keys]\nhide = "H"\n')
        bar = self.bar()
        frames = self.press(bar, "h", "?", ESC, "q")
        self.assertEqual(self.tracker_updates(), [])  # h hid nothing.
        self.assertIn("H                   hide work unless Alive", self.overlay(frames[2]))
        self.assertNotIn("h                   hide work unless Alive", self.overlay(frames[2]))
        self.press(bar, "H", "q")
        self.assertEqual(self.tracker_updates(), [
            ["--sandbox", "--db", str(self.root / ".beads"), "--json",
             "update", "work-b", "--remove-label", "gmap:show"]])

    def test_remapped_quit_works_from_main_view_and_picker(self):  # AC12-r2
        self.config(PRESETS + '[keys]\nquit = "Q"\n')
        bar = self.bar(quit="Q")
        frames = self.press(bar, "q", "Q")
        self.assertEqual(len(frames), 2)  # q did not quit; Q did.
        self.assertEqual(frames[0][-2:], ["Enter Select n Open v Details ? Keys Q Quit", "c Claude x Codex s Spectre"])
        frames = self.press(bar, "n", "q", ESC, "Q")
        self.assertEqual(len(frames), 4)
        self.assertTrue(frames[2][0].startswith("New: topic"), frames[2][0])  # q stayed in the picker.
        self.assertEqual(frames[2][-1], "j/k, arrows move  Enter Choose  Esc Cancel  Q Quit")
        frames = self.press(bar, "n", ENTER, ENTER, "q", "Q")
        self.assertEqual(len(frames), 5)
        self.assertEqual(frames[4][-1], "c Claude  x Codex  s Spectre  v Details  Esc Back  Q Quit")
        bar.picker = None
        frames = self.press(bar, "?", "Q")
        self.assertIn("Q                   quit sidebar; work runs", self.overlay(frames[1]))
        self.assertEqual(self.launches, [])

    def test_clash_warning_is_the_status_at_startup_and_after_refresh(self):  # AC12-r3
        self.config(PRESETS + '[keys]\nquit = "c"\n')
        for runner in (None, SynchronousRunner()):
            with self.subTest(background=runner is not None):
                bar = sidebar.Sidebar(self.root, self.viewer, runner)
                frames = self.press(bar, "a", "r", "c")
                self.assertEqual([frame[-4] for frame in frames], [CLASH, CLASH, CLASH])
                self.assertEqual(frames[2][-2:], ["Enter Select n Open v Details ? Keys c Quit", "x Codex s Spectre"])
                self.assertEqual(bar.message, CLASH)

    def test_no_keys_table_keeps_todays_help_and_overlay(self):  # AC12-r4
        bar = self.bar()
        frames = self.press(bar, "?", "q")
        self.assertEqual(frames[0][-2:], HELP)
        self.assertEqual(self.overlay(frames[1]), KEYS)

    def test_sidebar_without_a_recorded_version_shows_todays_first_line(self):
        """AC7-r4 (Amendment 1): a hand-built sidebar with no recorded
        running build shows today's panel exactly; the version line belongs
        to the recorded build alone."""
        bar = self.bar()
        bar.update_start = None
        frames = self.press(bar, "r", "?", "q")  # r rebuilds the panel without a version.
        self.assertEqual(self.overlay(frames[2]),
                         ["Keys (? or Esc closes)", *KEYS[1:]])
