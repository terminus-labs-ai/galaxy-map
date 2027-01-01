"""gmap-75 / AC1, AC2: the [harness.*] registry, its validation and warnings.

Pure: load() reads sessions.config_path(), which follows XDG_CONFIG_HOME, so
every case points that at a fresh temp directory holding its own config.toml.
Expected values are spelled out here, never read back from the module."""
import os
import tempfile
import unittest
from pathlib import Path

from gmap import harnesses


class ConfigCase(unittest.TestCase):
  """One temp XDG_CONFIG_HOME per test; config() writes this test's file."""

  def setUp(self):
    self._temp = tempfile.TemporaryDirectory(prefix="gmap-harnesses-")
    self.addCleanup(self._temp.cleanup)
    self._prior = os.environ.get("XDG_CONFIG_HOME")
    os.environ["XDG_CONFIG_HOME"] = self._temp.name
    self.addCleanup(
      lambda: os.environ.__setitem__("XDG_CONFIG_HOME", self._prior)
      if self._prior is not None
      else os.environ.pop("XDG_CONFIG_HOME", None)
    )

  def config(self, text):
    directory = Path(self._temp.name) / "gmap"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "config.toml").write_text(text)

  # --- helpers on load()'s own contract, not on harnesses' internals -------

  def names(self, registry):
    """Registry order as load() returned it."""
    return list(registry)

  def warnings_for(self, warnings, name):
    return [line for line in warnings if line.startswith(f"harness: {name}: ")]

  def fields(self, harness):
    return dict(
      name=harness["name"],
      label=harness["label"],
      key=harness["key"],
      command=harness["command"],
      agents=harness["agents"],
    )


# The FR 2 preset facts every case below pins by name.  A preset row whose
# idle/question signatures changed is slice 5's business (FR 3), so those two
# fields are checked against sessions.ACTIVITY_SIGNATURES by identity, and
# only there.
def signature(harness, field):
  from gmap import sessions

  key = "prompt" if field == "idle" else field
  return sessions.ACTIVITY_SIGNATURES[harness["name"]][key]


