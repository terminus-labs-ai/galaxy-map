"""gmap-91 / AC13: the [warmup] config table and the briefing renderer.

Pure: load() reads sessions.config_path(), which follows XDG_CONFIG_HOME, so
every config case points that at a fresh temp directory holding its own
config.toml (FR 23 pattern).  Expected values are spelled out here, never
read back from the module."""
import os
import tempfile
import unittest
from pathlib import Path

from gmap import warmup

# FR 25, spelled out independently of the module.
DEFAULT = (
  "New gmap session for {bead_id} — status: {bead_status}, assignee: {bead_assignee}.\n"
  "{bead_title}\n"
  "Labels: {bead_labels}\n"
  "Body:\n"
  "{bead_body}\n"
  "Latest notes:\n"
  "{bead_notes}\n"
  "\n"
  "State may be stale — run `bd show {bead_id}` to verify, read the area's source NOW.md, and confirm your plan before acting."
)

CLOSING = (
  "State may be stale — run `bd show gmap-1` to verify, read the area's source NOW.md, and confirm your plan before acting."
)


def full_record():
  return dict(id="gmap-1", title="Fix the thing", status="in_progress",
              assignee="liara", labels=["a", "b"],
              description="Do the thing.", notes="Halfway there.")


def bare_record():
  """No notes and no labels keys at all."""
  return dict(id="gmap-1", title="Fix the thing", status="open",
              assignee="liara", description="Do the thing.")


def marker(bead_id):
  return f"\n[truncated — run `bd show {bead_id}` for the full record]"


class Tokens(unittest.TestCase):
  """AC13-r1, AC13-r3: FR 26 token substitution."""

  def test_all_seven_tokens_substitute_at_their_positions(self):
    """AC13-r1: each token renders its own field in place; labels "a, b"."""
    prompt = ("id={bead_id}|title={bead_title}|status={bead_status}|"
              "assignee={bead_assignee}|labels={bead_labels}|"
              "body={bead_body}|notes={bead_notes}")
    text, warnings = warmup.render(full_record(), {"prompt": prompt})
    self.assertEqual(
      text,
      "id=gmap-1|title=Fix the thing|status=in_progress|assignee=liara|"
      "labels=a, b|body=Do the thing.|notes=Halfway there.",
    )
    self.assertEqual(warnings, [])

  def test_default_template_over_a_full_record(self):
    """AC13-r1: the default template carries every field of a full record."""
    text, warnings = warmup.render(full_record(), {"prompt": DEFAULT})
    lines = text.split("\n")
    self.assertEqual(
      lines[:3],
      ["New gmap session for gmap-1 — status: in_progress, assignee: liara.",
       "Fix the thing",
       "Labels: a, b"],
    )
    self.assertIn("Do the thing.", lines)
    self.assertIn("Halfway there.", lines)
    self.assertEqual(lines[-1], CLOSING)
    self.assertEqual(warnings, [])

  def test_absent_fields_render_empty(self):
    """FR 26: a missing or empty field renders as the empty string."""
    prompt = "[{bead_assignee}][{bead_labels}][{bead_notes}][{bead_body}]"
    text, warnings = warmup.render(dict(id="gmap-1", labels=[], description=""),
                                   {"prompt": prompt})
    self.assertEqual(text, "[][][][]")
    self.assertEqual(warnings, [])

  def test_unknown_token_stays_verbatim_with_one_warning(self):
    """AC13-r3: {bead_foo} is left as written, warned once however often it
    appears, and known tokens beside it still substitute."""
    prompt = "Start {bead_foo} for {bead_id}, again {bead_foo}"
    text, warnings = warmup.render(full_record(), {"prompt": prompt})
    self.assertEqual(text, "Start {bead_foo} for gmap-1, again {bead_foo}")
    self.assertEqual(warnings, ["warmup: unknown token {bead_foo} left as-is"])

  def test_record_values_are_not_scanned_for_tokens(self):
    """FR 26: a value containing token text is inserted raw, not re-filled."""
    record = dict(full_record(), description="literal {bead_id} and {x}")
    text, warnings = warmup.render(record, {"prompt": "{bead_body}"})
    self.assertEqual(text, "literal {bead_id} and {x}")
    self.assertEqual(warnings, [])


