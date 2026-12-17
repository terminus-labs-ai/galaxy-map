"""gmap-117 / launch links slice 3 (FR 7-8, FR 11, FR 13, NFR request-directory
safety): with a sidebar holding the root's controller lock, `gmap launch`
hands the launch to it through one request file in the root's launch
directory, <tempdir>/gmap-<uid>/<identity(root, "\\0launch")>.d/, and prints
the result file the sidebar writes.

AC7 (CLI side): `gmap launch` runs as a subprocess against a stand-in
process that holds the controller lock and follows the Interfaces' file
protocol itself (claim by rename to <name>.claimed, result <stem>.result),
so the CLI is tested against the documented files, not against gmap.links.
Boundaries substituted as in tests/unit/test_launch_detached.py: the tracker
(fixture `bd`), tmux (a private socket), the native harnesses, the gmap
config (a per-test XDG_CONFIG_HOME) and TMPDIR.

AC8, AC9 (sidebar side): a Sidebar(root, viewer, runner) with the fake
runner of tests/unit/test_background_reads.py, built as
tests/unit/test_background_writes.py builds it; request files are written
raw into the launch directory under a per-test tempfile.tempdir.  Boundaries
substituted: the tracker reads and the gmap:show write, the batched tmux
state read, the owned-session probe (``sessions.inspect``), other tmux
commands, the launch (its no-inject warning modelled in the fixture per the
documented data flow), the clock and the curses terminal."""
import copy
import curses
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from gmap import harnesses, sessions, sidebar
from tests.unit.test_background_reads import DRAIN, FakeClock, FakeRunner, Script, text
from tests.unit.test_launch_detached import NO_INJECT, PROMPT, TEXT, DetachedFixture, link, started

# gmap-130 (FR 8, 10): the result-file line of an `inject = "none"` harness
# carrying a prompt — the no-inject warning appended to today's exact text
# (adjudication note 2).
NO_INJECT_LINE = "started {} (codex); " + NO_INJECT

# The stand-in for a sidebar: it holds the root's controller lock, prints
# "locked", then acts on the launch directory by the Interfaces alone.
#   hold <seconds>   never claims; exits after the given time
#   leave            never claims; exits once a request appears
#   claim            claims the request, then exits without a result
#   result <json>    claims the request, writes <json> as its result, then
#                    waits for the directory to empty
# On a claim it logs the listing, the request and both modes it saw.
STAND_IN = r"""
import json, os, sys, time
from pathlib import Path
from gmap import sessions
root, directory, mode, payload, log = Path(sys.argv[1]), Path(sys.argv[2]), *sys.argv[3:5], Path(sys.argv[5])
def requests():
    names = os.listdir(directory) if directory.is_dir() else []
    return sorted(n for n in names if n.endswith(".json") and not n.startswith("."))
with sessions.controller(root):
    print("locked", flush=True)
    if mode == "hold":
        time.sleep(float(payload))
        sys.exit(0)
    while not requests():
        time.sleep(.01)
    if mode == "leave":
        sys.exit(0)
    name = requests()[0]
    request = directory / name
    seen = dict(listing=sorted(os.listdir(directory)), request=json.loads(request.read_text()),
                file_mode=request.stat().st_mode & 0o777, dir_mode=directory.stat().st_mode & 0o777)
    os.rename(request, directory / (name + ".claimed"))
    log.write_text(json.dumps(seen))
    if mode == "claim":
        sys.exit(0)
    (directory / ".result.tmp").write_text(payload)
    os.rename(directory / ".result.tmp", directory / (name[:-len(".json")] + ".result"))
    deadline = time.monotonic() + 20
    while os.listdir(directory) and time.monotonic() < deadline:
        time.sleep(.01)
"""
NOT_TAKEN = "gmap: sidebar did not take the request; nothing launched\n"


def launch_dir(base, root):
    """Interfaces: the launch directory, composed independently of gmap.links."""
    return Path(base) / f"gmap-{os.getuid()}" / (sessions.identity(root, "\0launch") + ".d")


