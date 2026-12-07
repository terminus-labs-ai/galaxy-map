"""gmap-97: hook-reported activity (hook-activity spec increment 1, AC1-AC3).

Boundaries substituted: the tracker (fixture `bd`), the native harness
(fixture executable) and tmux (a private socket server the fixture cleans up).
`gmap hook` runs as a real subprocess with TMUX_PANE and GMAP_TMUX_SOCKET set,
and the pane option is read back from that private server.  The status
surfaces are observed by wrapping subprocess.run (SessionFixture.spy), never
replaced, so every capture-pane is counted.
"""
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit.test_activity_detect import SessionFixture  # noqa: E402
from gmap import sessions  # noqa: E402

VALID = ("running", "idle", "question", "waiting")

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


class HookPrecedence(SessionFixture):
    """AC3: a valid @gmap-activity replaces the capture for Alive owned
    sessions in status and status_all; anything else keeps today's path."""

    @staticmethod
    def set_hook(session, value):
        sessions.tmux("set-option", "-p", "-t", session["pane"], "@gmap-activity", value)

    def test_ac3_valid_hook_value_is_the_activity_with_zero_captures(self):
        alive = self.launch("work-a")
        calls = self.spy()
        for value in VALID:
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
