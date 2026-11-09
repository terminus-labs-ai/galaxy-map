"""gmap-48: the Spectre roster is discovered from $SR2_HOME/agents, not hardcoded.

Covers sessions.spectre_agents/agents_dir/default_agent/native_command and the
chooser's discovery failure mode (AC 1-4)."""
import curses
import os
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import Fixture
from gmap import sessions, sidebar


class Discovery(Fixture):
    def roster(self, *names):
        """Point SR2_HOME at a fresh agents dir: base.yaml plus one named YAML per stem."""
        agents = Path(self.env["SR2_HOME"]) / "agents"
        import shutil
        shutil.rmtree(agents, ignore_errors=True)
        agents.mkdir(parents=True)
        (agents / "base.yaml").write_text("# shared squadron config\nmodels: {}\n")
        for name in names:
            (agents / (name + ".yaml")).write_text(f"agent:\n  name: {name}\n")
        return agents

    def test_resolution_follows_sr2_home_and_defaults_to_home_sr2(self):
        self.assertEqual(sessions.agents_dir(), Path(self.env["SR2_HOME"]) / "agents")
        previous = os.environ.pop("SR2_HOME", None)
        self.addCleanup(lambda: previous is not None and os.environ.update(SR2_HOME=previous))
        self.assertEqual(sessions.agents_dir(), Path.home() / ".sr2" / "agents")

    def test_fixture_roster_is_the_standard_squadron_in_sorted_order(self):
        self.assertEqual(sessions.spectre_agents(), ("edi", "liara", "miranda", "tali", "vexa"))

    def test_discovery_lists_sorted_stems_excluding_base(self):
        # AC 1: alpha.yaml, base.yaml and zeta.yaml yield exactly alpha and zeta.
        self.roster("zeta", "alpha")
        self.assertEqual(sessions.spectre_agents(), ("alpha", "zeta"))

    def test_discovery_reads_fresh_per_call(self):
        self.roster("alpha")
        self.assertEqual(sessions.spectre_agents(), ("alpha",))
        (Path(self.env["SR2_HOME"]) / "agents" / "beta.yaml").write_text(
            "agent:\n  name: beta\n")
        self.assertEqual(sessions.spectre_agents(), ("alpha", "beta"))

    def test_a_file_without_an_agent_name_is_not_an_agent(self):
        agents = self.roster("alpha")
        (agents / "notes.yaml").write_text("just: notes\n")
        (agents / "empty.yaml").write_text("")
        (agents / "broken.yaml").write_text("not: [valid\n")
        (agents / "miranda.md").write_text("personas are not rosters\n")
        self.assertEqual(sessions.spectre_agents(), ("alpha",))

    def test_missing_or_empty_agents_dir_discovers_nothing(self):
        os.environ["SR2_HOME"] = str(Path(self.env["SR2_HOME"]) / "absent")
        self.assertEqual(sessions.spectre_agents(), ())
        os.environ["SR2_HOME"] = str(self.roster())
        self.assertEqual(sessions.spectre_agents(), ())

    def test_default_is_miranda_when_discovered_otherwise_first_sorted(self):
        self.roster("alpha", "miranda", "zeta")
        self.assertEqual(sessions.native_command("spectre", dict(id="w"))[1:3],
                         ["--agent", "miranda"])
        self.roster("zeta", "alpha")
        self.assertEqual(sessions.native_command("spectre", dict(id="w"))[1:3],
                         ["--agent", "alpha"])

    def test_default_name_is_never_launched_when_not_discovered(self):
        # The fallback is data, not a name: with the preferred default moved
        # elsewhere, the first sorted agent launches instead.
        self.roster("zeta", "alpha")
        with patch.dict(os.environ, GMAP_DEFAULT_AGENT="absent-agent"):
            self.assertEqual(sessions.default_agent(sessions.spectre_agents()), "alpha")
            self.assertEqual(sessions.native_command("spectre", dict(id="w"))[1:3],
                             ["--agent", "alpha"])

    def test_native_command_accepts_every_discovered_name_and_rejects_others(self):
        # AC 3: every discovered name launches; undiscovered names raise.
        self.roster("alpha", "zeta")
        for agent in ("alpha", "zeta"):
            self.assertEqual(sessions.native_command("spectre", dict(id="w"), agent),
                             ["sr2-spectre", "--agent", agent, "--session-id", "w"])
        for agent in ("miranda", "unknown", "", "ALPHA"):
            with self.subTest(agent=agent):
                with self.assertRaisesRegex(ValueError, "agent"):
                    sessions.native_command("spectre", dict(id="w"), agent)

    def test_native_command_rejects_agent_outside_spectre(self):
        for harness in ("claude", "codex"):
            with self.subTest(harness=harness):
                with self.assertRaisesRegex(ValueError, "agent"):
                    sessions.native_command(harness, dict(id="w"), "alpha")
        self.assertEqual(sessions.native_command("claude", dict(id="w")), ["claude"])

    def test_empty_roster_native_command_names_the_directory_and_launches_nothing(self):
        # AC 4: no silent default launch; the message names the directory.
        os.environ["SR2_HOME"] = str(Path(self.env["SR2_HOME"]) / "absent")
        directory = str(Path(os.environ["SR2_HOME"]) / "agents")
        with self.assertRaises(ValueError) as caught:
            sessions.native_command("spectre", dict(id="w"))
        self.assertEqual(str(caught.exception), f"spectre: no agents in {directory}")
        # An explicit name against an empty roster is simply unsupported.
        with self.assertRaisesRegex(ValueError, "agent"):
            sessions.native_command("spectre", dict(id="w"), "alpha")


