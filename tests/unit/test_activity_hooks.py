"""gmap-97: hook-reported activity (hook-activity spec increment 1, AC1-AC3).

gmap-147 amends the precedence: a hook value never displays a session as less
urgent than a Blocked dialog already on its screen, so a pane whose hook value
is `question` or `running` pays exactly one visible-screen capture per refresh
and keeps its value unless the harness's blocked signature matches (AC1-AC3
here; AC4 is the WRITES table below and the explicit pin in
HookCommand.test_ac4_permissionrequest_still_writes_question).

Boundaries substituted: the tracker (fixture `bd`), the native harness
(fixture executable) and tmux (a private socket server the fixture cleans up).
`gmap hook` runs as a real subprocess with TMUX_PANE and GMAP_TMUX_SOCKET set,
and the pane option is read back from that private server.  The status
surfaces are observed by wrapping subprocess.run (SessionFixture.spy), never
replaced, so every capture-pane is counted.  Where a row must pin the captured
screen itself, `gmap.sessions.visible_output` is patched — the frozen seam of
the existing suites (tests/unit/test_activity_detect.py) — and the capture
count is then taken on that patched seam, stated per docstring.
"""
import curses
import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit import test_activity_blocked as blocked  # noqa: E402
from tests.unit.test_activity_detect import SessionFixture  # noqa: E402
from tests.unit.test_row_format import Screen, line  # noqa: E402,F401
from gmap import sessions, sidebar  # noqa: E402

GREEN, RED = curses.COLOR_GREEN, curses.COLOR_RED

VALID = ("running", "idle", "question", "waiting")
# gmap-147: the hook values whose pane gets one blocked-dialog capture.
CHECKED = ("question", "running")
# gmap-147: the hook values that stay exactly as gmap-97 left them.
UNCAPTURED = ("idle", "waiting")

# AC1: (event, stdin, value FR 1 writes) on an owned pane whose option starts unset.
WRITES = [
    ("SessionStart", "", "idle"),
    ("UserPromptSubmit", "{}", "running"),
    ("PostToolUse", "{}", "running"),
    ("PostToolUseFailure", "{}", "running"),
    ("PermissionRequest", "{}", "question"),
    ("PreToolUse", '{"tool_name":"AskUserQuestion"}', "question"),
    ("PreToolUse", '{"tool_name":"ask_user_question"}', "question"),
    ("Stop", '{"background_tasks":[{"type":"subagent"}]}', "running"),
    ("Stop", '{"background_tasks":[{"type":"workflow"}]}', "running"),
    ("Stop", '{"background_tasks":[{"type":"teammate"}]}', "running"),
    ("Stop", '{"background_tasks":[{"type":"shell"},{"type":"subagent"}]}', "running"),
    ("Stop", '{"background_tasks":[{"type":"shell"},{"type":"monitor"}]}', "waiting"),
    ("Stop", '{"background_tasks":[{"type":"monitor"}]}', "waiting"),
    ("Stop", '{"background_tasks":[{"type":"other"}]}', "idle"),
    ("Stop", '{"last_assistant_message":"Proceed?","background_tasks":[{"type":"shell"}]}', "question"),
    ("Stop", "", "idle"),
    ("Stop", '{"background_tasks":"x"}', "idle"),
    # A turn that ends by asking: the last paragraph is a short question (FR 29 rule).
    ("Stop", '{"last_assistant_message":"Done the 15 imports.\\n\\nDelete the other 10?"}', "question"),
    ("Stop", '{"last_assistant_message":"**Proceed?**"}', "question"),
    ("Stop", '{"last_assistant_message":"Proceed?\\n\\nDone."}', "idle"),
    ("Stop", '{"last_assistant_message":"Done."}', "idle"),
    ("Stop", '{"last_assistant_message":"a?\\nb?\\nc?\\nd?"}', "idle"),
    ("Stop", '{"last_assistant_message":"Run `make`?\\n\\n```\\nmake?\\n```"}', "idle"),
    ("Stop", '{"last_assistant_message":7}', "idle"),
    ("Stop", '{"last_assistant_message":"Proceed?","background_tasks":[{"type":"subagent"}]}', "running"),
]