class CliHandoff(DetachedFixture):
    """AC7: with the controller lock held, gmap launch writes one request,
    prints the result the sidebar writes and removes both files; waits
    follow [sidebar] reconcile_seconds."""

    def setUp(self):
        super().setUp()
        self.directory = launch_dir(self.temp.name, self.root)
        self.seen_log = Path(self.temp.name) / "seen.json"
        self.config = Path(self.temp.name) / "config" / "gmap" / "config.toml"

    def stand_in(self, mode, payload=""):
        process = subprocess.Popen(
            [sys.executable, "-c", STAND_IN, str(self.root), str(self.directory), mode, payload,
             str(self.seen_log)], env=self.env, stdout=subprocess.PIPE, text=True)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        self.addCleanup(process.stdout.close)
        self.assertEqual(process.stdout.readline(), "locked\n")
        return process

    def reconcile(self, seconds):
        with self.config.open("a") as config:
            config.write(f"[sidebar]\nreconcile_seconds = {seconds}\n")

    def files(self):
        return sorted(os.listdir(self.directory)) if self.directory.exists() else []

    def seen(self):
        return json.loads(self.seen_log.read_text())

    def timed(self, text):
        """Run gmap launch, noting whether a request file appeared meanwhile."""
        began, requests = time.monotonic(), set()
        process = subprocess.Popen([self.gmap, "launch", text], cwd=self.outside, env=self.env,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        while process.poll() is None:
            requests.update(n for n in self.files() if n.endswith(".json") and not n.startswith("."))
            time.sleep(.01)
        elapsed = time.monotonic() - began
        result = subprocess.CompletedProcess(process.args, process.returncode,
                                             process.stdout.read(), process.stderr.read())
        process.stdout.close()
        process.stderr.close()
        return result, elapsed, requests

    def assert_nothing_launched(self):
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertFalse(self.started_log.exists(), "a harness was started")
        self.assertEqual(self.updates(), [], "no tracker write")

    def test_prints_the_sidebar_result_and_removes_both_files(self):  # AC7-r1
        self.stand_in("result", json.dumps({"ok": True, "line": "started work-a (claude)"}))
        result = self.launch(link("harness=claude&" + TEXT))
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, "gmap: started work-a (claude)\n", ""))
        seen = self.seen()
        self.assertEqual(len(seen["listing"]), 1, "one request file")
        self.assertRegex(seen["listing"][0], r"^[0-9]+-[0-9]+\.json$")
        self.assertEqual(seen["request"], {"bead": "work-a", "harness": "claude", "agent": None,
                                           "prompt": PROMPT})
        self.assertEqual(self.files(), [], "request, claimed and result files are gone")
        self.assert_nothing_launched()  # The sidebar launches, not the CLI.

    def test_result_line_with_the_no_inject_warning_prints_whole(self):  # AC7-r1 (gmap-130)
        # FR 10: the sidebar's line for an `inject = "none"` harness carries
        # the no-inject warning; the CLI prints "gmap: " + the line it
        # receives, warning and all, on stdout, and exits 0.  The warning is
        # produced upstream (the sidebar-side test pins the real producer);
        # this pins the CLI never to drop or reorder part of the line.  The
        # stand-in's payload is the producer analog: it feeds the CLI exactly
        # the result file the documented producer writes.
        line = NO_INJECT_LINE.format("work-a")
        self.stand_in("result", json.dumps({"ok": True, "line": line}))
        result = self.launch(link("harness=codex&" + TEXT))
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, "gmap: " + line + "\n", ""))
        self.assertEqual(self.seen()["request"], {"bead": "work-a", "harness": "codex",
                                                  "agent": None, "prompt": PROMPT})
        self.assertEqual(self.files(), [], "request, claimed and result files are gone")
        self.assert_nothing_launched()

    def test_failed_result_goes_to_stderr_with_exit_1(self):  # AC7-r2
        self.stand_in("result", json.dumps({"ok": False, "line": "work-a is already starting"}))
        result = self.launch(link())
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (1, "", "gmap: work-a is already starting\n"))
        self.assertEqual(self.seen()["request"], {"bead": "work-a", "harness": "claude",
                                                  "agent": None, "prompt": None})
        self.assertEqual(self.files(), [])
        self.assert_nothing_launched()

    def test_request_file_is_0600_in_a_0700_directory(self):  # AC7-r3
        self.stand_in("result", json.dumps({"ok": True, "line": "started work-a (claude)"}))
        self.assertEqual(self.launch(link()).returncode, 0)
        seen = self.seen()
        self.assertEqual((oct(seen["file_mode"]), oct(seen["dir_mode"])), (oct(0o600), oct(0o700)))

    def test_unclaimed_request_removed_after_configured_reconcile_seconds(self):  # AC7-r4
        self.reconcile(2)
        self.stand_in("hold", "60")
        result, elapsed, requests = self.timed(link("harness=claude&" + TEXT))
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", NOT_TAKEN))
        self.assertEqual(len(requests), 1, "one request was written")
        self.assertEqual(self.files(), [], "the unclaimed request is removed")
        self.assertGreaterEqual(elapsed, 2)
        self.assertLess(elapsed, 4.5, "the configured 2 s, not the default 5 s")
        self.assert_nothing_launched()

    def test_unclaimed_request_removed_after_default_reconcile_seconds(self):  # AC7-r4
        self.stand_in("hold", "60")
        result, elapsed, requests = self.timed(link())
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", NOT_TAKEN))
        self.assertEqual(len(requests), 1)
        self.assertEqual(self.files(), [])
        self.assertGreaterEqual(elapsed, sidebar.RECONCILE_SECONDS)
        self.assertLess(elapsed, sidebar.RECONCILE_SECONDS + 2.5)
        self.assert_nothing_launched()

    def test_unclaimed_request_then_free_lock_launches_detached(self):  # AC7-r5
        self.reconcile(2)
        holder = self.stand_in("leave")
        result, elapsed, requests = self.timed(link("harness=claude&" + TEXT))
        self.assertEqual(holder.wait(5), 0, "the stand-in quit without claiming")
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, started("work-a", "claude"), ""))
        self.assertEqual(len(requests), 1)
        self.assertGreaterEqual(elapsed, 2, "it waited out the claim before launching")
        self.assertEqual(self.files(), [], "the unclaimed request is removed")
        self.assertEqual(sessions.inspect(self.root, "work-a")["state"], "Alive")
        self.assertEqual(len(self.starts(1)), 1, "one detached launch")

    def test_claimed_then_released_without_result_exits_1(self):  # AC7-r6
        self.stand_in("claim")
        result = self.launch(link("harness=claude&" + TEXT))
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (1, "", "gmap: sidebar quit before reporting; check: gmap status work-a\n"))
        self.assertEqual(self.seen()["request"]["bead"], "work-a", "the request was claimed")
        self.assert_nothing_launched()


