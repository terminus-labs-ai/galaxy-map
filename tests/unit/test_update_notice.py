"""gmap-140 (AC1-AC3): the sidebar's update hint.

The sidebar records its running build at startup, compares it on each
reconcile interval with the build the `gmap` on PATH runs (update.installed),
and for a git install asks the record's origin every 900 seconds on its own
daemon thread (update.origin_head).  While either check finds an update the
main title ends with ` · Update: <quit key>, gmap`; picker and agent-chooser
titles are unchanged, development runs never check, and every failure is
silent (update-notice spec FR 1-8, NFR Timeout).

Boundaries substituted: the running build (bar.update_start), the PATH
(fixture env trees, or a minimal PATH with no gmap at all), git (a fixture
executable logging its argv and environment) and the clock (fake monotonic).
AC1-r1, AC2-r9 and AC3-r10/r15 drive the sidebar through the real
update.installed / update.origin_head producers against them.  FR 3 with NFR
Cost is pinned by rate, not only by outcome: r17 counts the installed checks
and requires one per reconcile interval, never one per loop tick.
Expected strings are spelled out here, never read from gmap.sidebar or
gmap.update.
"""
import contextlib
import curses
import io
import json
import os
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from test_sidebar_keys import Screen as KeysScreen  # noqa: E402
from tests.unit.test_spectre_choice import SynchronousRunner  # noqa: E402
from gmap import sessions, sidebar, update  # noqa: E402

ESC = 27
PRESETS = "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
TODAYS = "Galaxy Map: show · w Warmup: ON"
HINT = "Galaxy Map: show · w Warmup: ON · Update: q, gmap"
GIT_URL = "ssh://git@h/o/r.git"
FILE_RECORD = {"url": "file:///r/A.partial", "dir_info": {}}
GIT_RECORD = {"url": GIT_URL, "vcs_info": {"vcs": "git", "commit_id": "X",
                                           "requested_revision": "main"}}
REAL_MONOTONIC = time.monotonic
LOOP_TICKS = 8  # r17: idle loop iterations observed between the count checks.

# A fake git: logs its argv and the two GIT_* env vars, then answers per the
# mode file — "ok" prints GMAP_GIT_HEAD, "exit N" fails, "block <file>" waits
# for the file (bounded, so a wrongly-joined check ends instead of hanging).
GIT_FAKE = '''
import json, os, sys, time
with open(os.environ["GMAP_GIT_LOG"], "a") as log:
    log.write(json.dumps({"argv": sys.argv[1:], "env": {k: os.environ.get(k)
        for k in ("GIT_TERMINAL_PROMPT", "GIT_SSH_COMMAND")}}) + "\\n")
mode = open(os.environ["GMAP_GIT_MODE"]).read().split()
if mode[0] == "exit":
    sys.exit(int(mode[1]))
if mode[0] == "block":
    deadline = time.time() + 15
    while not os.path.exists(mode[1]) and time.time() < deadline:
        time.sleep(0.02)
print(os.environ.get("GMAP_GIT_HEAD", "X") + "\\trefs/heads/main")
'''


class FakeClock:
    """Controllable monotonic clock, started at the real current time so the
    deadlines seeded at sidebar construction stay consistent with it."""
    def __init__(self):
        self.now = time.monotonic()
    def advance(self, seconds):
        self.now += seconds
    def __call__(self):
        return self.now


class Screen(KeysScreen):
    """Scripted keys; a callable entry idles the loop (timeout ticks) until it
    returns True, so the origin thread runs between keys."""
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


class RecordingRunner(SynchronousRunner):
    """SynchronousRunner that remembers every job it was asked to run."""
    def __init__(self):
        self.jobs = []

    def submit(self, fn, /, *args, **kwargs):
        self.jobs.append(fn)
        return super().submit(fn, *args, **kwargs)


