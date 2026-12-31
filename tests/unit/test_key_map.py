"""gmap-75 / AC11: the [keys] action map, its fallbacks and the FR 21 clash.

Pure: load() reads sessions.config_path(), which follows XDG_CONFIG_HOME, so
every case points that at a fresh temp directory holding its own config.toml.
Expected values are spelled out here, never read back from the module."""
import os
import tempfile
import unittest
from pathlib import Path

from gmap import harnesses

# FR 19, spelled out: the actions, their default keys and their order.  The
# map load() returns must equal this with no [keys] table.
DEFAULTS = {
  "down": "j",
  "up": "k",
  "refresh": "r",
  "new": "n",
  "active": "a",
  "hide": "h",
  "quit": "q",
  "help": "?",
  "confirm": "y",
  "create": "+",
  "warmup": "w",
  "view": "v",
  "search": "/",
  "default": "D",
  "restore": "u",
}


class KeyCase(unittest.TestCase):
  """One temp XDG_CONFIG_HOME per test; config() writes this test's file."""

  def setUp(self):
    self._temp = tempfile.TemporaryDirectory(prefix="gmap-keys-")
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

  def warnings_for(self, warnings, action):
    return [line for line in warnings if line.startswith(f"keys: {action}: ")]


class KeyMap(KeyCase):
  """AC11 (rows AC11-r1 .. AC11-r6)."""

  def test_no_keys_table_is_the_default_map(self):
    """AC11-r1: FR 19 - the map is the defaults, in the default order, and
    nothing is remapped."""
    keys, _, warnings = harnesses.load()
    self.assertEqual(keys, DEFAULTS)
    self.assertEqual(list(keys), list(DEFAULTS))
    self.assertEqual(warnings, [])

  def test_remapping_hide_frees_h_for_a_harness(self):
    """AC11-r2: FR 20 - hide moves to H and devin keeps h."""
    self.config(
      '[keys]\nhide = "H"\n'
      '[harness.devin]\nkey = "h"\ncommand = ["devin"]\n'
    )
    keys, registry, warnings = harnesses.load()
    self.assertEqual(warnings, [])
    self.assertEqual(keys["hide"], "H")
    self.assertEqual(list(registry), ["devin"])
    self.assertEqual(registry["devin"]["key"], "h")

  def test_an_unknown_action_warns_once(self):
    """AC11-r3 (FR 20): the action name is unknown, so nothing changes."""
    self.config('[keys]\njump = "z"\n')
    keys, _, warnings = harnesses.load()
    self.assertEqual(keys, DEFAULTS)
    self.assertEqual(len(self.warnings_for(warnings, "jump")), 1)

  def test_a_bad_value_falls_back_to_the_default(self):
    """AC11-r3 (FR 20): a value that is not one printable non-space ASCII
    character keeps the default and warns once."""
    self.config('[keys]\nquit = "QQ"\n')
    keys, _, warnings = harnesses.load()
    self.assertEqual(keys, DEFAULTS)
    self.assertEqual(len(self.warnings_for(warnings, "quit")), 1)

  def test_a_key_already_held_by_another_action_reverts(self):
    """AC11-r4 (FR 20): down stays j, so new reverts to n with a warning."""
    self.config('[keys]\nnew = "j"\n')
    keys, _, warnings = harnesses.load()
    self.assertEqual(keys["new"], "n")
    self.assertEqual(keys["down"], "j")
    self.assertEqual(len(self.warnings_for(warnings, "new")), 1)

  def test_a_remapped_key_needs_its_own_key_back_to_apply(self):
    """AC11-r5 (FR 20, dec-37): `down = "k"` alone reverts down to j; the full
    swap applies with no warning."""
    self.config('[keys]\ndown = "k"\n')
    keys, _, warnings = harnesses.load()
    self.assertEqual(keys["down"], "j")
    self.assertEqual(keys["up"], "k")
    self.assertEqual(len(self.warnings_for(warnings, "down")), 1)

    self.config('[keys]\ndown = "k"\nup = "j"\n')
    keys, _, warnings = harnesses.load()
    self.assertEqual(keys["down"], "k")
    self.assertEqual(keys["up"], "j")
    self.assertEqual(warnings, [])

  def test_restore_default_is_u_and_a_harness_on_u_loses_to_it(self):  # AC1-r2
    """AC1-r2: FR 19/21 - u belongs to restore at its default, so a harness
    asking for u is skipped and the warning names restore."""
    self.config('[harness.devin]\nkey = "u"\ncommand = ["devin"]\n')
    keys, registry, warnings = harnesses.load()
    self.assertEqual(keys, DEFAULTS)
    self.assertEqual(keys["restore"], "u")
    self.assertEqual(list(registry), [])
    self.assertEqual(
      warnings,
      ['keys: restore = "u" takes harness devin\'s key; devin skipped. '
       "Change the default for restore or [harness.devin].key"],
    )

  def test_restore_remap_to_r_frees_u_for_a_harness(self):  # AC3-r2
    """AC3-r2: FR 19-21 - [keys] restore = "R" moves restore off u, so the
    same config allows a harness on u and leaves every other default intact."""
    self.config(
      '[keys]\nrestore = "R"\n'
      '[harness.devin]\nkey = "u"\ncommand = ["devin"]\n'
    )
    keys, registry, warnings = harnesses.load()
    self.assertEqual(warnings, [])
    self.assertEqual(keys, {**DEFAULTS, "restore": "R"})
    self.assertEqual(list(registry), ["devin"])
    self.assertEqual(registry["devin"]["key"], "u")

  def test_a_key_taken_from_a_harness_skips_it_with_the_fr_21_text(self):
    """AC11-r6 (FR 21): quit = "c" moves quit to c and drops Claude, with the
    exact warning."""
    self.config('[keys]\nquit = "c"\n[harness.claude]\n')
    keys, registry, warnings = harnesses.load()
    self.assertEqual(keys["quit"], "c")
    self.assertEqual(list(registry), [])
    self.assertEqual(
      warnings,
      ['keys: quit = "c" takes harness claude\'s key; claude skipped. '
       "Change [keys].quit or [harness.claude].key"],
    )

  def test_a_preset_on_a_key_a_remap_took_is_skipped(self):
    """FR 21 / dec-29: an entry with no `key` field of its own is skipped, not
    kept on the clashed key; the text names `[keys].new`."""
    self.config('[keys]\nnew = "c"\n[harness.devin]\nkey = "c"\ncommand = ["devin"]\n')
    keys, registry, warnings = harnesses.load()
    self.assertEqual(keys["new"], "c")
    self.assertEqual(list(registry), [])
    self.assertEqual(
      warnings,
      ['keys: new = "c" takes harness devin\'s key; devin skipped. '
       "Change [keys].new or [harness.devin].key"],
    )

  def test_the_effective_map_always_binds_every_action(self):
    """FR 20 / dec-28: whatever the config says, each action has exactly one
    key, the keys are unique, and quit stays reachable."""
    self.config(
      '[keys]\nhide = "n"\nnew = "n"\nup = "n"\nquit = "?"\ndown = "y"\n'
    )
    keys, _, _ = harnesses.load()
    self.assertEqual(set(keys), set(DEFAULTS))
    self.assertEqual(len(set(keys.values())), len(DEFAULTS))
    self.assertNotEqual(keys["quit"], keys["help"])