def owned(bead, state="Alive"):
    return dict(name="$" + bead, pane="%" + bead, state=state, pid="1", workspace="/w",
                harness="claude", hook="")


class SidebarHandoff(TestCase):
    """AC8, AC9: the sidebar polls the launch directory each loop tick."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gmap-handoff-")
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "root"
        (self.root / "a").mkdir(parents=True)
        (self.root / "a" / ".gmap.yaml").write_text("label: project:a\nname: alpha\n")
        (base / "tmp").mkdir()
        self.enterContext(patch.object(tempfile, "tempdir", str(base / "tmp")))
        self.directory = launch_dir(base / "tmp", self.root)
        env = self.enterContext(patch.dict(os.environ))
        env.pop("TMUX_PANE", None)
        # gmap-130 (FR 10): the no-inject sidebar case models the documented
        # data flow in the launch mock below (a fixture-side producer), so the
        # sidebar never spawns a harness here; PATH keeps any stray lookup
        # failing fast.
        self.harness_bin = base / "bin"
        self.harness_bin.mkdir()
        self.enterContext(patch.dict(os.environ, {"PATH": f"{self.harness_bin}:{env['PATH']}"}))
        # gmap-130 (FR 10): the harness registry the fixture models.  Loaded
        # once per test over an isolated config, so the launch mock derives
        # which harnesses have no inject from the shared registry instead of
        # hard-coding a name.
        config_home = base / "config"
        (config_home / "gmap").mkdir(parents=True)
        (config_home / "gmap" / "config.toml").write_text("[harness.claude]\n\n[harness.codex]\n")
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(config_home)}):
            _, registry, _ = harnesses.load()
        self.no_inject = {name for name, entry in registry.items() if entry["inject"] == "none"}
        self.assertIn("codex", self.no_inject)
        self.records = [
            dict(id="work-a", title="Current A", status="open", labels=["gmap:show", "project:a"]),
            dict(id="work-b", title="Current B", status="open", labels=["gmap:show", "project:a"]),
            dict(id="work-d", title="Unselected D", status="open", labels=["project:a"]),
        ]
        self.states = {"work-a": (owned("work-a", "Exited"), "Exited", ""),
                       "work-b": (owned("work-b", "Exited"), "Exited", "")}
        self.owned = {}  # bead -> the session sessions.inspect reports now.
        self.at_launch = []  # (bead, result files present) at each launch.

        def selected(root):
            return [copy.deepcopy(r) for r in self.records if "gmap:show" in r["labels"]]

        def select(root, bead):
            next(r for r in self.records if r["id"] == bead)["labels"].append("gmap:show")

        def launch(root, record, folder, harness, agent=None, prompt=None, **kwargs):
            self.at_launch.append((record["id"], self.results()))
            self.states[record["id"]] = (owned(record["id"]), "Alive", "")
            session = owned(record["id"])
            # gmap-130 (FR 10): the documented producer's data flow — a
            # prompt-carrying start of a no-inject harness returns its session
            # dict carrying the warning under "launch_warning", which the
            # sidebar folds into the result line.
            if harness in self.no_inject and prompt is not None:
                session["launch_warning"] = (
                    f"launch: {harness} has no inject; prompt not delivered")
            return session

        self.selected = self.enterContext(patch("gmap.tracker.selected", side_effect=selected))
        self.read = self.enterContext(patch(
            "gmap.tracker.read", side_effect=lambda root, *args: copy.deepcopy(self.records)))
        self.select = self.enterContext(patch("gmap.tracker.select", side_effect=select))
        self.bd = self.enterContext(patch("gmap.tracker.invoke"))  # Any other bd process.
        self.status = self.enterContext(patch(
            "gmap.sessions.status_all",
            side_effect=lambda root, ids: {i: self.states.get(i, (None, sessions.NOT_STARTED, ""))
                                           for i in ids}))
        self.inspect = self.enterContext(patch(
            "gmap.sessions.inspect", side_effect=lambda root, bead: self.owned.get(bead)))
        self.tmux = self.enterContext(patch("gmap.sessions.tmux", return_value=""))
        self.launch = self.enterContext(patch("gmap.sessions.launch", side_effect=launch))
        for name in ("mousemask", "mouseinterval", "curs_set"):
            self.enterContext(patch("gmap.sidebar.curses." + name))
        self.clock = FakeClock()
        for name in ("monotonic", "time", "perf_counter"):
            self.enterContext(patch("time." + name, new=self.clock))
        self.runner = FakeRunner(lambda: (self.selected.call_count, self.status.call_count))

    def settled(self):
        bar = sidebar.Sidebar(self.root, "%viewer", runner=self.runner)
        self.drive(bar, DRAIN)
        self.assertEqual(self.runner.pending, [])
        self.assertEqual(self.ids(bar), ["work-a", "work-b"])
        self.assertEqual(bar.selected()["record"]["id"], "work-a")
        return bar

    def drive(self, bar, *keys):
        screen = Script(self.runner, [*keys, "q"], height=24)
        bar.run(screen)
        return screen

    def ids(self, bar):
        return [row["record"]["id"] for row in bar.rows]

    def request(self, name, raw=None, **fields):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = dict(dict(harness="claude", agent=None, prompt=None), **fields)
        (self.directory / name).write_text(json.dumps(data) if raw is None else raw)

    def files(self):
        return sorted(os.listdir(self.directory)) if self.directory.exists() else []

    def results(self):
        return [n for n in self.files() if n.endswith(".result")]

    def result(self, name):
        return json.loads((self.directory / (name[:-len(".json")] + ".result")).read_text())

    def starting(self, bar):
        return [row["record"]["id"] for row in bar.all_rows if row.get("starting")]

    # -- AC8: claimed within one tick; the picker's start path -------------
    def test_request_runs_through_selection_and_start_path(self):  # AC8-r1
        bar = self.settled()
        jobs, tick = self.runner.submitted, {}
        self.request("1-1.json", bead="work-d", prompt="P")

        def after_one_tick():
            row = bar.selected()
            tick.update(files=self.files(), jobs=self.runner.submitted - jobs,
                        selected=row["record"]["id"], starting=bool(row.get("starting")),
                        select=self.select.call_count, launch=self.launch.call_count)

        self.drive(bar, after_one_tick, DRAIN)
        self.assertEqual(tick, dict(files=["1-1.json.claimed"], jobs=1, selected="work-d",
                                    starting=True, select=0, launch=0),
                         "claimed on the next tick: a selected starting row and its queued write")
        self.select.assert_called_once_with(self.root, "work-d")
        self.launch.assert_called_once()
        args, kwargs = self.launch.call_args
        self.assertEqual((args[0], args[1]["id"], args[1]["title"], args[2]["label"], args[3:]),
                         (self.root, "work-d", "Unselected D", "project:a", ("claude", None)))
        self.assertEqual(kwargs, {"prompt": "P"}, "warmup on plus the request's prompt")
        self.assertEqual(self.at_launch, [("work-d", [])], "no result before the launch")
        self.assertEqual(self.result("1-1.json"), {"ok": True, "line": "started work-d (claude)"})
        mode = (self.directory / "1-1.result").stat().st_mode & 0o777
        self.assertEqual(oct(mode), oct(0o600))
        self.assertEqual(bar.selected()["record"]["id"], "work-d", "the selection is on the new row")
        self.assertEqual(self.starting(bar), [])

    def test_handed_off_start_keeps_warmup_with_the_toggle_off(self):  # AC8-r1 (FR 9-10)
        bar = self.settled()
        bar.toggle_warmup()
        self.assertFalse(bar.warmup)
        self.request("1-1.json", bead="work-b", prompt="P")
        self.drive(bar, DRAIN)
        self.assertEqual(self.launch.call_args.kwargs, {"prompt": "P"},
                         "a launch link is gmap start's warmup plus its prompt")

    def test_result_line_of_a_no_inject_start_carries_the_warning(self):  # AC8-r1 (gmap-130)
        # FR 10: the sidebar consumer against a fixture-modeled producer —
        # setUp's launch mock returns the session dict carrying the no-inject
        # warning per the documented data flow (gmap.sessions.launch sets
        # "launch_warning" for a prompt-carrying `inject = "none"` start);
        # only the sidebar side (result line and result file) is the code
        # under test, so the result file for an `inject = "none"` harness
        # carries the warning appended to "started <bead> (<harness>)".
        bar = self.settled()
        self.request("1-1.json", harness="codex", bead="work-b", prompt="P")
        self.drive(bar, DRAIN)
        self.launch.assert_called_once()
        self.assertEqual(self.result("1-1.json"),
                         {"ok": True, "line": NO_INJECT_LINE.format("work-b")})

    def test_owned_session_fails_with_fr11_line(self):  # AC8-r2
        bar = self.settled()
        self.owned["work-b"] = owned("work-b")  # Appeared since the last tmux read.
        jobs, index = self.runner.submitted, bar.index
        self.request("1-1.json", bead="work-b", prompt="P")
        tick = []
        self.drive(bar, lambda: tick.append((self.runner.submitted - jobs, bar.index,
                                             bar.selected()["record"]["id"], self.starting(bar))))
        self.assertEqual(self.result("1-1.json"), {
            "ok": False,
            "line": "work-b already has a session (Alive, claude); open with: gmap open work-b"})
        self.assertEqual(tick, [(0, index, "work-a", [])],
                         "no runner job, the selection unchanged, no starting row")
        self.launch.assert_not_called()
        self.select.assert_not_called()

    def test_bead_with_starting_row_fails_already_starting(self):  # AC8-r3
        bar = self.settled()
        jobs, seen = {}, []
        self.request("1-1.json", bead="work-d")

        def second_request():
            self.assertEqual(self.starting(bar), ["work-d"])
            self.assertEqual(bar.selected()["record"]["id"], "work-b", "k moved the selection")
            jobs["before"] = self.runner.submitted
            self.request("2-1.json", bead="work-d")

        self.drive(bar, lambda: None, "k", second_request,
                   lambda: seen.append((self.runner.submitted - jobs["before"],
                                        bar.selected()["record"]["id"], self.results())),
                   DRAIN)
        self.assertEqual(seen, [(0, "work-b", ["2-1.result"])],
                         "no runner job and the selection unchanged")
        self.assertEqual(self.result("2-1.json"), {"ok": False, "line": "work-d is already starting"})
        self.assertEqual([call.args[1]["id"] for call in self.launch.call_args_list], ["work-d"],
                         "only the first request launches")

    def test_two_requests_in_one_tick_run_in_file_name_order(self):  # AC8-r4
        bar = self.settled()
        self.request("2-1.json", bead="work-a")  # Written first, named second.
        self.request("1-1.json", bead="work-b")
        tick = []
        self.drive(bar, lambda: tick.append((self.files(), [
            item[2][1]["id"] for item in self.runner.pending if item[1] is sessions.launch])),
                   DRAIN)
        self.assertEqual(tick, [(["1-1.json.claimed", "2-1.json.claimed"], ["work-b", "work-a"])],
                         "both claimed in one tick, their launches submitted in name order")
        self.assertEqual([call.args[1] for call in self.inspect.call_args_list], ["work-b", "work-a"])
        self.assertEqual([call.args[1]["id"] for call in self.launch.call_args_list],
                         ["work-b", "work-a"])
        self.assertEqual((self.result("1-1.json"), self.result("2-1.json")),
                         ({"ok": True, "line": "started work-b (claude)"},
                          {"ok": True, "line": "started work-a (claude)"}))

    def test_failed_launch_writes_its_error_and_drops_the_starting_row(self):  # AC8-r5
        bar = self.settled()
        self.launch.side_effect = ValueError("launch: native harness unavailable")
        self.request("1-1.json", bead="work-b", prompt="P")
        tick = []
        self.drive(bar, lambda: tick.append(self.starting(bar)), DRAIN)
        self.assertEqual(tick, [["work-b"]], "the row was starting")
        self.launch.assert_called_once()
        self.assertEqual(self.result("1-1.json"),
                         {"ok": False, "line": "launch: native harness unavailable"})
        self.assertEqual(self.starting(bar), [], "the starting row is dropped")
        self.assertIn("work-b", self.ids(bar), "the record returns as an ordinary row")

    # -- AC9: request hygiene ----------------------------------------------
    def assert_malformed_removed(self, raw):
        bar = self.settled()
        jobs = self.runner.submitted
        self.request("1-1.json", raw=raw)
        screen = self.drive(bar, lambda: None)
        self.assertEqual([n for n in self.files() if ".json" in n], [],
                         "removed, claimed name included")
        self.assertIn("1-1.json", bar.message)
        self.assertIn("1-1.json", text(screen.frames[0]), "the status line names it")
        self.assertEqual(self.runner.submitted, jobs, "nothing submitted")
        for boundary in (self.launch, self.select, self.inspect):
            boundary.assert_not_called()

    def test_request_that_is_not_json_is_removed_and_reported(self):  # AC9-r1
        self.assert_malformed_removed("not json")

    def test_request_missing_bead_is_removed_and_reported(self):  # AC9-r2
        self.assert_malformed_removed(json.dumps({"harness": "claude", "agent": None,
                                                  "prompt": None}))

    def test_orphaned_result_removed_after_one_reconcile_interval(self):  # AC9-r3
        bar = self.settled()
        wait = bar.reconcile_seconds
        self.owned["work-b"] = owned("work-b")  # A failure result, written on the loop.
        self.request("1-1.json", bead="work-b")
        seen = []
        observe = lambda: seen.append(self.files())
        self.drive(bar, observe, lambda: self.clock.advance(wait - .5), observe,
                   lambda: self.clock.advance(1), observe)
        self.assertEqual(seen, [["1-1.json.claimed", "1-1.result"],
                                ["1-1.json.claimed", "1-1.result"], []],
                         "kept within one reconcile_seconds, then removed with its request")

    def test_empty_launch_directory_adds_no_job_or_read(self):  # AC9-r4
        bar = self.settled()
        counts = lambda: (self.runner.submitted, self.selected.call_count, self.read.call_count,
                          self.bd.call_count, self.status.call_count, self.inspect.call_count,
                          self.tmux.call_count)
        for present in (True, False):
            with self.subTest(directory_present=present):
                if present:
                    self.directory.mkdir(mode=0o700, parents=True)
                before = counts()
                self.drive(bar, *[lambda: None] * 5)
                self.assertEqual(counts(), before,
                                 "no runner job, tracker read or tmux read across the ticks")
                if present:
                    self.directory.rmdir()
        # The poll is live: a request is claimed on the next tick.
        self.request("1-1.json", bead="work-b")
        claimed = []
        self.drive(bar, lambda: claimed.append(self.files()), DRAIN)
        self.assertEqual(claimed[0][0], "1-1.json.claimed")