class UpdateNotice(Fixture):
    def setUp(self):
        super().setUp()
        self.config_dir = Path(self.temp.name) / "config"
        self.config(PRESETS)
        self.viewer = sessions.tmux(
            "new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
            "sleep", "60")
        # Captured before tests shrink PATH to fixture directories.
        self.tmux_dir = str(Path(shutil.which("tmux")).parent)
        self.git_log = Path(self.temp.name) / "git.log"
        self.git_mode = Path(self.temp.name) / "git-mode"
        self.git_mode.write_text("ok")
        for env in (os.environ, self.env):
            env["GMAP_GIT_LOG"] = str(self.git_log)
            env["GMAP_GIT_MODE"] = str(self.git_mode)
            env["GMAP_GIT_HEAD"] = "X"

    # Helpers -------------------------------------------------------------
    def config(self, text):
        (self.config_dir / "gmap").mkdir(parents=True, exist_ok=True)
        (self.config_dir / "gmap" / "config.toml").write_text(text)
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)
        self.env["XDG_CONFIG_HOME"] = str(self.config_dir)

    @contextmanager
    def patched_clock(self, fake):
        """Patch the fake clock in.  Keep this scope free of waits that poll
        on time.monotonic: the frozen clock would stall them forever."""
        with patch("time.monotonic", new=fake), patch("time.time", new=fake):
            yield fake

    def make_env(self, name, record=None):
        """A fake install env: bin/gmap plus galaxy-map's direct_url.json.  A
        dict record is dumped, a string is written verbatim, None writes none."""
        env = Path(self.temp.name) / name
        gmap = env / "bin" / "gmap"
        gmap.parent.mkdir(parents=True)
        gmap.write_text("#!" + sys.executable + "\n")
        gmap.chmod(0o700)
        if record is not None:
            dist = (env / "lib" / "python3.x" / "site-packages"
                    / "galaxy_map-0.1.0.dist-info")
            dist.mkdir(parents=True)
            (dist / "direct_url.json").write_text(
                record if isinstance(record, str) else json.dumps(record))
        return env

    def prefix(self, env):
        """The env path as installed() reports it."""
        return str(Path(os.path.realpath(env)))

    def path_only(self, *dirs):
        os.environ["PATH"] = ":".join(str(d) for d in dirs)

    def origin_path(self, git_dir):
        """PATH holding only fixture dirs: the fake git first, the fixture
        tools and system dirs — no gmap anywhere, so the installed check can
        only produce None."""
        self.path_only(git_dir, self.bin, self.tmux_dir, "/usr/bin", "/bin")

    def fake_git_dir(self):
        """Install GIT_FAKE in its own bin dir."""
        d = Path(self.temp.name) / "git-bin"
        d.mkdir(exist_ok=True)
        fake = d / "git"
        fake.write_text("#!" + sys.executable + "\n" + GIT_FAKE)
        fake.chmod(0o700)
        return d

    def git_calls(self):
        """Every fake-git invocation as logged {"argv", "env"} dicts."""
        if not self.git_log.exists():
            return []
        return [json.loads(line)
                for line in self.git_log.read_text().splitlines() if line.strip()]

    def bar(self, start, runner=None):
        """A sidebar under a fresh FakeClock, recording `start` as its build."""
        now = FakeClock()
        with self.patched_clock(now):
            bar = sidebar.Sidebar(self.root, self.viewer, runner)
        bar.update_start = start
        return now, bar

    def press(self, bar, *keys, width=200):
        """Replay keys through the real run loop; the last key must quit."""
        screen = Screen(list(keys), 32, width)
        stderr = io.StringIO()
        with patch("gmap.sidebar.curses.mousemask"), \
                patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"), \
                contextlib.redirect_stderr(stderr):
            bar.run(screen)
        self.assertEqual(screen.keys, [])
        self.stderr = stderr.getvalue()
        return screen.frames

    def title(self, frame):
        """The title line without the busy spinner a background read draws."""
        return frame[0].rstrip(sidebar.SPINNER).rstrip()

    def until(self, check, seconds=10):
        """A Screen wait entry bounded by the REAL clock (the fake is frozen)."""
        deadline = REAL_MONOTONIC() + seconds
        def wait():
            if check():
                return True
            if REAL_MONOTONIC() >= deadline:
                raise AssertionError("timed out waiting in the sidebar loop")
            return False
        return wait

    def step(self, fn):
        """A Screen callable entry that runs fn() once and moves on."""
        def run():
            fn()
            return True
        return run

    def done(self, bar):
        """True once the origin thread (if any) has finished applying."""
        thread = getattr(bar, "_origin_thread", None)
        return thread is None or not thread.is_alive()

    def ticks(self, n, seen):
        """A Screen entry idling the loop for n iterations with the fake clock
        frozen.  Every loop iteration calls the entry once (seen counts them
        all), so a check wired to the loop instead of the interval would run
        once per counted iteration."""
        start = len(seen)
        def wait():
            seen.append(1)
            return len(seen) - start >= n
        return wait

    def reconcile_tick(self, bar, now):
        """Script entries that fire one reconcile tick — the installed
        check — and wait until it really ran: the deadline field moves."""
        due = bar._reconcile
        return (self.step(lambda: now.advance(bar.reconcile_seconds + 1)),
                self.until(lambda: bar._reconcile != due))

    def silent(self, bar, frames):
        """The checks never write a status: no action key followed the
        check (quit is not one — it never resets message), so a written
        status survives in bar.message and on the status line frame[-3]."""
        self.assertEqual((bar.message, self.stderr), ("", ""))
        self.assertEqual({frame[-3] for frame in frames}, {""})

    # AC1: the installed check ----------------------------------------------
    def test_ac1_r1_a_different_installed_env_shows_the_hint(self):
        env_b = self.make_env("env-b", {"url": "file:///r/B.partial", "dir_info": {}})
        now, bar = self.bar({"prefix": str(Path(self.temp.name) / "env-a"),
                             "record": FILE_RECORD})
        os.environ["PATH"] = str(env_b / "bin") + ":" + self.env["PATH"]
        with self.patched_clock(now):
            now.advance(bar.reconcile_seconds + 1)
            frames = self.press(bar, "a", "q")
        self.assertEqual(self.title(frames[-1]),
                         "Galaxy Map: show · w Warmup: ON · Update: q, gmap")

    def test_ac1_r2_a_changed_record_in_the_same_env_shows_the_hint(self):
        installed = dict(GIT_RECORD, vcs_info=dict(GIT_RECORD["vcs_info"],
                                                 commit_id="Y"))
        env_a = self.make_env("env-a", installed)
        now, bar = self.bar({"prefix": self.prefix(env_a), "record": GIT_RECORD})
        os.environ["PATH"] = str(env_a / "bin") + ":" + self.env["PATH"]
        with self.patched_clock(now):
            now.advance(bar.reconcile_seconds + 1)
            frames = self.press(bar, "a", "q")
        self.assertEqual(self.title(frames[-1]),
                         "Galaxy Map: show · w Warmup: ON · Update: q, gmap")

    def test_ac1_r3_picker_and_chooser_titles_show_no_hint(self):
        env_b = self.make_env("env-b", {"url": "file:///r/B.partial", "dir_info": {}})
        now, bar = self.bar({"prefix": str(Path(self.temp.name) / "env-a"),
                             "record": FILE_RECORD})
        os.environ["PATH"] = str(env_b / "bin") + ":" + self.env["PATH"]
        with self.patched_clock(now):
            now.advance(bar.reconcile_seconds + 1)
            frames = self.press(bar, "a", "n", ESC, "s", ESC, "q")
        self.assertEqual(self.title(frames[0]),
                         "Galaxy Map: active · w Warmup: ON · Update: q, gmap")
        self.assertEqual(self.title(frames[2]), "New: topic  · w Warmup: ON")
        self.assertEqual(self.title(frames[4]),
                         "Spectre: Choose agent · w Warmup: ON")

    def test_ac1_r4_a_remapped_quit_key_names_itself(self):
        self.config(PRESETS + '[keys]\nquit = "Q"\n')
        env_b = self.make_env("env-b", {"url": "file:///r/B.partial", "dir_info": {}})
        now, bar = self.bar({"prefix": str(Path(self.temp.name) / "env-a"),
                             "record": FILE_RECORD})
        os.environ["PATH"] = str(env_b / "bin") + ":" + self.env["PATH"]
        with self.patched_clock(now):
            now.advance(bar.reconcile_seconds + 1)
            frames = self.press(bar, "a", "Q")
        self.assertEqual(self.title(frames[-1]),
                         "Galaxy Map: show · w Warmup: ON · Update: Q, gmap")

    # AC2: no false hint -----------------------------------------------------
    def test_ac2_r5_the_same_installed_build_shows_nothing(self):
        env_a = self.make_env("env-a", FILE_RECORD)
        now, bar = self.bar({"prefix": self.prefix(env_a), "record": FILE_RECORD})
        os.environ["PATH"] = str(env_a / "bin") + ":" + self.env["PATH"]
        frames = []
        with self.patched_clock(now):
            for keys in (("a",), (), ()):
                frames += self.press(bar, *keys,
                                     *self.reconcile_tick(bar, now), "q")
                self.assertEqual(self.title(frames[-1]), TODAYS)
        self.assertFalse(bar.update_installed)
        self.silent(bar, frames)

    def test_ac2_r6_an_editable_run_never_checks(self):
        env_b = self.make_env("env-b", {"url": "file:///r/B.partial", "dir_info": {}})
        now, bar = self.bar({"prefix": str(Path(self.temp.name) / "src"),
                             "record": {"url": "file:///src",
                                        "dir_info": {"editable": True}}})
        os.environ["PATH"] = str(env_b / "bin") + ":" + self.env["PATH"]
        with self.patched_clock(now), patch("gmap.update.installed") as installed:
            frames = self.press(bar, "a", *self.reconcile_tick(bar, now), "q")
        installed.assert_not_called()
        self.assertEqual(self.title(frames[-1]), TODAYS)
        self.silent(bar, frames)

    def test_ac2_r7_a_missing_running_record_never_checks(self):
        env_b = self.make_env("env-b", {"url": "file:///r/B.partial", "dir_info": {}})
        now, bar = self.bar({"prefix": str(Path(self.temp.name) / "env-a"),
                             "record": None})
        os.environ["PATH"] = str(env_b / "bin") + ":" + self.env["PATH"]
        with self.patched_clock(now), patch("gmap.update.installed") as installed:
            frames = self.press(bar, "a", *self.reconcile_tick(bar, now), "q")
        installed.assert_not_called()
        self.assertEqual(self.title(frames[-1]), TODAYS)
        self.silent(bar, frames)

    def test_ac2_r8_no_gmap_on_path_shows_nothing(self):
        empty = Path(self.temp.name) / "empty"
        empty.mkdir()
        self.path_only(empty, self.bin, self.tmux_dir, "/usr/bin", "/bin")
        now, bar = self.bar({"prefix": str(Path(self.temp.name) / "env-a"),
                             "record": FILE_RECORD})
        with self.patched_clock(now):
            frames = self.press(bar, "a", *self.reconcile_tick(bar, now), "q")
        self.assertIsNone(update.installed())  # The fixture really has no gmap.
        self.assertEqual(self.title(frames[-1]), TODAYS)
        self.silent(bar, frames)

    def test_installed_resolves_the_path_gmap_through_symlinks(self):
        """FR 2: shutil.which("gmap") is resolved through symlinks before its
        env is derived.  The fleet layout -- local/bin/gmap -> current/.venv/
        bin/gmap with current -> releases/<sha> -- is the one tempest uses; the
        un-resolved env (local/) holds no galaxy-map record, so a build that
        skips symlink resolution reads no record and reports None instead of
        the resolved release environment."""
        release = self.make_env("fleet/releases/abc.partial/.venv", FILE_RECORD)
        fleet = Path(self.temp.name) / "fleet"
        (fleet / "current").symlink_to(fleet / "releases" / "abc.partial")
        local_bin = Path(self.temp.name) / "local" / "bin"
        local_bin.mkdir(parents=True)
        (local_bin / "gmap").symlink_to(fleet / "current" / ".venv" / "bin" / "gmap")
        os.environ["PATH"] = str(local_bin) + ":" + self.env["PATH"]
        got = update.installed()
        self.assertIsNotNone(got)  # The resolved env has a readable record.
        self.assertEqual(got["prefix"], self.prefix(release))
        self.assertEqual(got["record"], FILE_RECORD)

    def test_ac2_r9_an_unreadable_installed_record_shows_nothing(self):
        env_b = self.make_env("env-b", "{not json")
        now, bar = self.bar({"prefix": str(Path(self.temp.name) / "env-a"),
                             "record": FILE_RECORD})
        os.environ["PATH"] = str(env_b / "bin") + ":" + self.env["PATH"]
        with self.patched_clock(now):
            frames = self.press(bar, "a", *self.reconcile_tick(bar, now), "q")
        self.assertFalse(bar.update_installed)
        self.assertEqual(self.title(frames[-1]), TODAYS)
        self.silent(bar, frames)

    # Cadence (FR 3, NFR Cost; AC1's "within one interval" upper bound) ------
    def test_ac1_r17_the_installed_check_runs_once_per_reconcile_interval(self):
        """FR 3, NFR Cost: the installed check runs once per reconcile
        interval and never once per loop tick.  An idle tick is 1 s and a busy
        tick 100 ms, so a loop-wired consultation multiplies the count while
        the interval-locked one stays at one per interval, partial intervals
        included.

        update.installed is substituted with None (no readable PATH record,
        silent per FR 7): this row judges how often it is consulted, not what
        it answers."""
        now, bar = self.bar({"prefix": str(Path(self.temp.name) / "env-a"),
                             "record": FILE_RECORD})
        idle = []
        with self.patched_clock(now), \
                patch("gmap.update.installed", return_value=None) as installed:
            frames = self.press(bar, "a", self.ticks(LOOP_TICKS, idle), "q")
            self.assertEqual(installed.call_count, 0)      # No interval yet.
            now.advance(bar.reconcile_seconds + 1)
            frames += self.press(bar, self.ticks(LOOP_TICKS, idle), "q")
            self.assertEqual(installed.call_count, 1)      # One interval, one.
            now.advance(1)                                 # A partial interval
            frames += self.press(bar, self.ticks(LOOP_TICKS, idle), "q")
            self.assertEqual(installed.call_count, 1)      # buys nothing.
            now.advance(bar.reconcile_seconds)             # Full interval.
            frames += self.press(bar, self.ticks(LOOP_TICKS, idle), "q")
            self.assertEqual(installed.call_count, 2)
        self.assertEqual(len(idle), 4 * LOOP_TICKS)  # The idles really ran.
        self.assertFalse(bar.update_installed)
        self.assertEqual(self.title(frames[-1]), TODAYS)
        self.silent(bar, frames)

    # AC3: the origin check --------------------------------------------------
    def git_start(self, record=None):
        return {"prefix": str(Path(self.temp.name) / "running"),
                "record": record if record is not None else GIT_RECORD}

    def test_ac3_r10_an_origin_ahead_shows_the_hint(self):
        self.origin_path(self.fake_git_dir())
        os.environ["GMAP_GIT_HEAD"] = "Y"
        now, bar = self.bar(self.git_start())
        with self.patched_clock(now):
            now.advance(901)
            frames = self.press(
                bar,
                self.until(lambda: len(self.git_calls()) == 1),
                self.until(lambda: bar.update_origin),
                "a", "q")
        self.assertEqual(self.title(frames[-1]),
                         "Galaxy Map: show · w Warmup: ON · Update: q, gmap")
        self.assertEqual(self.git_calls()[0]["argv"],
                         ["ls-remote", GIT_URL, "main"])

    def test_ac3_r11_an_equal_origin_shows_nothing(self):
        self.origin_path(self.fake_git_dir())
        os.environ["GMAP_GIT_HEAD"] = "X"
        now, bar = self.bar(self.git_start())
        with self.patched_clock(now):
            frames = self.press(
                bar,
                "a",
                self.step(lambda: now.advance(901)),
                self.until(lambda: len(self.git_calls()) == 1),
                self.until(lambda: self.done(bar)),
                "q")
        self.assertFalse(bar.update_origin)
        self.assertEqual(self.title(frames[-1]), TODAYS)
        self.silent(bar, frames)

    def test_ac3_r12_failed_checks_show_nothing_and_keep_the_result(self):
        self.origin_path(self.fake_git_dir())
        with self.subTest(part="a: git exits 128"):
            self.git_mode.write_text("exit 128")
            now, bar = self.bar(self.git_start())
            with self.patched_clock(now):
                frames = self.press(
                    bar,
                    "a",
                    self.step(lambda: now.advance(901)),
                    self.until(lambda: len(self.git_calls()) == 1),
                    self.until(lambda: self.done(bar)),
                    "q")
            self.assertEqual(self.title(frames[-1]), TODAYS)
            self.silent(bar, frames)
        with self.subTest(part="b: the check times out"):
            # Chosen approach: a subprocess.run spy asserts the exact kwargs
            # and raises TimeoutExpired — no real 10 s wait (r12b allowance).
            real_run = subprocess.run
            calls = []

            def spy(args, **kwargs):
                if args and args[0] == "git":
                    calls.append((list(args), dict(kwargs)))
                    raise subprocess.TimeoutExpired(list(args), kwargs.get("timeout"))
                return real_run(args, **kwargs)

            now, bar = self.bar(self.git_start())
            with self.patched_clock(now), patch("subprocess.run", side_effect=spy):
                frames = self.press(
                    bar,
                    "a",
                    self.step(lambda: now.advance(901)),
                    self.until(lambda: calls),
                    self.until(lambda: self.done(bar)),
                    "q")
            self.assertEqual(self.title(frames[-1]), TODAYS)
            self.silent(bar, frames)
            self.assertEqual(calls[0][0], ["git", "ls-remote", GIT_URL, "main"])
            self.assertEqual(calls[0][1]["timeout"], 10)
            self.assertEqual(calls[0][1]["env"]["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(calls[0][1]["env"]["GIT_SSH_COMMAND"],
                             "ssh -o BatchMode=yes -o ConnectTimeout=5")
        with self.subTest(part="c: a later failure keeps the hint"):
            self.git_mode.write_text("ok")
            os.environ["GMAP_GIT_HEAD"] = "Y"
            before = len(self.git_calls())
            now, bar = self.bar(self.git_start())
            with self.patched_clock(now):
                now.advance(901)
                frames = self.press(
                    bar,
                    self.until(lambda: bar.update_origin),
                    self.step(lambda: (self.git_mode.write_text("exit 128"),
                                       now.advance(901))),
                    self.until(lambda: len(self.git_calls()) > before + 1),
                    self.until(lambda: self.done(bar)),
                    "a", "q")
            self.assertEqual(len(self.git_calls()), before + 2)
            self.assertEqual(self.title(frames[-1]),
                             "Galaxy Map: show · w Warmup: ON · Update: q, gmap")

    def test_ac3_r13_non_git_and_editable_records_never_run_git(self):
        self.origin_path(self.fake_git_dir())
        for label, record in (
                ("file", FILE_RECORD),
                ("editable", {"url": "file:///src",
                              "dir_info": {"editable": True}})):
            with self.subTest(record=label):
                now, bar = self.bar(self.git_start(record))
                with self.patched_clock(now):
                    now.advance(1801)
                    self.press(bar, "z", "q")
                self.assertIsNone(bar._origin_thread)  # No check ever started.
                self.assertEqual(self.git_calls(), [])

    def test_ac3_r14_the_check_waits_900s_and_never_overlaps(self):
        release = Path(self.temp.name) / "release-git"
        self.git_mode.write_text(f"block {release}")
        self.origin_path(self.fake_git_dir())
        now, bar = self.bar(self.git_start())
        with self.patched_clock(now):
            now.advance(899)
            self.press(bar, "z", "q")
            self.assertIsNone(bar._origin_thread)  # No check before 900 s.
            self.assertEqual(self.git_calls(), [])
            now.advance(1)
            self.press(
                bar,
                self.until(lambda: bar._origin_thread is not None),
                self.until(lambda: len(self.git_calls()) == 1),
                "z", "q")
            first = bar._origin_thread
            now.advance(900)
            self.press(bar, "z", "q")
            # Still the same thread: a second call would have replaced it.
            self.assertIs(bar._origin_thread, first)
            self.assertTrue(first.is_alive())
        # A wait bounded by the real clock, then the log still shows one call.
        deadline = REAL_MONOTONIC() + 0.5
        while REAL_MONOTONIC() < deadline:
            time.sleep(0.02)
        self.assertEqual(len(self.git_calls()), 1)
        release.write_text("go")
        bar._origin_thread.join(10)

    def test_ac3_r15_ls_remote_command_env_and_timeout(self):
        self.origin_path(self.fake_git_dir())
        os.environ["GMAP_GIT_HEAD"] = "X"
        real_run = subprocess.run
        calls = []

        def spy(args, **kwargs):
            if args and args[0] == "git":
                calls.append((list(args), dict(kwargs)))
            return real_run(args, **kwargs)

        for label, record, revision in (
                ("requested", GIT_RECORD, "main"),
                ("absent", {"url": GIT_URL,
                            "vcs_info": {"vcs": "git", "commit_id": "X"}}, "HEAD")):
            with self.subTest(revision=label):
                calls.clear()
                self.git_log.write_text("")
                now, bar = self.bar(self.git_start(record))
                with self.patched_clock(now), \
                        patch("subprocess.run", side_effect=spy):
                    now.advance(901)
                    self.press(
                        bar,
                        self.until(lambda: len(self.git_calls()) == 1),
                        self.until(lambda: self.done(bar)),
                        "z", "q")
                self.assertEqual(calls[0][0],
                                 ["git", "ls-remote", GIT_URL, revision])
                self.assertEqual(calls[0][1]["timeout"], 10)
                self.assertEqual(calls[0][1]["env"]["GIT_TERMINAL_PROMPT"], "0")
                self.assertEqual(
                    calls[0][1]["env"]["GIT_SSH_COMMAND"],
                    "ssh -o BatchMode=yes -o ConnectTimeout=5")
                logged = self.git_calls()[0]
                self.assertEqual(logged["argv"], ["ls-remote", GIT_URL, revision])
                self.assertEqual(logged["env"]["GIT_TERMINAL_PROMPT"], "0")
                self.assertEqual(
                    logged["env"]["GIT_SSH_COMMAND"],
                    "ssh -o BatchMode=yes -o ConnectTimeout=5")

    def test_ac3_r16_quit_never_waits_for_a_pending_check(self):
        release = Path(self.temp.name) / "release-git"
        self.git_mode.write_text(f"block {release}")
        os.environ["GMAP_GIT_HEAD"] = "Y"  # A landed result would set the flag.
        self.origin_path(self.fake_git_dir())
        runner = RecordingRunner()
        now, bar = self.bar(self.git_start(), runner)
        started = REAL_MONOTONIC()
        with self.patched_clock(now):
            now.advance(901)
            self.press(
                bar, self.until(lambda: len(self.git_calls()) == 1), "q")
        # The check stayed pending on the blocked git; quit did not join it.
        self.assertLess(REAL_MONOTONIC() - started, 8)
        self.assertTrue(bar._origin_thread.is_alive())
        self.assertNotIn(update.origin_head, runner.jobs)
        self.assertNotIn(bar._origin_check, runner.jobs)
        release.write_text("go")
        bar._origin_thread.join(15)
        self.assertFalse(bar.update_origin)
        self.assertFalse(bar.update_installed)