class HookCommand(Fixture):
    """`gmap hook <Event>` against panes on the fixture's private server."""

    def setUp(self):
        super().setUp()
        self.assertNotIn("TMUX_PANE", self.env)

    def pane(self, name, work=None):
        """A new pane; `work` (when not None) becomes its @gmap-work tag."""
        pane = sessions.tmux("new-session", "-d", "-s", name, "-P", "-F", "#{pane_id}",
                             "sleep", "60")
        if work is not None:
            sessions.tmux("set-option", "-p", "-t", pane, "@gmap-work", work)
        return pane

    def owned(self):
        return self.pane("owned", '"work-a"')

    def hook(self, event, stdin="", pane=None, env=None, cwd=None):
        """Run `gmap hook <event>`; every run must be silent and exit 0 (FR 3)."""
        env = dict(self.env if env is None else env)
        if pane is not None:
            env["TMUX_PANE"] = pane
        result = subprocess.run([self.gmap, "hook", event], input=stdin, env=env,
                                cwd=cwd or self.root, capture_output=True, text=True,
                                timeout=10)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (0, "", ""))

    @staticmethod
    def options(pane):
        return sessions.tmux("show-options", "-p", "-t", pane)

    def activity(self, pane):
        """The pane's @gmap-activity, or None when the option is unset."""
        if "@gmap-activity" not in self.options(pane):
            return None
        return sessions.tmux("show-options", "-pqv", "-t", pane, "@gmap-activity")

    def preset(self, pane, value):
        if value is None:
            sessions.tmux("set-option", "-p", "-u", "-t", pane, "@gmap-activity")
        else:
            sessions.tmux("set-option", "-p", "-t", pane, "@gmap-activity", value)
        self.assertEqual(self.activity(pane), value)

    def assert_unchanged(self, event, stdin, preset):
        """The option keeps its preset value: the case table's preset, then a
        sentinel no FR 1 value equals, so any write at all is caught."""
        pane = self.owned()
        for value in (preset, "untouched"):
            with self.subTest(event=event, stdin=stdin, preset=value):
                self.preset(pane, value)
                self.hook(event, stdin, pane=pane)
                self.assertEqual(self.activity(pane), value)

    # -- AC1 -------------------------------------------------------------------

    def test_ac1_each_event_leaves_its_fr1_value_on_the_owned_pane(self):
        pane = self.owned()
        for event, stdin, expected in WRITES:
            with self.subTest(event=event, stdin=stdin):
                self.preset(pane, None)
                self.hook(event, stdin, pane=pane)
                self.assertEqual(self.activity(pane), expected)

    def test_ac1_pretooluse_for_another_tool_leaves_the_value_unchanged(self):
        self.assert_unchanged("PreToolUse", '{"tool_name":"Bash"}', "running")

    def test_ac1_unknown_event_leaves_the_value_unchanged(self):
        self.assert_unchanged("Notification", "{}", "idle")

    # -- AC2 -------------------------------------------------------------------

    def test_ac2_unset_tmux_pane_writes_nowhere(self):
        owned, other = self.owned(), self.pane("other")
        self.hook("UserPromptSubmit", "{}")
        for pane in (owned, other):
            self.assertIsNone(self.activity(pane))
        values = sessions.tmux("list-panes", "-a", "-F", "#{@gmap-activity}")
        self.assertEqual(values.strip(), "", "no pane on the server gains the option")

    def test_ac2_pane_without_a_work_tag_is_not_written(self):
        pane = self.pane("untagged")
        self.assertNotIn("@gmap-work", self.options(pane))
        self.hook("UserPromptSubmit", "{}", pane=pane)
        self.assertIsNone(self.activity(pane))

    def test_ac2_pane_with_an_empty_work_tag_is_not_written(self):
        pane = self.pane("empty-tag", "")
        self.assertIn("@gmap-work", self.options(pane), "the tag is set, but empty")
        self.assertEqual(sessions.tmux("show-options", "-pqv", "-t", pane, "@gmap-work"), "")
        self.hook("UserPromptSubmit", "{}", pane=pane)
        self.assertIsNone(self.activity(pane))

    def test_ac2_unreachable_server_is_silent_and_exits_zero(self):
        socket = Path(self.temp.name) / "no-server.sock"
        self.hook("UserPromptSubmit", "{}", pane="%0",
                  env=dict(self.env, GMAP_TMUX_SOCKET=str(socket)))
        self.assertFalse(socket.exists(), "the hook never starts a tmux server")

    def test_ac2_stop_with_non_json_stdin_writes_idle(self):
        pane = self.owned()
        self.preset(pane, None)
        self.hook("Stop", "not json", pane=pane)
        self.assertEqual(self.activity(pane), "idle")

    def test_ac2_pretooluse_with_non_json_stdin_writes_nothing(self):
        self.assert_unchanged("PreToolUse", "not json", "running")

    def test_ac2_hook_writes_from_a_directory_with_no_beads(self):
        elsewhere = Path(self.temp.name) / "elsewhere"
        elsewhere.mkdir()
        self.assertFalse((elsewhere / ".beads").exists())
        pane = self.owned()
        self.hook("UserPromptSubmit", "{}", pane=pane, cwd=elsewhere)
        self.assertEqual(self.activity(pane), "running")

    # AC4 (gmap-147): the FR 1 table stays — PermissionRequest answers
    # `question`, and the hook itself never touches the prompt on screen.
    def test_ac4_permissionrequest_still_writes_question(self):
        pane = self.owned()
        self.preset(pane, None)
        self.hook("PermissionRequest", "{}", pane=pane)
        self.assertEqual(self.activity(pane), "question")
        # `self.hook` already pins process silence and exit 0 (FR 3), and the
        # pane needs no input to hold the value: the dialog stays unanswered.
        self.assertEqual(sessions.tmux("capture-pane", "-p", "-t", pane), "")