class RenderRules(unittest.TestCase):
  """AC13-r2, AC13-r4, AC13-r6, AC13-r7: FR 27 render rules and the cap."""

  def test_record_without_notes_or_labels_drops_their_lines(self):
    """AC13-r2: no Latest notes: and no Labels: line, blank lines collapsed
    to one, nothing leading or trailing."""
    text, warnings = warmup.render(bare_record(), {"prompt": DEFAULT})
    self.assertNotIn("Labels:", text)
    self.assertNotIn("Latest notes:", text)
    self.assertNotIn("\n\n\n", text)
    self.assertIn("Do the thing.\n\n" + CLOSING, text)
    self.assertTrue(text.startswith(
      "New gmap session for gmap-1 — status: open, assignee: liara.\nFix the thing\n"))
    self.assertTrue(text.endswith(CLOSING))
    self.assertEqual(warnings, [])

  def test_blank_lines_collapse_and_result_is_trimmed(self):
    """AC13-r2: leading and trailing whitespace go; runs of blank (or
    whitespace-only) lines become one blank line."""
    prompt = "\n \n  {bead_title}\n\n   \n\n{bead_id}\n\n\n"
    text, _ = warmup.render(full_record(), {"prompt": prompt})
    self.assertEqual(text, "Fix the thing\n\ngmap-1")

  def test_label_with_tokens_drops_only_when_all_render_empty(self):
    """FR 27: a template label line holding only tokens goes when every one
    renders empty; one non-empty token, or other text, keeps it."""
    prompt = ("Owner: {bead_assignee}\nTags: {bead_labels}\n"
              "Both: {bead_labels} {bead_assignee}\nSee: {bead_notes} later")
    text, _ = warmup.render(dict(id="gmap-1", assignee="liara"), {"prompt": prompt})
    self.assertEqual(text, "Owner: liara\nBoth:  liara\nSee:  later")

  def test_bare_label_judged_on_the_next_template_line(self):
    """FR 27: a bare template label (trailing whitespace ignored) goes only
    when the next template line holds a token and all its tokens render
    empty; no token, a non-empty token or an unknown token keeps it."""
    prompt = ("Gone: \n{bead_notes}{bead_labels}\n"
              "Next steps:\nkeep\n"
              "Mixed:\n{bead_notes}{bead_assignee}\n"
              "Odd:\n{bead_notes}{bead_foo}")
    text, warnings = warmup.render(dict(id="gmap-1", assignee="liara"), {"prompt": prompt})
    self.assertEqual(text, "Next steps:\nkeep\nMixed:\nliara\nOdd:\n{bead_foo}")
    self.assertEqual(warnings, ["warmup: unknown token {bead_foo} left as-is"])

  def test_default_template_keeps_all_headers_with_values(self):
    """AC13-r6: with labels, description and notes, Labels: a, b stays, Body:
    is directly followed by the description's first line and Latest notes:
    by the notes' first line."""
    record = dict(full_record(), description="First line.\nSecond line.",
                  notes="Note one.\nNote two.")
    text, warnings = warmup.render(record, {"prompt": DEFAULT})
    self.assertEqual(
      text,
      "New gmap session for gmap-1 — status: in_progress, assignee: liara.\n"
      "Fix the thing\n"
      "Labels: a, b\n"
      "Body:\nFirst line.\nSecond line.\n"
      "Latest notes:\nNote one.\nNote two.\n"
      "\n" + CLOSING,
    )
    self.assertEqual(warnings, [])

  def test_record_text_is_never_filtered(self):
    """AC13-r7: a description Steps: line and a notes Notes: line before a
    blank line appear verbatim."""
    record = dict(full_record(), description="Steps:\n1. one",
                  notes="Notes:\n\nmore")
    text, _ = warmup.render(record, {"prompt": DEFAULT})
    self.assertEqual(
      text,
      "New gmap session for gmap-1 — status: in_progress, assignee: liara.\n"
      "Fix the thing\n"
      "Labels: a, b\n"
      "Body:\nSteps:\n1. one\n"
      "Latest notes:\nNotes:\n\nmore\n"
      "\n" + CLOSING,
    )

  def test_empty_description_drops_body_header(self):
    """FR 27: on the default template an empty description removes Body:
    while Labels: and Latest notes: with values stay; the empty body line
    itself is not a label line, so it remains as one blank line."""
    record = dict(full_record(), description="")
    text, _ = warmup.render(record, {"prompt": DEFAULT})
    self.assertEqual(
      text,
      "New gmap session for gmap-1 — status: in_progress, assignee: liara.\n"
      "Fix the thing\n"
      "Labels: a, b\n"
      "\n"
      "Latest notes:\nHalfway there.\n"
      "\n" + CLOSING,
    )

  def test_long_body_is_cut_to_the_cap_with_the_marker(self):
    """AC13-r4: default template over a 3000-character body: at most 2000
    characters including the trailing marker naming the bead id."""
    record = dict(bare_record(), description="x" * 3000)
    text, warnings = warmup.render(record, {"prompt": DEFAULT})
    self.assertLessEqual(len(text), 2000)
    self.assertTrue(text.endswith(marker("gmap-1")), text[-120:])
    self.assertTrue(text.startswith(
      "New gmap session for gmap-1 — status: open, assignee: liara.\nFix the thing\n"))
    self.assertGreater(text.count("x"), 1800)
    self.assertEqual(warnings, [])

  def test_text_of_exactly_the_cap_is_not_cut(self):
    """FR 27: only a result exceeding 2000 characters is cut."""
    record = dict(bare_record(), description="y" * 2000)
    text, _ = warmup.render(record, {"prompt": "{bead_body}"})
    self.assertEqual(text, "y" * 2000)

  def test_text_one_over_the_cap_is_cut(self):
    """FR 27: 2001 characters is cut to at most 2000 with the marker."""
    record = dict(bare_record(), id="gmap-77", description="y" * 2001)
    text, _ = warmup.render(record, {"prompt": "{bead_body}"})
    self.assertLessEqual(len(text), 2000)
    self.assertTrue(text.endswith(marker("gmap-77")))
    self.assertEqual(text[:-len(marker("gmap-77"))], "y" * (2000 - len(marker("gmap-77"))))


