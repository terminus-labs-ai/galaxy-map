"""gmap-77 (AC8): configured activity patterns drive Idle, Question and Running.

Each case builds a registry dict directly (the shape `harnesses.load()` returns)
and passes it to `classify_activity`.  No tmux, no config file: the classification
logic is pure over the screen text and the registry entry.

AC8-r1: configured idle → Idle
AC8-r2: idle + busy veto → Running
AC8-r3: idle + question pattern → Question
AC8-r4: no idle → Running
AC8-r5: preset override replaces idle only, keeps built-in question
AC8-r6: bare presets produce identical results to the built-in signatures
"""
import re
import sys
from pathlib import Path
from unittest import TestCase

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import pin_config_home  # noqa: E402
from gmap import sessions  # noqa: E402

pin_config_home()


def registry_entry(idle=None, question=None, busy=None):
    """A minimal registry entry matching what harnesses.load() produces."""
    return {"idle": idle, "question": question, "busy": busy}


class ConfiguredIdle(TestCase):
    """AC8-r1: a configured idle pattern gives Idle when it matches."""

    def test_idle_match_gives_idle(self):
        reg = {"devin": registry_entry(idle=re.compile(r"^devin> $"))}
        screen = "some output\n\ndevin> \n"
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "idle")

    def test_idle_match_on_bottom_line(self):
        reg = {"devin": registry_entry(idle=re.compile(r"^devin> $"))}
        screen = "output\nmore output\ndevin> "
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "idle")

    def test_no_idle_match_gives_running(self):
        reg = {"devin": registry_entry(idle=re.compile(r"^devin> $"))}
        screen = "devin is working...\nThinking…\n"
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "running")


class BusyVeto(TestCase):
    """AC8-r2: a busy match vetoes Idle even when idle matches."""

    def test_busy_vetoes_idle(self):
        reg = {"devin": registry_entry(
            idle=re.compile(r"^devin> $"),
            busy=re.compile("Thinking"),
        )}
        screen = "Thinking…\ndevin> \n"
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "running")

    def test_busy_absent_idle_still_works(self):
        reg = {"devin": registry_entry(
            idle=re.compile(r"^devin> $"),
            busy=re.compile("Thinking"),
        )}
        screen = "done with the task\n\ndevin> \n"
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "idle")


class QuestionDetection(TestCase):
    """AC8-r3: configured question pattern drives Question detection."""

    def test_short_question_above_prompt_is_question(self):
        reg = {"devin": registry_entry(
            idle=re.compile(r"^devin> $"),
            question=re.compile(r"^devin> "),
        )}
        # The block above the prompt must not start at line 0 (FR 29:
        # "a block running off the top of the screen is not a question").
        screen = "devin --session abc\n\nProceed with the migration?\ndevin> \n"
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "question")

    def test_long_block_above_prompt_is_idle(self):
        reg = {"devin": registry_entry(
            idle=re.compile(r"^devin> $"),
            question=re.compile(r"^devin> "),
        )}
        lines = [f"Step {n}: changed module {n} and its tests." for n in range(1, 6)]
        screen = "devin --session abc\n\n" + "\n".join(lines) + "\nWant me to proceed?\ndevin> \n"
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "idle")

    def test_no_question_mark_above_prompt_is_idle(self):
        reg = {"devin": registry_entry(
            idle=re.compile(r"^devin> $"),
            question=re.compile(r"^devin> "),
        )}
        screen = "devin --session abc\n\nI refactored the parser.\ndevin> \n"
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "idle")


class NoIdleMeansRunning(TestCase):
    """AC8-r4: a harness with no idle pattern stays Running."""

    def test_no_idle_gives_running(self):
        reg = {"devin": registry_entry(idle=None)}
        screen = "anything at all\ndevin> \n"
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "running")

    def test_harness_not_in_registry_gives_running(self):
        reg = {"other": registry_entry(idle=re.compile(r"^other> $"))}
        screen = "anything\ndevin> \n"
        self.assertEqual(sessions.classify_activity("devin", screen, reg), "running")


class PresetOverride(TestCase):
    """AC8-r5: a configured idle replaces the preset's idle but keeps question."""

    def test_override_idle_keeps_builtin_question(self):
        # Simulate [harness.spectre] idle='^S> $': the registry entry has the
        # new idle but the built-in question pattern from the preset.
        builtin_question = sessions.ACTIVITY_SIGNATURES["spectre"]["question"]
        reg = {"spectre": registry_entry(
            idle=re.compile(r"^S> $"),
            question=builtin_question,
        )}
        # The new idle matches
        screen = "some output\nS> \n"
        self.assertEqual(sessions.classify_activity("spectre", screen, reg), "idle")
        # The old idle pattern no longer matches (bare ">" is not "^S> $")
        screen_old = "some output\n> \n"
        self.assertEqual(sessions.classify_activity("spectre", screen_old, reg), "running")

    def test_override_idle_with_question(self):
        # With the overridden idle and a matching question pattern, a question
        # above the new prompt is still detected.
        reg = {"spectre": registry_entry(
            idle=re.compile(r"^S> $"),
            question=re.compile(r"^S> "),
        )}
        screen = "sr2-spectre --agent miranda\n\nShould I proceed?\nS> \n"
        self.assertEqual(sessions.classify_activity("spectre", screen, reg), "question")


class BarePresetsUnchanged(TestCase):
    """AC8-r6: bare preset registry entries produce identical results to
    calling classify_activity without a registry (built-in signatures)."""

    def setUp(self):
        # Build a registry with the bare presets (what harnesses._preset produces)
        from gmap import harnesses
        self.registry = {
            name: harnesses._preset(name)
            for name in ("claude", "codex", "spectre")
        }

    def test_claude_idle_unchanged(self):
        screen = (
            "⏺ I refactored the parser.\n"
            "\n"
            "─────────────────────────────────────\n"
            "❯ \n"
            "─────────────────────────────────────\n"
            "  ⏵⏵ accept edits on (shift+tab to cycle)\n"
        )
        self.assertEqual(
            sessions.classify_activity("claude", screen, self.registry),
            sessions.classify_activity("claude", screen),
        )

    def test_codex_idle_unchanged(self):
        screen = (
            "• Refactored the parser.\n"
            "\n"
            "› Ask Codex to do anything\n"
            "\n"
            "  100% context left · ? for shortcuts\n"
        )
        self.assertEqual(
            sessions.classify_activity("codex", screen, self.registry),
            sessions.classify_activity("codex", screen),
        )

    def test_spectre_idle_unchanged(self):
        screen = "Miranda: done.\n\n> \n"
        self.assertEqual(
            sessions.classify_activity("spectre", screen, self.registry),
            sessions.classify_activity("spectre", screen),
        )

    def test_spectre_question_unchanged(self):
        screen = "Miranda: Should I also update the README?\n\n> \n"
        self.assertEqual(
            sessions.classify_activity("spectre", screen, self.registry),
            sessions.classify_activity("spectre", screen),
        )

    def test_running_unchanged(self):
        screen = "Generating… (3m 22s · 14k tokens)\n"
        for harness in ("claude", "codex", "spectre"):
            with self.subTest(harness=harness):
                self.assertEqual(
                    sessions.classify_activity(harness, screen, self.registry),
                    sessions.classify_activity(harness, screen),
                )
