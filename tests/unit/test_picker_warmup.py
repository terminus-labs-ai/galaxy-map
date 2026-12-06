"""gmap-113 (AC18): warmup in the picker and agent chooser."""
import contextlib
import curses
import io
import json
import os
import sys
from concurrent.futures import Future
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))
from fixtures import Fixture  # noqa: E402
from test_sidebar_keys import Screen  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402

ENTER = 10
ESC = 27
PRESETS = "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
CLAUDE = '[harness.claude]\ncommand = ["claude", "--model", "opus"]\n'
SPECTRE = (
    "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
    'command = ["spectre-fixture", "--agent", "{agent}"]\n'
    'inject = "argv"\n'
)
ARGV_RECORDER = (
    "import json, os, sys\n"
    "from pathlib import Path\n"
    'Path(os.environ["GMAP_ARGV_LOG"]).write_text(json.dumps(sys.argv[1:]))\n'
    'print("NATIVE", flush=True)\n'
    "for line in sys.stdin:\n"
    '    print("USER:" + line.strip(), flush=True)\n'
)


class ManualRunner:
    def __init__(self):
        self.pending = []

    def submit(self, fn, /, *args, **kwargs):
        job = Future()
        self.pending.append((job, fn, args, kwargs))
        return job

    def finish(self, target):
        item = next(item for item in self.pending if item[1] is target)
        job, fn, args, kwargs = item
        job.set_running_or_notify_cancel()
        try:
            job.set_result(fn(*args, **kwargs))
        except BaseException as exc:
            job.set_exception(exc)
        return item