class ConfigCase(unittest.TestCase):
  """One temp XDG_CONFIG_HOME per test; config() writes this test's file."""

  def setUp(self):
    self._temp = tempfile.TemporaryDirectory(prefix="gmap-warmup-")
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


class WarmupConfig(ConfigCase):
  """AC13-r5, AC13-r8: FR 24 [warmup] fields, fallbacks and warnings."""

  def test_default_prompt_is_the_fr25_template(self):
    self.assertEqual(warmup.DEFAULT_PROMPT, DEFAULT)

  def test_no_config_file_gives_defaults(self):
    self.assertEqual(warmup.load(), ({"prompt": DEFAULT, "paste_wait": 30}, []))

  def test_config_without_warmup_table_gives_defaults(self):
    self.config("[harness.claude]\n")
    self.assertEqual(warmup.load(), ({"prompt": DEFAULT, "paste_wait": 30}, []))

  def test_valid_fields_are_used(self):
    self.config('[warmup]\nprompt = "Hi {bead_id}"\npaste_wait = 5\n')
    self.assertEqual(warmup.load(), ({"prompt": "Hi {bead_id}", "paste_wait": 5}, []))

  def test_unknown_field_warns_once_and_is_ignored(self):
    self.config('[warmup]\ncolour = "red"\nprompt = "Hi {bead_id}"\npaste_wait = 7\n')
    settings, warnings = warmup.load()
    self.assertEqual(warnings, ["warmup: unknown field colour"])
    self.assertEqual(settings, {"prompt": "Hi {bead_id}", "paste_wait": 7})

  def test_non_string_prompt_warns_and_uses_default(self):
    self.config("[warmup]\nprompt = 42\n")
    settings, warnings = warmup.load()
    self.assertEqual(warnings, ["warmup: prompt: expected a string; using default"])
    self.assertEqual(settings, {"prompt": DEFAULT, "paste_wait": 30})

  def test_paste_wait_zero_warns_and_falls_back_to_30(self):
    self.config("[warmup]\npaste_wait = 0\n")
    settings, warnings = warmup.load()
    self.assertEqual(warnings, ["warmup: paste_wait: 0 below 1; using 30"])
    self.assertEqual(settings, {"prompt": DEFAULT, "paste_wait": 30})

  def test_string_paste_wait_warns_and_falls_back_to_30(self):
    """AC13-r8: paste_wait = "10" is not an integer."""
    self.config('[warmup]\npaste_wait = "10"\n')
    settings, warnings = warmup.load()
    self.assertEqual(warnings, ["warmup: paste_wait: expected an integer; using 30"])
    self.assertEqual(settings, {"prompt": DEFAULT, "paste_wait": 30})

  def test_boolean_paste_wait_warns_and_falls_back_to_30(self):
    """AC13-r8: paste_wait = true is not an integer, though Python's bool is."""
    self.config("[warmup]\npaste_wait = true\n")
    settings, warnings = warmup.load()
    self.assertEqual(warnings, ["warmup: paste_wait: expected an integer; using 30"])
    self.assertEqual(settings, {"prompt": DEFAULT, "paste_wait": 30})

  def test_non_table_warmup_warns_and_every_default_applies(self):
    """AC13-r8: warmup = 5 is not a table."""
    self.config("warmup = 5\n")
    settings, warnings = warmup.load()
    self.assertEqual(warnings, ["warmup: table: expected a [warmup] table"])
    self.assertEqual(settings, {"prompt": DEFAULT, "paste_wait": 30})

  def test_config_is_read_fresh_each_load(self):
    self.config("[warmup]\npaste_wait = 5\n")
    self.assertEqual(warmup.load()[0]["paste_wait"], 5)
    self.config("[warmup]\npaste_wait = 9\n")
    self.assertEqual(warmup.load()[0]["paste_wait"], 9)

  def test_loaded_settings_drive_render(self):
    self.config('[warmup]\nprompt = "Work {bead_id}: {bead_title}"\n')
    settings, _ = warmup.load()
    text, _ = warmup.render(full_record(), settings)
    self.assertEqual(text, "Work gmap-1: Fix the thing")


if __name__ == "__main__":
  unittest.main()