class RegistryContents(ConfigCase):
  """AC1 (rows AC1-r1 .. AC1-r7)."""

  def test_no_config_file_is_an_empty_registry(self):
    """AC1-r1: FR 1, FR 6 - no file, no harness, no warning.  The key map is
    spelled out here (FR 19) rather than read from the module."""
    keys, registry, warnings = harnesses.load()
    self.assertEqual(
      keys,
      {"down": "j", "up": "k", "refresh": "r", "new": "n", "active": "a",
       "hide": "h", "quit": "q", "help": "?", "confirm": "y", "create": "+",
       "warmup": "w", "view": "v", "search": "/", "default": "D",
       "restore": "u"},
    )
    self.assertEqual((registry, warnings), ({}, []))

  def test_config_without_harness_tables_is_empty(self):
    """AC1-r2: FR 1 - a [scope]-only config offers no harness and warns nothing."""
    self.config('[scope]\nmemory_max = "6G"\n')
    keys, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), [])
    self.assertEqual(warnings, [])
    self.assertEqual(keys, dict(harnesses.ACTIONS))

  def test_bare_preset_tables_are_the_three_presets_in_preset_order(self):
    """AC1-r3: FR 2, FR 7 - the file lists them out of preset order and the
    registry still comes back claude, codex, spectre with the FR 2 fields."""
    self.config("[harness.spectre]\n[harness.codex]\n[harness.claude]\n")
    _, registry, warnings = harnesses.load()
    self.assertEqual(warnings, [])
    self.assertEqual(self.names(registry), ["claude", "codex", "spectre"])
    claude = self.fields(registry["claude"])
    self.assertEqual(
      claude,
      {"name": "claude", "label": "Claude", "key": "c",
       "command": ("claude",), "agents": None},
    )
    codex = self.fields(registry["codex"])
    self.assertEqual(
      codex,
      {"name": "codex", "label": "Codex", "key": "x",
       "command": ("codex",), "agents": None},
    )
    spectre = self.fields(registry["spectre"])
    self.assertEqual(
      spectre,
      {"name": "spectre", "label": "Spectre", "key": "s",
       "command": ("sr2-spectre", "--agent", "{agent}", "--session-id", "{session_id}"),
       "agents": "sr2"},
    )
    for name in ("claude", "codex", "spectre"):
      harness = registry[name]
      self.assertIs(harness["idle"], signature(harness, "idle"))
      self.assertIs(harness["question"], signature(harness, "question"))
      self.assertIsNone(harness["busy"])

  def test_a_new_harness_follows_the_configured_presets(self):
    """AC1-r4: FR 4, FR 7 - devin is last, its label defaults to `Devin` and
    it has no roster."""
    self.config(
      "[harness.claude]\n[harness.codex]\n[harness.spectre]\n"
      '[harness.devin]\nkey = "d"\ncommand = ["devin"]\n'
    )
    _, registry, warnings = harnesses.load()
    self.assertEqual(warnings, [])
    self.assertEqual(self.names(registry), ["claude", "codex", "spectre", "devin"])
    self.assertEqual(
      self.fields(registry["devin"]),
      {"name": "devin", "label": "Devin", "key": "d",
       "command": ("devin",), "agents": None},
    )
    self.assertIsNone(registry["devin"]["idle"])
    self.assertIsNone(registry["devin"]["question"])
    self.assertIsNone(registry["devin"]["busy"])

  def test_only_the_configured_harnesses_are_offered(self):
    """AC1-r5: FR 1, FR 7 - no implicit default."""
    self.config(
      '[harness.devin]\nkey = "d"\ncommand = ["devin"]\n[harness.codex]\n'
    )
    _, registry, warnings = harnesses.load()
    self.assertEqual(warnings, [])
    self.assertEqual(self.names(registry), ["codex", "devin"])

  def test_configured_harnesses_sort_by_name_after_the_presets(self):
    """AC1-r4/r5, FR 7 (dec-20): the file order never decides the registry order."""
    self.config(
      '[harness.zeta]\nkey = "z"\ncommand = ["zeta"]\n'
      '[harness.devin]\nkey = "d"\ncommand = ["devin"]\n'
      "[harness.codex]\n"
    )
    _, registry, warnings = harnesses.load()
    self.assertEqual(warnings, [])
    self.assertEqual(self.names(registry), ["codex", "devin", "zeta"])

  def test_a_preset_override_keeps_every_field_it_does_not_name(self):
    """AC1-r6: FR 3 - naming only command replaces the command and keeps key
    c, label Claude and both signatures."""
    self.config('[harness.claude]\ncommand = ["claude", "--model", "opus"]\n')
    _, registry, warnings = harnesses.load()
    self.assertEqual(warnings, [])
    self.assertEqual(self.names(registry), ["claude"])
    claude = registry["claude"]
    self.assertEqual(claude["command"], ("claude", "--model", "opus"))
    self.assertEqual(claude["key"], "c")
    self.assertEqual(claude["label"], "Claude")
    self.assertIsNone(claude["agents"])
    self.assertIs(claude["idle"], signature(claude, "idle"))
    self.assertIs(claude["question"], signature(claude, "question"))

  def test_a_pattern_override_replaces_only_that_signature(self):
    """FR 3 with FR 18: a configured question replaces the preset's question
    and leaves the waiting-for-input signature in place."""
    self.config('[harness.spectre]\nquestion = "^\\\\$ "\n')
    _, registry, warnings = harnesses.load()
    self.assertEqual(warnings, [])
    spectre = registry["spectre"]
    self.assertEqual(spectre["question"].pattern, "^\\$ ")
    self.assertIs(spectre["idle"], signature(spectre, "idle"))

  def test_an_invalid_preset_override_leaves_the_preset_at_its_builtin_values(self):
    """AC1-r6 read with FR 5a: a field of the wrong type is ignored and the
    preset keeps its built-in command, key and label."""
    self.config('[harness.claude]\ncommand = "claude --model opus"\n')
    _, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), ["claude"])
    claude = registry["claude"]
    self.assertEqual(claude["command"], ("claude",))
    self.assertEqual(claude["key"], "c")
    self.assertEqual(claude["label"], "Claude")
    self.assertEqual(len(self.warnings_for(warnings, "claude")), 1)

  def test_enabled_is_an_unknown_field(self):
    """AC1-r7 / AC1's last clause, FR 3 and FR 5: there is no enabled field,
    so the entry is invalid and warns with one unknown-field message.  For a
    preset, FR 5a keeps the built-in entry: the override is ignored, so Claude
    stays available on c."""
    self.config('[harness.claude]\nenabled = false\n')
    _, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), ["claude"])
    self.assertEqual(registry["claude"]["key"], "c")
    self.assertEqual(len(self.warnings_for(warnings, "claude")), 1)