class ScreenHook(SessionFixture):
    """gmap-97 AC3, as amended by gmap-147: a valid @gmap-activity is still
    the activity for Alive owned sessions in status and status_all, except
    that `question` and `running` now pay exactly one blocked-dialog capture;
    `idle`, `waiting` and an unset/invalid value keep the gmap-97 path."""

    @staticmethod
    def set_hook(session, value):
        sessions.tmux("set-option", "-p", "-t", session["pane"], "@gmap-activity", value)

    def hook_screen(self, screens):
        """Patch the frozen capture seam so a hooked pane shows `screens`.

        `screens` is a mapping of pane ID to the screen text that pane
        "shows", or one text for every pane; a pane missing from the mapping
        captures as an empty screen.  Returns the patched mock, whose
        `call_args_list` is the capture count this test asserts on (the row's
        "one capture" claim counted on the seam, as the module docstring
        states).
        """
        def capture(session):
            if isinstance(screens, str):
                return screens
            return screens.get(session["pane"], "")

        patcher = patch("gmap.sessions.visible_output", side_effect=capture)
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    def assert_screen_capture(self, surface, value, expected):
        """One refresh of `surface` ("status" or "status_all") with the hooked
        work-a pane showing the screen the test pinned: activity `expected`,
        no capture-pane reaching real tmux (the seam answered the pane's one
        capture) and no classify_activity call on the hooked path.  Returns
        that mock."""
        calls = self.spy()
        with patch("gmap.sessions.classify_activity") as classify:
            if surface == "status":
                session, state, _ = sessions.status(self.root, "work-a")
            else:
                session, state, _ = sessions.status_all(self.root, ["work-a"])["work-a"]
        self.assertEqual(state, "Alive")
        self.assertEqual(session["hook"], value, "the fixture pane holds the hook value")
        self.assertEqual(session["activity"], expected)
        captures = [call for call in calls if "capture-pane" in call]
        self.assertEqual(captures, [],
                         f"{surface}: the pinned screen replaced the real capture: {captures}")
        return classify

    def pane_of(self, work_id):
        return sessions.inspect(self.root, work_id)["pane"]

    def test_ac3_idle_and_waiting_stay_zero_capture_values(self):
        alive = self.launch("work-a")
        calls = self.spy()
        for value in UNCAPTURED:
            self.set_hook(alive, value)
            with self.subTest(surface="status", value=value):
                calls.clear()
                session, state, _ = sessions.status(self.root, "work-a")
                self.assertEqual(state, "Alive")
                self.assertEqual(session["activity"], value)
                self.assertEqual(self.captures_for(calls, alive["pane"]), 0)
            with self.subTest(surface="status_all", value=value):
                calls.clear()
                session, state, _ = sessions.status_all(self.root, ["work-a"])["work-a"]
                self.assertEqual(state, "Alive")
                self.assertEqual(session["activity"], value)
                self.assertEqual(self.captures_for(calls, alive["pane"]), 0)

    def test_ac3_checked_hook_value_keeps_itself_on_a_nonmatching_screen(self):
        # gmap-147 AC2/AC3: running and question now pay exactly ONE real
        # capture per refresh and keep their value, because the pane's own
        # screen (the fixture native's echoed text) matches no blocked
        # signature.
        alive = self.launch("work-a")
        calls = self.spy()
        for value in CHECKED:
            self.set_hook(alive, value)
            with self.subTest(surface="status", value=value):
                calls.clear()
                session, state, _ = sessions.status(self.root, "work-a")
                self.assertEqual(state, "Alive")
                self.assertEqual(session["activity"], value)
                self.assertEqual(self.captures_for(calls, alive["pane"]), 1)
            with self.subTest(surface="status_all", value=value):
                calls.clear()
                session, state, _ = sessions.status_all(self.root, ["work-a"])["work-a"]
                self.assertEqual(state, "Alive")
                self.assertEqual(session["activity"], value)
                self.assertEqual(self.captures_for(calls, alive["pane"]), 1)

    def test_ac3_unset_or_bogus_value_captures_once_and_classifies(self):
        alive = self.launch("work-a")
        calls = self.spy()
        for value in (None, "bogus"):
            if value is None:
                self.assertNotIn("@gmap-activity",
                                 sessions.tmux("show-options", "-p", "-t", alive["pane"]))
            else:
                self.set_hook(alive, value)
            for surface in ("status", "status_all"):
                with self.subTest(surface=surface, value=value), \
                        patch("gmap.sessions.classify_activity",
                              return_value="classified") as classify:
                    calls.clear()
                    if surface == "status":
                        session, state, _ = sessions.status(self.root, "work-a")
                    else:
                        session, state, _ = sessions.status_all(self.root, ["work-a"])["work-a"]
                    self.assertEqual(state, "Alive")
                    self.assertEqual(self.captures_for(calls, alive["pane"]), 1)
                    self.assertEqual(classify.call_count, 1)
                    self.assertEqual(classify.call_args.args[0], "claude")
                    self.assertEqual(session["activity"], "classified")

    def test_ac3_exited_and_unknown_sessions_carry_no_activity(self):
        self.launch("work-b")
        self.wait_state("work-b", "Exited")
        exited = sessions.inspect(self.root, "work-b")
        unknown = self.unknown("work-c")
        for work_id, session, expected in (("work-b", exited, "Exited"),
                                           ("work-c", unknown, sessions.UNKNOWN)):
            for value in VALID:
                self.set_hook(session, value)
                with self.subTest(work_id=work_id, value=value):
                    found, state, _ = sessions.status(self.root, work_id)
                    self.assertEqual(state, expected)
                    self.assertNotIn("activity", found)
                    found, state, _ = sessions.status_all(self.root, [work_id])[work_id]
                    self.assertEqual(state, expected)
                    self.assertNotIn("activity", found)

    def test_ac3_batched_read_mixes_hooked_and_captured_panes(self):
        hooked = self.launch("work-a")
        plain = self.launch("work-b")
        self.set_hook(hooked, "idle")
        calls = self.spy()
        results = sessions.status_all(self.root, ["work-a", "work-b"])
        self.assertEqual(results["work-a"][0]["activity"], "idle")
        self.assertIn("activity", results["work-b"][0])
        self.assertEqual(self.captures_for(calls, hooked["pane"]), 0)
        self.assertEqual(self.captures_for(calls, plain["pane"]), 1)
        tmux_calls = [call for call in calls if call[0] == "tmux"]
        self.assertEqual([call for call in tmux_calls if "list-panes" in call],
                         [tmux_calls[0]], "the hook value rides the one batched read")
        self.assertEqual(len(tmux_calls), 2, tmux_calls)