class PickerWarmup(Fixture):
    def setUp(self):
        super().setUp()
        self.config_dir = Path(self.temp.name) / "config"
        self.config(PRESETS)
        self.argv_log = Path(self.temp.name) / "argv.json"
        for env in (os.environ, self.env):
            env["GMAP_ARGV_LOG"] = str(self.argv_log)
        self.viewer = sessions.tmux(
            "new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}", "sleep", "60"
        )

    def config(self, text):
        (self.config_dir / "gmap").mkdir(parents=True, exist_ok=True)
        (self.config_dir / "gmap" / "config.toml").write_text(text)
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)
        self.env["XDG_CONFIG_HOME"] = str(self.config_dir)

    def bar(self, select=None):
        bar = sidebar.Sidebar(self.root, self.viewer)
        self.press(bar, "a", "q")
        if select is not None:
            ids = [row["record"]["id"] for row in bar.rows]
            bar.select(ids.index(select))
        return bar

    def press(self, bar, *keys):
        screen = Screen(list(keys), height=32, width=240)
        with patch("gmap.sidebar.curses.mousemask"), \
                patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), \
                contextlib.redirect_stderr(io.StringIO()):
            bar.run(screen)
        self.assertEqual(screen.keys, [])
        return screen.frames

    def argv(self, work_id):
        session = sessions.inspect(self.root, work_id)
        self.wait_output(session, "NATIVE")
        return json.loads(self.argv_log.read_text())

    def test_ac18_r1_harness_toggle_updates_title_and_keeps_footer(self):
        bar = self.bar()
        frames = self.press(bar, "n", ENTER, ENTER, "w", "w", "q")
        self.assertEqual(
            [frames[index][0] for index in (3, 4, 5)],
            [
                "New: harness  · w Warmup: ON",
                "New: harness  · w Warmup: OFF",
                "New: harness  · w Warmup: ON",
            ],
        )
        self.assertEqual(
            [frames[index][-1] for index in (3, 4, 5)],
            ["c Claude  x Codex  s Spectre  v Read  Esc Back  q Quit"] * 3,
        )

    def test_ac18_r2_picker_and_main_titles_keep_toggled_state(self):
        bar = self.bar()
        frames = self.press(bar, "n", ENTER, ENTER, "w", ESC, ESC, ESC, "q")
        self.assertEqual(
            [frames[index][0] for index in (4, 5, 6, 7)],
            [
                "New: harness  · w Warmup: OFF",
                "New: record  · w Warmup: OFF",
                "New: topic  · w Warmup: OFF",
                "Galaxy Map: all · w Warmup: OFF",
            ],
        )
        self.assertFalse(bar.warmup)

    def test_ac18_r3_picker_agent_chooser_toggles_and_keeps_footer(self):
        bar = self.bar()
        frames = self.press(bar, "n", ENTER, ENTER, "s", "w", ESC, "q")
        self.assertEqual(
            [frames[index][0] for index in (4, 5, 6)],
            [
                "Spectre: Choose agent · w Warmup: ON",
                "Spectre: Choose agent · w Warmup: OFF",
                "New: harness  · w Warmup: OFF",
            ],
        )
        self.assertEqual(
            frames[5][-1], "Up/Down Choose agent  Enter Launch  Esc Back  q Quit"
        )
        self.assertFalse(bar.warmup)

    def test_ac18_r4_main_agent_chooser_and_main_share_state(self):
        bar = self.bar(select="work-b")
        frames = self.press(bar, "s", "w", "w", ESC, "q")
        self.assertEqual(
            [frames[index][0] for index in (1, 2, 3, 4)],
            [
                "Spectre: Choose agent · w Warmup: ON",
                "Spectre: Choose agent · w Warmup: OFF",
                "Spectre: Choose agent · w Warmup: ON",
                "Galaxy Map: all · w Warmup: ON",
            ],
        )
        self.assertTrue(bar.warmup)

    def test_ac18_r5_other_picker_steps_keep_w_as_text_or_ignore_it(self):
        bar = self.bar()
        frames = self.press(
            bar, "n", "w", ENTER, "w", "+", "w", ESC, ESC, ESC, "q"
        )
        self.assertEqual(
            [frames[index][0] for index in (1, 2, 3, 4, 5, 6, 8)],
            [
                "New: topic  · w Warmup: ON",
                "New: topic  · w Warmup: ON",
                "New: record  · w Warmup: ON",
                "New: record w · w Warmup: ON",
                "New: title w · w Warmup: ON",
                "New: title w · w Warmup: ON",
                "New: topic w · w Warmup: ON",
            ],
        )
        self.assertEqual(frames[6][1], "Title: w")
        self.assertTrue(bar.warmup)

    def test_ac18_r6_existing_record_launches_bare_off_and_briefed_on(self):
        self.config(CLAUDE)
        self.executable("claude", ARGV_RECORDER)
        bar = self.bar()
        self.press(bar, "n", ENTER, ENTER, "w", "c", "q")
        self.assertEqual(self.argv("work-c"), ["--model", "opus"])

        bar = self.bar()
        self.press(bar, "n", ENTER, curses.KEY_DOWN, ENTER, "c", "q")
        self.assertEqual(
            self.argv("work-a"),
            [
                "--model",
                "opus",
                "New gmap session for work-a — status: open, assignee: liara.\n"
                "Current A\n"
                "Labels: gmap:show, project:a\n"
                "\n"
                "State may be stale — run `bd show work-a` to verify, read the area's "
                "source NOW.md, and confirm your plan before acting.",
            ],
        )

    def test_ac18_r7_created_record_launches_bare_off_and_briefed_on(self):
        self.config(CLAUDE)
        self.executable("claude", ARGV_RECORDER)
        bar = self.bar()
        self.press(bar, "n", ENTER, "+", *"Bare idea", ENTER, "w", "c", "q")
        self.assertEqual(self.argv("new-1"), ["--model", "opus"])

        bar = self.bar()
        self.press(bar, "n", ENTER, "+", *"Brief idea", ENTER, "c", "q")
        self.assertEqual(
            self.argv("new-2"),
            [
                "--model",
                "opus",
                "New gmap session for new-2 — status: open, assignee: .\n"
                "Brief idea\n"
                "Labels: project:a, gmap:show, gmap:session\n"
                "\n"
                "State may be stale — run `bd show new-2` to verify, read the area's "
                "source NOW.md, and confirm your plan before acting.",
            ],
        )

    def test_ac18_r8_both_agent_chooser_origins_use_enter_state(self):
        self.config(SPECTRE)
        self.executable("spectre-fixture", ARGV_RECORDER)
        bar = self.bar(select="work-b")
        self.press(bar, "s", "w", ENTER, "q")
        self.assertEqual(self.argv("work-b"), ["--agent", "miranda"])

        bar = self.bar()
        self.press(bar, "n", ENTER, ENTER, "s", ENTER, "q")
        self.assertEqual(
            self.argv("work-c"),
            [
                "--agent",
                "miranda",
                "New gmap session for work-c — status: deferred, assignee: diego.\n"
                "Hidden idea\n"
                "Labels: project:a, gmap:show\n"
                "\n"
                "State may be stale — run `bd show work-c` to verify, read the area's "
                "source NOW.md, and confirm your plan before acting.",
            ],
        )

    def test_ac18_r9_queued_start_uses_state_at_harness_keypress(self):
        for initial, toggled, expected in (
            (True, False, {}),
            (False, True, {"warmup": False}),
        ):
            with self.subTest(initial=initial):
                bar = self.bar()
                bar.warmup = initial
                bar.open_picker()
                record = dict(self.records[2], labels=list(self.records[2]["labels"]))
                bar.picker.update(step="harness", record=record)
                runner = ManualRunner()
                bar.runner = runner
                with patch("gmap.sidebar.tracker.select") as select, \
                        patch("gmap.sidebar.sessions.launch") as launch:
                    bar.pick_harness_background(record, "claude", None)
                    bar.toggle_warmup()
                    self.assertEqual(bar.warmup, toggled)
                    runner.finish(select)
                    bar.collect_writes()
                    queued = next(item for item in runner.pending if item[1] is launch)
                    self.assertEqual(queued[2][1]["id"], "work-c")
                    self.assertEqual(queued[3], expected)

    def test_ac18_r10_remapped_key_works_and_old_key_does_not(self):
        self.config(PRESETS + '[keys]\nwarmup = "W"\n')
        bar = self.bar()
        frames = self.press(
            bar, "n", ENTER, ENTER, "W", "w", "s", "W", "w", ESC, "q"
        )
        self.assertEqual(
            [frames[index][0] for index in (3, 4, 5, 6, 7, 8, 9)],
            [
                "New: harness  · W Warmup: ON",
                "New: harness  · W Warmup: OFF",
                "New: harness  · W Warmup: OFF",
                "Spectre: Choose agent · W Warmup: OFF",
                "Spectre: Choose agent · W Warmup: ON",
                "Spectre: Choose agent · W Warmup: ON",
                "New: harness  · W Warmup: ON",
            ],
        )
        self.assertTrue(bar.warmup)
