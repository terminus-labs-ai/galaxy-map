from contextlib import redirect_stderr, redirect_stdout
import curses
import io
import os
import json
from unittest.mock import patch

from tests.fixtures import Fixture
from gmap import cli, sessions, sidebar


class ChoiceScreen:
    def __init__(self, keys):
        self.keys, self.frames, self.focus = list(keys), [], []

    def erase(self):
        self.lines, self.attrs = {}, {}

    def getmaxyx(self):
        return 20, sidebar.WIDTH

    def addnstr(self, y, x, text, n, attr=0):
        self.lines[y], self.attrs[y] = text[:n], attr

    def refresh(self):
        self.frames.append([self.lines.get(y, "") for y in range(20)])
        self.focus.append([self.lines[y] for y, attr in self.attrs.items()
                           if attr == curses.A_REVERSE])

    def get_wch(self):
        key = self.keys.pop(0)
        return key(self) if callable(key) else key


class SpectreChoice(Fixture):
    def setUp(self):
        super().setUp()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)

    def run_keys(self, *keys):
        screen = ChoiceScreen(keys)
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"):
            self.bar.run(screen)
        return screen

    def writes(self):
        return [call for call in
                (json.loads(line) for line in (self.root / "reads.log").read_text().splitlines())
                if "create" in call or "update" in call]

    def assert_choice(self, screen, frame, agent):
        text = " ".join(screen.frames[frame]).lower()
        for name in ("miranda", "edi", "liara", "tali"):
            self.assertIn(name, text)
        self.assertEqual(len(screen.focus[frame]), 1)
        self.assertIn(agent, screen.focus[frame][0].lower())

    def test_ordinary_escape_restores_work_and_resets_miranda_without_writes(self):
        before = (self.root / "data.json").read_text()
        screen = self.run_keys("s", curses.KEY_DOWN, 27, "s", 27, "q")
        self.assert_choice(screen, 1, "miranda")
        self.assert_choice(screen, 2, "edi")
        self.assertEqual(screen.frames[3], screen.frames[0])
        self.assertEqual(screen.focus[3], screen.focus[0])
        self.assert_choice(screen, 4, "miranda")
        self.assertEqual(self.writes(), [])
        self.assertEqual((self.root / "data.json").read_text(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_picker_escape_restores_harness_and_resets_miranda_without_writes(self):
        before = (self.root / "data.json").read_text()
        screen = self.run_keys("n", 10, 10, "s", curses.KEY_DOWN, 27, "s", 27, "q")
        self.assert_choice(screen, 4, "miranda")
        self.assert_choice(screen, 5, "edi")
        self.assertEqual(screen.frames[6], screen.frames[3])
        self.assert_choice(screen, 7, "miranda")
        self.assertEqual(self.writes(), [])
        self.assertEqual((self.root / "data.json").read_text(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-c"))

    def test_chooser_arrows_follow_supported_order_and_clamp_at_both_ends(self):
        screen = self.run_keys("s", curses.KEY_UP,
                               *([curses.KEY_DOWN] * 4), *([curses.KEY_UP] * 4), 27, "q")
        for frame, agent in enumerate(("miranda", "miranda", "edi", "liara", "tali",
                                       "tali", "liara", "edi", "miranda", "miranda"), 1):
            self.assert_choice(screen, frame, agent)
        self.assertEqual(self.writes(), [])
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_enter_confirms_ordinary_and_picker_choices_only_after_confirmation(self):
        for origin, work_id, agent, arrows in (
                ((), "work-a", "miranda", ()),
                (("n", 10, 10), "work-c", "tali", (curses.KEY_DOWN,) * 3)):
            with self.subTest(origin=origin):
                def confirm(screen):
                    self.assert_choice(screen, -1, agent)
                    self.assertEqual(self.writes(), [])
                    self.assertIsNone(sessions.inspect(self.root, work_id))
                    return 10

                self.run_keys(*origin, "s", *arrows, confirm, "q")
                session = sessions.inspect(self.root, work_id)
                self.assertIsNotNone(session)
                self.wait_output(session, "NATIVE")
                output = sessions.tmux("capture-pane", "-p", "-J", "-S", "-",
                                       "-t", session["pane"])
                self.assertIn(str(self.root / "a"), output)
                self.assertIn(repr(["--agent", agent, "--interface", "tui",
                                    "--session-id", work_id]), output)
        self.assertEqual(len(self.writes()), 1)
        self.assertEqual(self.writes()[0][-3:], ["work-c", "--add-label", "gmap:show"])

    def test_q_from_each_chooser_returns_without_launch_or_write(self):
        for origin, work_id in (((), "work-a"), (("n", 10, 10), "work-c")):
            with self.subTest(origin=origin):
                screen = self.run_keys(*origin, "s", "q")
                self.assert_choice(screen, -1, "miranda")
                self.assertEqual(self.writes(), [])
                self.assertIsNone(sessions.inspect(self.root, work_id))
                self.run_keys(27, 27, 27, "q")

    def test_invalid_agent_is_rejected_by_public_launch_before_native_or_tracker_write(self):
        before = (self.root / "data.json").read_text()
        folder = dict(path=self.root / "a", name="a", label="project:a")
        for harness, agent in (("spectre", "unknown"), ("spectre", "")):
            with self.subTest(harness=harness, agent=agent):
                with self.assertRaises(ValueError):
                    sessions.start(self.root, self.records[0], folder, harness, agent=agent)
                self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertEqual(self.writes(), [])
        self.assertEqual((self.root / "data.json").read_text(), before)

    def test_cli_invalid_or_incompatible_agent_fails_without_launch_or_tracker_writes(self):
        before = (self.root / "data.json").read_text()
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.root)
        for harness, agent in (("spectre", "unknown"), ("spectre", ""),
                               ("claude", "miranda"), ("codex", "edi")):
            with self.subTest(harness=harness, agent=agent):
                output = io.StringIO()
                with patch("sys.argv", ["gmap", "start", "work-a", "--harness", harness,
                                        "--agent", agent]), redirect_stdout(output), redirect_stderr(output):
                    try:
                        result = cli.main()
                    except SystemExit as exc:
                        result = exc.code
                self.assertNotEqual(result, 0, output.getvalue())
                self.assertRegex(output.getvalue().lower(), r"agent")
                self.assertIsNone(sessions.inspect(self.root, "work-a"))
                self.assertEqual(self.writes(), [])
                self.assertEqual((self.root / "data.json").read_text(), before)
