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
import os
import re
import sys
import tempfile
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


class LoadedRegistry(TestCase):
    """gmap-85: the real harnesses.load() merge drives classification.

    Every case above hand-builds its registry dict; this one writes a config
    file (per-test XDG_CONFIG_HOME, the test_session_scope.py:92 pattern),
    loads it through harnesses.load() and classifies over the LOADED registry.
    A merge that stopped copying ACTIVITY_SIGNATURES into idle/question would
    still pass the hand-built cases but fails here."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gmap-test-")
        self.addCleanup(self.temp.cleanup)
        self.config_dir = Path(self.temp.name) / "config"
        (self.config_dir / "gmap").mkdir(parents=True)
        # Claim XDG_CONFIG_HOME for this test only; restore whatever the
        # package-level pin left (tests may re-pin it between tests).
        prior = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)
        self.addCleanup(lambda: os.environ.pop("XDG_CONFIG_HOME", None) if prior is None
                        else os.environ.__setitem__("XDG_CONFIG_HOME", prior))
        (self.config_dir / "gmap" / "config.toml").write_text(
            "[harness.spectre]\n"
            "idle = '^S> $'\n"
            "\n"
            "[harness.devin]\n"
            'key = "d"\n'
            'command = ["devin"]\n'
            "idle = '^devin> $'\n"
            "busy = 'Thinking'\n"
            "question = '^devin> '\n"
        )

    def test_loaded_registry_merges_signatures_and_classifies(self):
        from gmap import harnesses
        _, registry, warnings = harnesses.load()
        self.assertEqual(warnings, [])
        # spectre: the configured idle replaced the preset's, and the built-in
        # question signature survived the merge (value identity with
        # ACTIVITY_SIGNATURES, not a dropped field).
        self.assertEqual(registry["spectre"]["idle"].pattern, "^S> $")
        self.assertEqual(
            registry["spectre"]["question"].pattern,
            sessions.ACTIVITY_SIGNATURES["spectre"]["question"].pattern)
        self.assertIsNone(registry["spectre"]["busy"])
        # devin: a new harness carries all three configured patterns.
        self.assertEqual(registry["devin"]["idle"].pattern, "^devin> $")
        self.assertEqual(registry["devin"]["question"].pattern, "^devin> ")
        self.assertEqual(registry["devin"]["busy"].pattern, "Thinking")
        # Classification over the LOADED registry, not a hand-built dict.
        # devin: busy vetoes, a short question above its prompt asks, plain
        # prompt output idles.
        self.assertEqual(
            sessions.classify_activity("devin", "Thinking…\ndevin> \n", registry),
            "running")
        self.assertEqual(
            sessions.classify_activity(
                "devin", "devin --session abc\n\nShould I proceed?\ndevin> \n", registry),
            "question")
        self.assertEqual(
            sessions.classify_activity("devin", "done with the task\ndevin> \n", registry),
            "idle")
        # spectre: the built-in question pattern still asks under the
        # configured idle, and the configured idle idles where the built-in
        # one ("^>") no longer matches.
        self.assertEqual(
            sessions.classify_activity(
                "spectre",
                "sr2-spectre --session abc\n\nShall I update the README?\n\n> \nS> \n",
                registry),
            "question")
        self.assertEqual(
            sessions.classify_activity("spectre", "some output\nS> \n", registry),
            "idle")
