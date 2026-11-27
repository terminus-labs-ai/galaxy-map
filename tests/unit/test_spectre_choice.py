from tests.unit.test_filter_hide import drive
from concurrent.futures import Executor, Future
from contextlib import redirect_stderr, redirect_stdout
import curses
import io
import os
import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import Fixture
from gmap import cli, sessions, sidebar

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/ for standalone discovery.
from test_sidebar_keys import Screen


class ChoiceScreen(Screen):
    """Cell-grid frames; focus holds the text of each frame's reverse-video rows."""
    def __init__(self, keys):
        super().__init__(keys)
        self.focus = []

    def refresh(self):
        super().refresh()
        self.focus.append([self.frames[-1][y] for y in self.reversed[-1]])

    def get_wch(self):
        key = self.keys.pop(0)
        return key(self) if callable(key) else key


class SynchronousRunner(Executor):
    """Executor that finishes each submitted job before submit returns."""
    def __init__(self, *args, **kwargs):
        pass

    def submit(self, fn, /, *args, **kwargs):
        future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as exc:
            future.set_exception(exc)
        return future


class SpectreChoice(Fixture):
    def setUp(self):
        super().setUp()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)
        drive(self.bar, "a")  # Legacy scenarios exercise the complete work list.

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
        for name in ("miranda", "edi", "liara", "tali", "vexa"):
            self.assertIn(name, text)
        self.assertEqual(len(screen.focus[frame]), 1)
        # The focus row is the one reverse-video line; match it exactly.
        self.assertEqual(screen.focus[frame][0].strip().lower(), agent)

    def test_ordinary_escape_restores_default_and_resets_selection_without_writes(self):
        before = (self.root / "data.json").read_text()
        screen = self.run_keys("s", curses.KEY_UP, 27, "s", 27, 27, "q")
        self.assert_choice(screen, 1, "miranda")
        self.assert_choice(screen, 2, "liara")
        self.assertEqual(screen.frames[3], screen.frames[0])
        self.assertEqual(screen.focus[3], screen.focus[0])
        self.assert_choice(screen, 4, "miranda")
        self.assertEqual(self.writes(), [])
        self.assertEqual((self.root / "data.json").read_text(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-b"))  # The selected first row.

    def test_picker_escape_restores_harness_and_resets_selection_without_writes(self):
        before = (self.root / "data.json").read_text()
        screen = self.run_keys("n", 10, 10, "s", curses.KEY_UP, 27, "s", 27, "q")
        self.assert_choice(screen, 4, "miranda")
        self.assert_choice(screen, 5, "liara")
        self.assertEqual(screen.frames[6], screen.frames[3])
        self.assert_choice(screen, 7, "miranda")
        self.assertEqual(self.writes(), [])
        self.assertEqual((self.root / "data.json").read_text(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-c"))

    def test_chooser_arrows_follow_sorted_order_and_clamp_at_both_ends(self):
        # The discovered roster is sorted: edi, liara, miranda, tali, vexa.
        # The chooser opens on the default (miranda); arrows clamp at both ends.
        screen = self.run_keys("s", curses.KEY_UP,
                               *([curses.KEY_DOWN] * 5), *([curses.KEY_UP] * 5), 27, "q")
        for frame, agent in enumerate(("miranda", "liara", "miranda", "tali", "vexa",
                                       "vexa", "vexa", "tali", "miranda", "liara", "edi",
                                       "edi"), 1):
            self.assert_choice(screen, frame, agent)
        self.assertEqual(self.writes(), [])
        self.assertIsNone(sessions.inspect(self.root, "work-b"))

    def test_enter_confirms_ordinary_and_picker_choices_only_after_confirmation(self):
        # Ordinary origin acts on the selected first row: in_progress work-b in folder b sorts first.
        for origin, work_id, folder, agent, arrows in (
                ((), "work-b", "b", "miranda", ()),
                (("n", 10, 10), "work-c", "a", "edi", (curses.KEY_UP,) * 2)):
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
                self.assertIn(str(self.root / folder), output)
                self.assertIn(repr(["--agent", agent,
                                    "--session-id", work_id]), output)
        self.assertEqual(len(self.writes()), 1)
        self.assertEqual(self.writes()[0][-3:], ["work-c", "--add-label", "gmap:show"])

    def test_q_from_each_chooser_returns_without_launch_or_write(self):
        for origin, work_id in (((), "work-b"), (("n", 10, 10), "work-c")):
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

    def run_chooser_quit_lifecycle(self, origin, failure=None):
        calls, queries = [], []
        real_run = subprocess.run
        before = (self.root / "data.json").read_text()
        frontend = "=" + sidebar.frontend_name(self.root)
        viewer = self.bar.viewer
        error = ("tmux: cannot identify the current frontend client" if failure == "ambiguous"
                 else "tmux: fixture query rejected")

        def process(argv, **kwargs):
            if argv[0] != "tmux":
                return real_run(argv, **kwargs)
            args = argv[3:]
            calls.append(args)
            if args[0] == "split-window":
                return subprocess.CompletedProcess(argv, 0, viewer + "\n", "")
            if args[0] in ("resize-pane", "detach-client", "kill-pane"):
                return subprocess.CompletedProcess(argv, 0, "", "")
            if args[0] == "list-clients":
                queries.append(args)
                self.assertEqual(args, ["list-clients", "-t", frontend, "-F", "#{client_tty}"])
                with self.assertRaises(ValueError):
                    with sessions.controller(self.root):
                        pass
                if failure and len(queries) == 1:
                    if failure == "ambiguous":
                        return subprocess.CompletedProcess(argv, 0, "/dev/pts/current\n/dev/pts/rival\n", "")
                    raise OSError("fixture query rejected")
                return subprocess.CompletedProcess(argv, 0, "/dev/pts/current\n", "")
            return real_run(argv, **kwargs)

        def retry(screen):
            self.assertIn(error, " ".join(screen.frames[-1]))
            self.assert_choice(screen, -1, "miranda")
            self.assertFalse(any(args[0] in ("detach-client", "kill-pane") for args in calls))
            with self.assertRaises(ValueError):
                with sessions.controller(self.root):
                    pass
            return "q"

        screen = ChoiceScreen([*(origin or ("a",)), "s", "q", *([retry] if failure else [])])
        previous = os.getcwd()
        try:
            os.chdir(self.root)
            # The scripted keys have no idle ticks, so main()'s background runner is
            # made synchronous: the startup read has landed before "s" selects a row.
            with patch.dict(os.environ, TMUX_PANE="%sidebar"), \
                    patch("gmap.sidebar.ThreadPoolExecutor", SynchronousRunner), \
                    patch("gmap.sidebar.subprocess.run", side_effect=process), \
                    patch("gmap.sidebar.curses.wrapper", side_effect=lambda run: run(screen)), \
                    patch("gmap.sidebar.curses.mousemask"), \
                    patch("gmap.sidebar.curses.mouseinterval"), patch("gmap.sidebar.curses.curs_set"):
                result = sidebar.main()
        finally:
            os.chdir(previous)
        self.assertEqual(result, 0)
        self.assertEqual(len(queries), 2 if failure else 1)
        self.assertEqual(screen.keys, [])
        self.assertEqual([args for args in calls if args[0] in ("detach-client", "kill-pane")],
                         [["detach-client", "-t", "/dev/pts/current"], ["kill-pane", "-t", viewer]])
        self.assertLess(next(i for i, args in enumerate(calls) if args[0] == "detach-client"),
                        next(i for i, args in enumerate(calls) if args[0] == "kill-pane"))
        self.assertTrue(all(args[0] in ("split-window", "resize-pane", "list-clients",
                                      "detach-client", "kill-pane", "list-panes", "respawn-pane")
                            for args in calls), calls)
        # gmap-41: selecting session-less work shows its details in the viewer;
        # that respawn targets only the viewer and keeps the start hint last.
        self.assertTrue(all(args[:4] == ["respawn-pane", "-k", "-t", viewer]
                            and args[-1] == "No managed terminal here. Sidebar: c Claude, x Codex, s Spectre"
                            for args in calls if args[0] == "respawn-pane"), calls)
        self.assertEqual(self.writes(), [])
        self.assertEqual((self.root / "data.json").read_text(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-b"))
        self.assertIsNone(sessions.inspect(self.root, "work-c"))
        with sessions.controller(self.root):
            pass

    def test_chooser_q_detaches_only_frontend_client_before_owned_cleanup(self):
        for origin in ((), ("n", 10, 10)):
            with self.subTest(origin=origin):
                self.run_chooser_quit_lifecycle(origin)

    def test_chooser_q_detach_verification_failure_keeps_ownership_until_retry(self):
        for origin in ((), ("n", 10, 10)):
            for failure in ("ambiguous", "query"):
                with self.subTest(origin=origin, failure=failure):
                    self.run_chooser_quit_lifecycle(origin, failure)
