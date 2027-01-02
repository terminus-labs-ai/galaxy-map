"""v reads the whole bead in the right pane: its card (gmap.card: bd show,
comments and history, rooted and read-only) in less with mouse-wheel
scrolling; no session, no selection label, no tracker write.  q returns the
pane to the details placeholder (or to the row's session).

Boundaries substituted: the tracker (fixture `bd`), tmux (a private socket
server) and the curses terminal (the scripted Screen).  Expected strings are
spelled out here, never read from gmap.sidebar.
"""
import json
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit.test_filter_hide import drive  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402

HINT = "No managed terminal here. Sidebar: c Claude, x Codex, s Spectre"
WORK_B = ["work-b", "Current B", "Status: in_progress", "Assignee: unassigned",
          "Notes: none", "", HINT]


def script(respawn):
    """The shell script of a respawn-pane running the card (sh -c <script> ...)."""
    return respawn[respawn.index("sh") + 2]


@unittest.skipIf(shutil.which("less") is None, "the reader needs less")
class BeadReader(Fixture):
    def setUp(self):
        super().setUp()
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")
        sessions.tmux("set-option", "-w", "-t", self.viewer, "remain-on-exit", "on")

    def bar(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "a")  # The complete work list: session-less rows are listed.
        return bar

    def select(self, bar, work_id):
        bar.select([row["record"]["id"] for row in bar.rows].index(work_id))

    def respawns(self, action):
        with patch("gmap.sessions.tmux", wraps=sessions.tmux) as tmux:
            action()
        return [list(call.args) for call in tmux.call_args_list if call.args[0] == "respawn-pane"]

    def reads(self):
        return [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]

    def wait(self, predicate):
        deadline = time.monotonic() + 5
        while not predicate() and time.monotonic() < deadline:
            time.sleep(.03)
        return predicate()

    def screen(self):
        return sessions.tmux("capture-pane", "-p", "-t", self.viewer).splitlines()

    def test_reader_command_is_rooted_read_only_and_scrolls(self):
        command = sidebar.reader_command(self.root, dict(id="work-b"), ["true"], ["echo", "x"])
        self.assertEqual(command[:4], ["-c", str(self.root.resolve()), "sh", "-c"])
        script = command[4]
        database = str(self.root.resolve() / ".beads")
        for part in ("-m gmap.card /usr/bin/env -u BEADS_DIR ",
                     " --readonly --sandbox --db " + database + " -- work-b",
                     "--clear-screen --tilde -R --mouse --wheel-lines=3",
                     "'-Pswork-b · q or Esc Esc back · / search · wheel scrolls'"):
            self.assertIn(part, script)
        self.assertEqual(command[5:], ["gmap-card", "echo", "x"])  # q execs the details.
        dotted = sidebar.reader_command(self.root, dict(id="beads-10.1"), ["true"], ["true"])[4]
        self.assertIn("-Psbeads-10\\.1 · q", dotted)  # less prompt metacharacters escaped.
        self.assertTrue(script.endswith('true >/dev/null 2>&1; exec "$@"'), script)
        hinted = sidebar.reader_command(self.root, dict(id="work-b"), ["true"], ["true"], "No agent session")[4]
        self.assertIn("-m gmap.card --hint 'No agent session' /usr/bin/env", hinted)

    def test_v_reads_the_selected_bead_without_session_or_write(self):
        bar = self.bar()
        self.select(bar, "work-b")
        sessions_before = sessions.tmux("list-sessions", "-F", "#{session_name}")
        before = len(self.reads())
        respawns = self.respawns(lambda: bar.actions[ord("v")]())
        self.assertEqual(len(respawns), 1, respawns)
        self.assertIn("--mouse", script(respawns[0]))
        self.assertTrue(self.wait(lambda: len(self.reads()) >= before + 3), self.reads())
        calls = self.reads()[before:]
        self.assertEqual(sorted(c[c.index("--json") + 1:] for c in calls),
                         [["comments", "work-b"], ["history", "work-b", "--events"], ["show", "work-b"]])
        self.assertTrue(all(c[:2] == ["--readonly", "--sandbox"] for c in calls), calls)
        self.assertEqual(sessions.tmux("list-sessions", "-F", "#{session_name}"), sessions_before)
        self.assertTrue(self.wait(lambda: sessions.tmux(
            "display", "-p", "-t", self.viewer, "#{mouse_any_flag}") == "1"))

    def test_v_on_a_session_row_names_its_agent_and_q_returns_to_the_session(self):
        self.cli("start", "work-a", "--harness", "claude")
        bar = self.bar()
        self.select(bar, "work-a")
        respawns = self.respawns(lambda: bar.actions[ord("v")]())
        self.assertEqual(len(respawns), 1, respawns)
        name = sessions.inspect(self.root, "work-a")["name"]
        self.assertIn("--hint 'Claude session: ", script(respawns[0]))
        self.assertEqual(respawns[0][-3:], ["attach-session", "-t", name])  # What q execs.

    def test_a_read_survives_refreshes_until_another_selection(self):
        bar = self.bar()
        self.select(bar, "work-b")
        bar.read()
        self.assertEqual(self.respawns(lambda: self.select(bar, "work-b")), [])  # As a refresh does.
        respawns = self.respawns(lambda: self.select(bar, "work-a"))
        self.assertEqual(len(respawns), 1, respawns)
        self.assertIn("-- work-a", script(respawns[0]))  # work-a's card, unfocused.

    def test_q_returns_the_pane_to_the_details(self):
        bar = self.bar()
        self.select(bar, "work-b")
        bar.read()
        self.assertTrue(self.wait(lambda: sessions.tmux(
            "display", "-p", "-t", self.viewer, "#{alternate_on}") == "1"))
        sessions.tmux("send-keys", "-t", self.viewer, "q")
        self.assertTrue(self.wait(lambda: self.screen()[:len(WORK_B)] == WORK_B), self.screen())

    def test_wheel_keeps_the_reader_and_esc_esc_returns_the_pane(self):
        if not sidebar.esc_quits(shutil.which("less")):
            self.skipTest("this less cannot bind a lone Esc")
        bar = self.bar()
        self.select(bar, "work-b")
        bar.read()
        self.assertTrue(self.wait(lambda: "work-b · q or Esc Esc back" in "\n".join(self.screen())),
                        self.screen())  # The prompt line says how to leave.
        sessions.tmux("send-keys", "-t", self.viewer, "-l", "\x1b[<65;10;5M")  # Wheel down.
        time.sleep(.5)
        self.assertIn("work-b · q or Esc Esc back", "\n".join(self.screen()))  # Still reading.
        sessions.tmux("send-keys", "-t", self.viewer, "Escape", "Escape")
        self.assertTrue(self.wait(lambda: self.screen()[:len(WORK_B)] == WORK_B), self.screen())

    def card_keys(self, work_id="work-b"):
        """Open work_id's card beside a stand-in sidebar pane that echoes its input."""
        if not sidebar.esc_quits(shutil.which("less")):
            self.skipTest("this less cannot bind keys")
        side = sessions.tmux("new-session", "-d", "-P", "-F", "#{pane_id}", "cat")
        bar = self.bar()
        self.select(bar, work_id)
        with patch.dict("os.environ", TMUX_PANE=side, TMUX=""):
            bar.read()
        self.assertTrue(self.wait(lambda: "q or Esc Esc back" in "\n".join(self.screen())), self.screen())
        return side

    def test_every_harness_key_in_the_card_reaches_the_sidebar(self):
        config = Path(self.temp.name) / "config" / "gmap"
        config.mkdir(parents=True)
        (config / "config.toml").write_text(
            "[harness.claude]\n[harness.codex]\n"
            '[harness.opencode]\ncommand = ["opencode"]\nkey = "o"\nlabel = "OpenCode"\n'
            '[harness.semi]\ncommand = ["semi"]\nkey = ";"\nlabel = "Semi"\n'
            '[harness.hash]\ncommand = ["hash"]\nkey = "#"\nlabel = "Hash"\n')
        with patch.dict("os.environ", XDG_CONFIG_HOME=str(config.parent)):
            for key in "cxo;#":
                with self.subTest(key=key):
                    side = self.card_keys()
                    sessions.tmux("send-keys", "-t", self.viewer, "-H", f"{ord(key):x}")
                    self.assertTrue(self.wait(lambda: sessions.tmux(
                        "capture-pane", "-p", "-t", side).strip() == key),
                        (sessions.tmux("capture-pane", "-p", "-t", side), self.screen()))

    def test_q_in_the_card_sends_nothing_to_the_sidebar(self):
        side = self.card_keys()
        sessions.tmux("send-keys", "-t", self.viewer, "q")
        self.assertTrue(self.wait(lambda: self.screen()[:len(WORK_B)] == WORK_B), self.screen())
        self.assertEqual(sessions.tmux("capture-pane", "-p", "-t", side).strip(), "")

    def test_the_card_of_a_row_with_a_session_binds_no_harness_key(self):
        self.cli("start", "work-a", "--harness", "claude")
        bar = self.bar()
        self.select(bar, "work-a")
        with patch.dict("os.environ", TMUX_PANE=self.viewer, TMUX=""):
            respawns = self.respawns(bar.read)
        self.assertNotIn("send-keys", script(respawns[0]))

    def test_leaving_the_picker_harness_step_closes_its_read(self):
        bar = self.bar()
        bar.open_picker()
        bar.picker.update(step="harness", record=self.records[2])
        bar.picker_key(ord("v"))
        self.assertEqual(self.respawns(bar.show), [])  # A refresh keeps the read.
        respawns = self.respawns(lambda: bar.picker_key(27))  # Esc: back to the bead list.
        self.assertEqual(bar.picker["step"], "record")
        self.assertEqual(len(respawns), 1, respawns)
        self.assertNotIn("-- work-c", script(respawns[0]))  # The selected row's card, not work-c's.
        self.assertIsNone(bar._bead_view)

    def test_a_picker_read_survives_with_no_row_selected_only_while_offered(self):
        bar = self.bar()
        bar.index = None  # An empty list: the picker read anchors to nothing.
        bar.open_picker()
        bar.picker.update(step="harness", record=self.records[2])
        bar.picker_key(ord("v"))
        self.assertEqual(self.respawns(bar.show), [])
        bar.picker = None  # Closed some other way.
        self.assertEqual(len(self.respawns(bar.show)), 1)

    def test_picker_harness_step_reads_without_label_or_launch(self):
        self.records[2]["labels"] = ["project:a"]  # work-c: not selected.
        self.save()
        bar = self.bar()
        before = len(self.reads())
        bar.open_picker()
        bar.picker.update(step="harness", record=self.records[2])
        respawns = self.respawns(lambda: bar.picker_key(ord("v")))
        self.assertEqual(len(respawns), 1, respawns)
        self.assertEqual(bar.picker["step"], "harness")  # Still choosing; nothing launched.
        self.assertTrue(self.wait(lambda: len(self.reads()) >= before + 2))
        self.assertFalse(any("update" in c or "create" in c for c in self.reads()[before:]))
        self.assertIsNone(sessions.inspect(self.root, "work-c"))


if __name__ == "__main__":
    unittest.main()