class InvalidEntries(ConfigCase):
  """AC2 (rows AC2-r1 .. AC2-r11)."""

  DEVIN = '[harness.devin]\nkey = "d"\ncommand = ["devin"]\n'

  def test_a_name_outside_the_name_rule_is_skipped(self):
    """AC2-r1: FR 5 (dec-18).  The name in the warning is the table's own, so
    the operator can find the entry."""
    self.config('[harness.Dev_in]\nkey = "d"\ncommand = ["devin"]\n')
    _, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), [])
    self.assertEqual(len(self.warnings_for(warnings, "Dev_in")), 1)

  def test_command_must_be_a_non_empty_list_of_strings(self):
    """AC2-r2: FR 5 - a string command and an empty command each get their own
    warning, and devin is skipped both times."""
    for text, label in (
      ('[harness.devin]\nkey = "d"\ncommand = "devin"\n', "string"),
      ('[harness.devin]\nkey = "d"\ncommand = []\n', "empty"),
    ):
      with self.subTest(case=label):
        self.config(text)
        _, registry, warnings = harnesses.load()
        self.assertEqual(self.names(registry), [])
        self.assertEqual(len(self.warnings_for(warnings, "devin")), 1)

  def test_key_must_be_one_printable_non_space_ascii_character(self):
    """AC2-r3: FR 5 (dec-19)."""
    for value in ("dd", " ", "é"):
      with self.subTest(key=value):
        self.config(f'[harness.devin]\nkey = "{value}"\ncommand = ["devin"]\n')
        _, registry, warnings = harnesses.load()
        self.assertEqual(self.names(registry), [])
        self.assertEqual(len(self.warnings_for(warnings, "devin")), 1)

  def fr21(self, warnings, name):
    """FR 21's clash text starts `keys:`, so it is not caught by the
    `harness: <name>: ` filter."""
    return [line for line in warnings if f"harness {name}'s key" in line]

  def test_a_key_held_by_an_action_skips_the_harness(self):
    """AC2-r4: FR 5, FR 21 - new sits at its default n, so the text names
    `the default for new`."""
    self.config('[harness.devin]\nkey = "n"\ncommand = ["devin"]\n')
    _, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), [])
    self.assertEqual(len(self.fr21(warnings, "devin")), 1)
    self.assertEqual(len(warnings), 1)
    warning = self.fr21(warnings, "devin")[0]
    self.assertTrue(warning.startswith('keys: new = "n" '), warning)
    self.assertIn("the default for new", warning)
    self.assertIn("devin skipped", warning)

  def test_a_duplicate_key_drops_the_later_entry_in_registry_order(self):
    """AC2-r5: FR 5, FR 7 - claude is preset-ordered, so devin loses."""
    self.config('[harness.claude]\n[harness.devin]\nkey = "c"\ncommand = ["devin"]\n')
    _, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), ["claude"])
    self.assertEqual(registry["claude"]["key"], "c")
    self.assertEqual(warnings, [])

  def test_a_pattern_that_does_not_compile_is_skipped(self):
    """AC2-r6: FR 5."""
    self.config('[harness.devin]\nkey = "d"\ncommand = ["devin"]\nidle = "("\n')
    _, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), [])
    self.assertEqual(len(self.warnings_for(warnings, "devin")), 1)

  def test_the_only_permitted_agents_value_is_sr2(self):
    """AC2-r7: FR 5, dec-17."""
    self.config(
      '[harness.devin]\nkey = "d"\ncommand = ["devin"]\nagents = "foo"\n'
    )
    _, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), [])
    self.assertEqual(len(self.warnings_for(warnings, "devin")), 1)

  def test_command_may_only_hold_the_known_placeholders(self):
    """AC2-r8: FR 5, FR 10."""
    for command in ('["devin", "{cwd}"]', '["devin", "{agent}"]'):
      with self.subTest(command=command):
        self.config(f'[harness.devin]\nkey = "d"\ncommand = {command}\n')
        _, registry, warnings = harnesses.load()
        self.assertEqual(self.names(registry), [])
        self.assertEqual(len(self.warnings_for(warnings, "devin")), 1)

  def test_an_invalid_preset_override_leaves_the_preset_builtin(self):
    """AC2-r9: FR 5a - the exact warning text, and Claude stays on c."""
    self.config('[harness.claude]\nkey = "q"\n')
    _, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), ["claude"])
    self.assertEqual(registry["claude"]["key"], "c")
    self.assertEqual(warnings, ['harness: claude: key "q" is bound to quit; override ignored'])

  def test_one_bad_entry_does_not_stop_the_good_ones(self):
    """AC2-r10: FR 5."""
    self.config(
      self.DEVIN + '[harness.hermes]\nkey = "e"\ncommand = ""\n'
    )
    _, registry, warnings = harnesses.load()
    self.assertEqual(self.names(registry), ["devin"])
    self.assertEqual(len(self.warnings_for(warnings, "hermes")), 1)
    self.assertEqual(self.warnings_for(warnings, "devin"), [])

  def test_an_unparseable_config_raises_valueerror_naming_the_file(self):
    """AC2-r11: FR 6."""
    self.config("[harness.claude\n")
    path = Path(self._temp.name) / "gmap" / "config.toml"
    with self.assertRaises(ValueError) as caught:
      harnesses.load()
    self.assertIn(str(path), str(caught.exception))


