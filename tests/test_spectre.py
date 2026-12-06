"""Spectre uses the same owned native terminals as the existing harnesses."""
from tests.unit.test_filter_hide import drive
import json
import os
import shutil
import time
from pathlib import Path
from unittest.mock import patch
from fixtures import Fixture
import test_cli
from test_sidebar_keys import Screen
from gmap import sessions, sidebar


class Spectre(Fixture):
    attach = test_cli.InstalledCLI.attach

    def test_cli_launch_agents_cwd_reuse_open_and_exit(self):
        self.assertEqual(self.cli("status", "work-a").strip(), "Not started")
        for work, folder, agent in (("work-a", "a", "liara"), ("work-b", "b", "miranda")):
            args = ("--agent", "liara") if work == "work-a" else ()
            before = (self.root / "data.json").read_text()
            self.assertIn("Alive", self.cli("start", work, "--harness", "spectre", *args))
            session = sessions.inspect(self.root, work)
            self.assertEqual(session["harness"], "spectre")
            argv = ["--agent", agent, "--session-id", work]
            self.wait_output(session, "NATIVE")
            output = sessions.tmux("capture-pane", "-p", "-J", "-S", "-", "-t", session["pane"])
            self.assertIn(str(self.root / folder) + " " + repr(argv), output)
            self.assertEqual(self.cli("status", work).strip(), "Alive")
            self.cli("start", work, "--harness", "spectre", "--agent", "tali")
            self.assertEqual(sessions.inspect(self.root, work), session)
            self.assertEqual((self.root / "data.json").read_text(), before)
            writes = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()
                      if "update" in json.loads(line) or "create" in json.loads(line)]
            self.assertEqual(writes, [])
            output = sessions.tmux("capture-pane", "-p", "-J", "-S", "-", "-t", session["pane"])
            self.assertIn(str(self.root / folder) + " " + repr(argv), output)
            self.attach(work)
            self.assertEqual(sessions.inspect(self.root, work), session)
        first = sessions.inspect(self.root, "work-a")
        sessions.tmux("send-keys", "-t", first["pane"], "quit", "Enter")
        self.wait_output(first, "USER:quit")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and sessions.inspect(self.root, "work-a")["state"] != "Exited":
            time.sleep(.03)
        self.assertIn("Exited", self.cli("status", "work-a"))
        self.assertIn("USER:quit", self.cli("status", "work-a"))
        self.attach("work-a", interactive=False)
        self.cli("start", "work-a", "--harness", "spectre")
        self.assertEqual(sessions.inspect(self.root, "work-a")["pane"], first["pane"])
        self.assertEqual(sessions.inspect(self.root, "work-b")["state"], "Alive")

    def test_default_miranda_is_independent_of_record_assignee(self):
        for agent in ("edi", "liara", "miranda", "tali", None, "", "diego"):
            with self.subTest(agent=agent):
                self.records[0]["assignee"] = agent
                self.save()
                self.cli("start", "work-a", "--harness", "spectre")
                session = sessions.inspect(self.root, "work-a")
                self.wait_output(session, "NATIVE")
                output = sessions.tmux("capture-pane", "-p", "-J", "-S", "-", "-t", session["pane"])
                self.assertIn(repr(["--agent", "miranda",
                                    "--session-id", "work-a"]), output)
                sessions.tmux("kill-session", "-t", session["name"])

    def test_cli_accepts_every_discovered_agent_and_rejects_undiscovered(self):
        # AC 3: discovery drives acceptance; the roster is read per invocation.
        for agent in ("edi", "liara", "miranda", "tali", "vexa"):
            with self.subTest(agent=agent):
                self.assertIn("Alive", self.cli("start", "work-a", "--harness", "spectre",
                                                "--agent", agent))
                session = sessions.inspect(self.root, "work-a")
                self.wait_output(session, "NATIVE")
                output = sessions.tmux("capture-pane", "-p", "-J", "-S", "-", "-t", session["pane"])
                self.assertIn(repr(["--agent", agent, "--session-id", "work-a"]), output)
                sessions.tmux("kill-session", "-t", session["name"])
        for agent in ("diego", ""):
            with self.subTest(agent=agent):
                self.assertIn("agent", self.cli("start", "work-a", "--harness", "spectre",
                                                "--agent", agent, ok=False))
                self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_dropping_an_agent_yaml_needs_no_restart(self):
        # Read fresh per call: the CLI sees a roster edit on the next invocation.
        (Path(self.env["SR2_HOME"]) / "agents" / "vexa.yaml").unlink()
        self.assertIn("agent", self.cli("start", "work-a", "--harness", "spectre",
                                        "--agent", "vexa", ok=False))
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_cli_without_agents_names_the_directory_and_launches_nothing(self):
        # AC 4: one message naming the directory, no launch, no label write.
        os.environ["SR2_HOME"] = str(Path(self.env["SR2_HOME"]) / "absent")
        self.env["SR2_HOME"] = os.environ["SR2_HOME"]  # The installed CLI reads it too.
        before = (self.root / "data.json").read_text()
        directory = str(Path(os.environ["SR2_HOME"]) / "agents")
        self.assertIn(f"spectre: no agents in {directory}",
                      self.cli("start", "work-a", "--harness", "spectre", ok=False))
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertEqual((self.root / "data.json").read_text(), before)

    def test_unknown_owned_terminal_blocks_open_and_retry(self):
        self.cli("start", "work-a", "--harness", "spectre")
        session = sessions.inspect(self.root, "work-a")
        sessions.tmux("set-option", "-p", "-t", session["pane"], "@gmap-ready", "unknown")
        self.assertEqual(self.cli("status", "work-a").strip(), "Unknown")
        self.assertIn("unverifiable", self.cli("open", "work-a", ok=False))
        self.assertIn("uncertain launch", self.cli("start", "work-a", "--harness", "spectre", ok=False))
        self.assertEqual(sessions.inspect(self.root, "work-a")["pane"], session["pane"])

    def test_missing_native_does_not_reserve_terminal(self):
        (self.bin / "sr2-spectre").unlink()
        with patch("gmap.sessions.shutil.which", return_value=None):
            with self.assertRaisesRegex(ValueError, "launch: native harness unavailable"):
                sessions.start(self.root, self.records[0], dict(path=self.root / "a"), "spectre")
        # Hide any real Spectre binary as well; keep Python, bd and tmux available.
        tmux_only = Path(self.temp.name) / "tmux-only"
        tmux_only.mkdir()
        (tmux_only / "tmux").symlink_to(shutil.which("tmux"))
        with patch.dict(self.env, PATH=str(self.bin) + ":" + str(tmux_only) + ":/usr/bin:/bin"):
            self.assertIn("launch: native harness unavailable",
                          self.cli("start", "work-a", "--harness", "spectre", ok=False))
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_sidebar_s_launch_and_keys(self):
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        drive(bar, "a")  # Legacy scenarios exercise the complete work list.
        screen = Screen([ord("s"), 10, ord("q")])
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"):
            bar.run(screen)
        session = sessions.inspect(self.root, "work-b")  # The selected first row: in_progress sorts first.
        self.assertEqual(session["harness"], "spectre")
        self.wait_output(session, "NATIVE")
        output = sessions.tmux("capture-pane", "-p", "-J", "-S", "-", "-t", session["pane"])
        self.assertIn(repr(["--agent", "miranda",
                            "--session-id", "work-b"]), output)
        self.assertIn("s Spectre", " ".join(sidebar.HELP))
        self.assertIn("c / x / s           start Claude / Codex / Spectre", sidebar.KEYS)