class ChooserDiscovery(Fixture):
    """The chooser's discovery failure mode through the real sidebar loop."""

    def setUp(self):
        super().setUp()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)
        from tests.unit.test_filter_hide import drive
        drive(self.bar, "a")  # Active mode hides the Not started fixture rows.

    def roster(self, *names):
        agents = Path(self.env["SR2_HOME"]) / "agents"
        import shutil
        shutil.rmtree(agents, ignore_errors=True)
        agents.mkdir(parents=True)
        (agents / "base.yaml").write_text("# shared squadron config\nmodels: {}\n")
        for name in names:
            (agents / (name + ".yaml")).write_text(f"agent:\n  name: {name}\n")
        return agents

    def drive(self, *keys):
        from tests.test_sidebar_keys import Screen
        screen = Screen([*keys, ord("q")], height=30)
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"):
            self.bar.run(screen)
        return screen.frames

    def writes(self):
        return [call for call in
                (line.split() for line in (self.root / "reads.log").read_text().splitlines())
                if "--add-label" in call or "create" in call]

    def test_chooser_draws_the_discovered_roster_with_the_default_selected(self):
        # AC 1 and 2: sorted stems, base excluded, <=3 chars uppercase, longer title-case.
        self.roster("zeta", "miranda", "alpha")
        frames = self.drive("s", 27)
        chooser = frames[1]
        self.assertEqual(chooser[0], "Spectre: Choose agent · w Warmup: ON")
        self.assertEqual(chooser[2:5], ["Alpha", "Miranda", "Zeta"])
        self.assertNotIn("Base", chooser)

    def test_empty_agents_dir_draws_one_message_naming_the_directory(self):
        # AC 4: one message naming the directory; Enter launches and writes nothing.
        # (The width-30 screen clips each drawn line; compare against the clip.)
        # A short fixed absent SR2_HOME keeps the message whole whatever TMPDIR is.
        os.environ["SR2_HOME"] = "/nonexistent-gmap-sr2"
        self.assertFalse(Path(os.environ["SR2_HOME"]).exists())
        directory = str(Path(os.environ["SR2_HOME"]) / "agents")
        message = f"spectre: no agents in {directory}"
        before = (self.root / "data.json").read_text()
        frames = self.drive("s", 10, curses.KEY_DOWN, 10)
        chooser = frames[1]
        self.assertEqual(chooser[0], "Spectre: Choose agent · w Warmup: ON")
        self.assertTrue(message.startswith(chooser[2].strip()))
        self.assertIn(directory, chooser[2])  # The drawn line names the directory.
        self.assertEqual(chooser[3], "")
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        self.assertIsNone(sessions.inspect(self.root, "work-b"))
        self.assertEqual(self.writes(), [])
        self.assertEqual((self.root / "data.json").read_text(), before)

    def test_agent_label_rule_needs_no_name_literals(self):
        # AC 2: <=3 characters render uppercase, longer stems title-case.
        self.assertEqual(self.bar.agent_label("edi"), "EDI")
        self.assertEqual(self.bar.agent_label("ab"), "AB")
        self.assertEqual(self.bar.agent_label("miranda"), "Miranda")
        self.assertEqual(self.bar.agent_label("tali-pride"), "Tali-Pride")