class LaunchArgv(ConfigCase):
  """AC11-r7 (FR 10): argv() substitutes over every element.  The record's id
  lives under "id", the key sessions.launch and native_command already read."""

  def spectre(self):
    self.config("[harness.spectre]\n")
    _, registry, _ = harnesses.load()
    return registry["spectre"]

  def devin(self, command='["devin", "--session", "{work_id}"]', agents=None):
    roster = '\nagents = "sr2"\n' if agents else ""
    self.config(f'[harness.devin]\nkey = "d"\ncommand = {command}{roster}\n')
    _, registry, _ = harnesses.load()
    return registry["devin"]

  def test_an_agent_placeholder_without_an_agent_is_an_error(self):
    """FR 10 / FR 9: the roster rules belong to sessions.launch, so argv
    invents no agent and launches nothing partial."""
    harness = self.devin('["sr2-spectre", "--agent", "{agent}"]', agents=True)
    with self.assertRaises(ValueError) as caught:
      harnesses.argv(harness, {"id": "w"}, None)
    self.assertTrue(str(caught.exception).startswith("launch: agent must be supported"))

  def test_spectre_argv_matches_todays_launch_argv(self):
    argv = harnesses.argv(self.spectre(), {"id": "w"}, "edi")
    self.assertEqual(
      argv, ["sr2-spectre", "--agent", "edi", "--session-id", "w"]
    )

  def test_work_id_is_substituted_in_every_element(self):
    argv = harnesses.argv(self.devin(), {"id": "gmap-75"}, None)
    self.assertEqual(argv, ["devin", "--session", "gmap-75"])

  def test_both_placeholders_substitute_in_one_command(self):
    harness = self.devin(
      '["sr2-spectre", "--agent", "{agent}", "--session-id", "{work_id}", "{work_id}.log"]',
      agents=True,
    )
    argv = harnesses.argv(harness, {"id": "w-1"}, "liara")
    self.assertEqual(
      argv, ["sr2-spectre", "--agent", "liara", "--session-id", "w-1", "w-1.log"]
    )