class HookedBlockedOverride(ScreenHook):
    """gmap-147 AC1/AC2/AC3: on a pane whose hook value is `question` or
    `running`, one capture of the visible screen decides whether a Blocked
    dialog is sitting there.  A match shows blocked; no match, no signature
    for the harness and a failed capture all keep the reported value."""

    # AC1-r1: @gmap-activity=question, Claude bash-permission dialog.
    def test_ac1_question_pane_showing_a_permission_dialog_is_blocked(self):
        alive = self.launch("work-a")
        self.set_hook(alive, "question")
        self.hook_screen(blocked.CLAUDE_BASH_PERMISSION)
        classify = self.assert_screen_capture(
            "status", "question", "blocked",
        )
        self.assertEqual(classify.call_count, 0,
                         "the hooked path consults the blocked signature, never classify_activity")

    # AC1-r2: @gmap-activity=running, MCP elicitation (fires no installed hook).
    def test_ac1_running_pane_showing_an_mcp_elicitation_is_blocked(self):
        alive = self.launch("work-a")
        self.set_hook(alive, "running")
        # A second pane shows a dialog too: work-a's verdict must come from
        # its own screen only.
        self.hook_screen({alive["pane"]: blocked.CLAUDE_MCP_ELICITATION,
                          "%other": blocked.CLAUDE_BASH_PERMISSION})
        session, state, _ = sessions.status_all(self.root, ["work-a"])["work-a"]
        self.assertEqual(state, "Alive")
        self.assertEqual(session["activity"], "blocked")

    # AC1-r2's row half: the ✋ Blocked glyph and the tier-1 sort come from
    # the activity the status surfaces report, over the real launcher and the
    # real sidebar rows (the ActivityRows pattern of
    # tests/unit/test_activity_detect.py), with only the captured screen
    # supplied through the frozen seam.
    def setUp(self):
        super().setUp()
        env = self.enterContext(patch.dict(os.environ))
        env.pop("TMUX_PANE", None)
        self.pairs = {}

    def render(self, keys=("a", "q")):
        """Run the sidebar over the fixture tracker and the real tmux state."""
        self.pairs.clear()
        with ExitStack() as stack:
            for target, kwargs in [
                    ("curses.has_colors", dict(return_value=True)),
                    ("curses.start_color", {}), ("curses.use_default_colors", {}),
                    ("curses.init_pair", dict(side_effect=lambda n, fg, bg: self.pairs.__setitem__(n, (fg, bg)))),
                    ("curses.color_pair", dict(side_effect=lambda n: n << 8)),
                    ("curses.pair_number", dict(side_effect=lambda a: (a & curses.A_COLOR) >> 8)),
                    ("curses.can_change_color", dict(return_value=False)),
                    ("curses.mousemask", {}), ("curses.mouseinterval", {}),
                    ("curses.curs_set", {}), ("curses.doupdate", {}),
                    ("gmap.sessions.tmux", dict(return_value=""))]:
                stack.enter_context(patch(target, **kwargs))
            stack.enter_context(patch.object(curses, "COLORS", 256, create=True))
            stack.enter_context(patch.object(curses, "COLOR_PAIRS", 256, create=True))
            bar = sidebar.Sidebar(self.root, self.viewer)
            screen = Screen(list(keys), height=30)
            bar.run(screen)
        self.assertFalse(screen.overflow, "a row wrote past the sidebar width")
        return bar, screen.frames

    def fg(self, attr):
        pair = (attr & curses.A_COLOR) >> 8
        if not pair:
            return -1
        self.assertIn(pair, self.pairs, "colour pair used before init_pair")
        return self.pairs[pair][0]

    def glyph(self, frames, work_id):
        """The session-column glyph and colour of the row showing this ID."""
        for frame in frames:
            for y in range(len(frame)):
                text = line(frame, y)  # noqa: F405
                if work_id in text:
                    x = next(i for i in range(10, len(text)) if text[i] != " ")
                    return text[x], self.fg(frame[y][x][1])
        self.fail(f"no row for {work_id}")

    def test_ac1_a_hooked_pane_overridden_to_blocked_renders_the_blocked_row(self):
        alive = self.launch("work-a")
        self.set_hook(alive, "running")
        plain_screen = sessions.output(alive)  # the fixture pane's own text
        with patch("gmap.sessions.visible_output", return_value=plain_screen):
            bar, frames = self.render()
        row = next(r for r in bar.rows if r["record"]["id"] == "work-a")
        self.assertEqual((row["state"], row["session"]["activity"]), ("Alive", "running"),
                         "the hook value over a plain screen still reads Running")
        self.assertEqual(self.glyph(frames, "work-a"), ("▶", GREEN),
                         "Running keeps the green play")
        self.assertEqual(sidebar.tier(row), 3)
        with patch("gmap.sessions.visible_output",
                   return_value=blocked.CLAUDE_MCP_ELICITATION):
            bar, frames = self.render()
        row = next(r for r in bar.rows if r["record"]["id"] == "work-a")
        self.assertEqual(row["session"]["activity"], "blocked",
                         "the dialog on the hooked pane's screen outranks its hook value")
        self.assertEqual(self.glyph(frames, "work-a"), sidebar.ACTIVITY_ICONS["blocked"])
        self.assertEqual(sidebar.tier(row), 1, "a blocked row sorts in tier 1")
        question = dict(state="Alive", session={"activity": "question"},
                        record=dict(id="x-1", status="open", labels=["gmap:show"]))
        self.assertEqual(sidebar.tier(question), 1)

    # AC2-r1: @gmap-activity=question over the ordinary question screen.
    def test_ac2_question_pane_on_a_plain_question_screen_keeps_question(self):
        alive = self.launch("work-a")
        self.set_hook(alive, "question")
        self.hook_screen(blocked.CLAUDE_QUESTION)
        self.assert_screen_capture(
            "status", "question", "question",
        )

    # AC2-r2: @gmap-activity=running over the ordinary running screen.  Here
    # the screen is NOT pinned: the fixture pane's own text ("NATIVE ..." at
    # the bottom) matches no blocked signature, so the real capture-pane runs
    # and is counted on real tmux (spy over subprocess.run, as the frozen
    # suites count calls).
    def test_ac2_running_pane_on_a_running_screen_keeps_running(self):
        alive = self.launch("work-a")
        self.set_hook(alive, "running")
        calls = self.spy()
        for surface in ("status", "status_all"):
            with self.subTest(surface=surface):
                calls.clear()
                session, state, _ = (
                    sessions.status(self.root, "work-a") if surface == "status"
                    else sessions.status_all(self.root, ["work-a"])["work-a"]
                )
                self.assertEqual((state, session["activity"]), ("Alive", "running"))
                self.assertEqual(self.captures_for(calls, alive["pane"]), 1,
                                 "the check costs exactly one real capture-pane")

    # AC3-r1: the idle pane stays a zero-capture idle value even when a
    # dialog sits on its screen, and an unhooked pane in the same batch keeps
    # the existing single-capture classify_activity path.
    def test_ac3_idle_pane_is_never_captured_and_an_unhooked_pane_still_is(self):
        work_a = self.launch("work-a")
        work_b = self.launch("work-b")
        self.set_hook(work_a, "idle")
        # A dialog sits on both screens.
        captures = self.hook_screen(blocked.CLAUDE_BASH_PERMISSION)
        for ids in (["work-a"], ["work-a", "work-b"]):
            for surface in ("status", "status_all"):
                with self.subTest(surface=surface, ids=ids):
                    if surface == "status" and len(ids) > 1:
                        continue  # the per-row probe reads one work ID
                    del captures.call_args_list[:]
                    session, state, _ = (
                        sessions.status(self.root, "work-a") if surface == "status"
                        else sessions.status_all(self.root, ids)["work-a"]
                    )
                    self.assertEqual((state, session["activity"]), ("Alive", "idle"))
                    # The run's only capture is the unhooked work-b pane's
                    # own: the idle pane never pays the question/running
                    # capture, and the dialog on its screen is never read.
                    panes = [c.args[0]["pane"] for c in captures.call_args_list]
                    self.assertEqual(panes, [] if len(ids) == 1 else [work_b["pane"]], panes)

    # AC3-r2: a batched read mixes hooked `question`/`running` and unhooked
    # panes; every pane gets its own single capture and its own verdict.
    def test_ac3_batched_read_captures_each_checked_pane_exactly_once(self):
        hooked = {}
        for work_id, hook_value in (("work-a", "question"), ("work-b", "running")):
            pane = self.launch(work_id)["pane"]
            sessions.tmux("set-option", "-p", "-t", pane, "@gmap-activity", hook_value)
            hooked[pane] = hook_value
        unhooked = self.launch("work-c")["pane"]
        screens = {
            self.pane_of("work-a"): blocked.CLAUDE_BASH_PERMISSION,
            self.pane_of("work-b"): blocked.CLAUDE_MCP_ELICITATION,
            self.pane_of("work-c"): blocked.CLAUDE_BASH_PERMISSION,
        }
        captures = self.hook_screen(screens)
        results = sessions.status_all(self.root, ["work-a", "work-b", "work-c"])
        self.assertEqual(
            {wid: results[wid][0]["activity"] for wid in results},
            {"work-a": "blocked", "work-b": "blocked", "work-c": "blocked"},
        )
        self.assertEqual(len(captures.call_args_list), 3, captures.call_args_list)
        for pane in hooked:
            mine = [c for c in captures.call_args_list if c.args[0]["pane"] == pane]
            self.assertEqual(len(mine), 1, f"one capture for the hooked pane {pane}")
        mine = [c for c in captures.call_args_list if c.args[0]["pane"] == unhooked]
        self.assertEqual(len(mine), 1, "the unhooked pane keeps its single capture")

    def test_ac3_pane_with_a_spectre_hook_value_has_no_blocked_signature(self):
        # No blocked signature exists for spectre: the capture finds nothing
        # and the reported value stands.
        alive = self.launch("work-a", "spectre")
        self.set_hook(alive, "running")
        self.hook_screen(blocked.CLAUDE_BASH_PERMISSION)
        self.assert_screen_capture(
            "status", "running", "running",
        )

    # Implementation notes step 1 / decision 3: a failed capture keeps the
    # hook value — never a guessed state.
    def test_a_failed_capture_on_a_checked_pane_keeps_the_hook_value(self):
        alive = self.launch("work-a")

        def fail(session):
            raise ValueError("tmux: capture-pane failed")

        for value in CHECKED:
            self.set_hook(alive, value)
            with self.subTest(surface="status", value=value):
                with patch("gmap.sessions.visible_output", side_effect=fail):
                    session, state, _ = sessions.status(self.root, "work-a")
                self.assertEqual((state, session["activity"]), ("Alive", value))
            with self.subTest(surface="status_all", value=value):
                with patch("gmap.sessions.visible_output", side_effect=fail):
                    session, state, _ = sessions.status_all(self.root, ["work-a"])["work-a"]
                self.assertEqual((state, session["activity"]), ("Alive", value))

    def test_a_failed_capture_on_an_unhooked_pane_still_reads_running(self):
        # The unhooked path's FR 28 default (capture failure -> Running) is
        # untouched by the new branch.
        alive = self.launch("work-a")

        def fail(session):
            raise ValueError("tmux: capture-pane failed")

        for surface in ("status", "status_all"):
            with self.subTest(surface=surface):
                with patch("gmap.sessions.visible_output", side_effect=fail):
                    session, state, _ = (
                        sessions.status(self.root, "work-a") if surface == "status"
                        else sessions.status_all(self.root, ["work-a"])["work-a"]
                    )
                self.assertEqual(state, "Alive")
                self.assertEqual(session["activity"], "running")
