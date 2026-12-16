"""gmap-80: Blocked activity for approval/choice dialogs that wait on Diego.

`classify_activity` is pure over captured-pane strings, so the classification
cases need no tmux.  The sidebar cases reuse the row-format suite's sidebar
harness (its patched `gmap.sessions.status` seam hands each row a prepared
session dict).  The paste-guard cases substitute `gmap.sessions.tmux` to
record every tmux call.

Fixtures are layout-written from the herdr detection manifests
(claude.toml / codex.toml, v2026.10.11.1) and documented UI layouts.  No
fixture is a live capture (this container has no claude or codex binary).
Fixtures use neutral homes (/home/user/..., /Users/dev/...); moots gmap-148.
"""
import curses
import sys
import time
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from tests.unit import test_row_format as rows  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402

RED = curses.COLOR_RED
GRAY = sidebar.GRAY

# ---------------------------------------------------------------------------
# Captured-pane fixtures — layout-written from herdr manifests
# (claude.toml / codex.toml, v2026.10.11.1) and documented UI layouts.
# Authored from documented <harness> <dialog> layout; not a live capture.
# Neutral homes only in pane text (gmap-148).
# ---------------------------------------------------------------------------

# r1: fixture_claude_bash_permission
# Authored from documented claude bash-permission layout
# (herdr manifest claude.toml v2026.10.11.1 patterns; not a live capture).
CLAUDE_BASH_PERMISSION = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    "⏺ Bash(cargo test)",
    "  Do you want to proceed?",
    "  ❯ 1. Yes",
    "    2. Yes, and don't ask again for: cargo test",
    "    3. No",
    "  tab to amend · ctrl+e to explain",
    "",
    "──────────────────────────── gmap-80 ──",
    "❯ ",
    "────────────────────────────────────────",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
])

# r2: fixture_claude_generic_permission
# Authored from documented claude generic-permission layout
# (herdr manifest claude.toml v2026.10.11.1 patterns; not a live capture).
CLAUDE_GENERIC_PERMISSION = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    "⏺ WebFetch",
    "  Do you want to proceed?",
    "  ❯ 1. Yes",
    "    2. No",
    "  esc to cancel",
    "",
    "──────────────────────────── gmap-80 ──",
    "❯ ",
    "────────────────────────────────────────",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
])

# r3: fixture_claude_confirm_form
# Authored from documented claude confirm-form layout
# (herdr manifest claude.toml v2026.10.11.1 patterns; not a live capture).
CLAUDE_CONFIRM_FORM = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    "⏺ Plan: refactor the parser module",
    "  1. Update src/gmap/sessions.py",
    "  2. Run tests",
    "",
    "  Enter to confirm · Esc to cancel",
    "",
    "──────────────────────────── gmap-80 ──",
    "❯ ",
    "────────────────────────────────────────",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
])

# r4: fixture_claude_picker (AskUserQuestion)
# Authored from documented claude AskUserQuestion picker layout
# (herdr manifest claude.toml v2026.10.11.1 patterns; not a live capture).
CLAUDE_PICKER = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    "⏺ Which database driver should I use?",
    "  ❯ 1. SQLite",
    "    2. PostgreSQL",
    "    3. MySQL",
    "",
    "  Enter to select · ↑↓ to navigate · Esc to cancel",
    "",
    "──────────────────────────── gmap-80 ──",
    "❯ ",
    "────────────────────────────────────────",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
])

# r5: fixture_claude_mcp_elicitation
# Authored from documented claude MCP elicitation layout
# (herdr manifest claude.toml v2026.10.11.1 patterns; not a live capture).
CLAUDE_MCP_ELICITATION = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    '  MCP server "db-prod" requests your input',
    "  ❯ Accept",
    "    Decline",
    "  Esc to cancel",
    "",
    "──────────────────────────── gmap-80 ──",
    "❯ ",
    "────────────────────────────────────────",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
])

# r6: fixture_codex_trust_directory
# Authored from documented codex trust-directory layout
# (herdr manifest codex.toml v2026.10.11.1 patterns; not a live capture).
CODEX_TRUST_DIRECTORY = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >_ OpenAI Codex (v0.95.0)                      │",
    "╰────────────────────────────────────────────────╯",
    "",
    "  > You are in /home/user/projects/demo",
    "  Do you trust the contents of this directory?",
    "  ❯ 1. Trust and continue",
    "    2. No, don't trust",
    "  press enter to confirm or esc to cancel",
])

# r7: fixture_codex_allow_command
# Authored from documented codex allow-command layout
# (herdr manifest codex.toml v2026.10.11.1 patterns; not a live capture).
CODEX_ALLOW_COMMAND = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >_ OpenAI Codex (v0.95.0)                      │",
    "╰────────────────────────────────────────────────╯",
    "",
    "  Allow command?",
    "  bash: cargo test --release",
    "  ❯ 1. Yes (y)",
    "    2. No (n)",
    "  press enter to confirm or esc to cancel",
])

# r8: fixture_claude_running — no dialog footers
# Authored from documented claude running layout; not a live capture.
CLAUDE_RUNNING = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    "⏺ Running cargo test (12s elapsed)",
    "  test sessions ... ok",
    "  test sidebar ...",
])

# r9: fixture_claude_idle — waiting-for-input footer, empty prompt box
# Authored from documented claude idle layout; not a live capture.
CLAUDE_IDLE = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    "Done. The parser now tokenizes row by row.",
    "",
    "──────────────────────────── gmap-80 ──",
    "❯ ",
    "────────────────────────────────────────",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
])

# r10: fixture_claude_question — short last output block ending in "?"
# Authored from documented claude idle layout; not a live capture.
CLAUDE_QUESTION = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    "⏺ I refactored the parser and the tests pass.",
    "",
    "⏺ Should I also update the README?",
    "",
    "──────────────────────────── gmap-80 ──",
    "❯ ",
    "────────────────────────────────────────",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
])

# r11: fixture_codex_idle
# Authored from documented codex idle layout; not a live capture.
CODEX_IDLE = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >_ OpenAI Codex (v0.95.0)                      │",
    "╰────────────────────────────────────────────────╯",
    "",
    "› Refactor the parser",
    "",
    "• Refactoring the parser module.",
    "",
    "Done. The parser now tokenizes row by row.",
    "",
    "› Ask Codex to do anything",
])

# r12: fixture_spectre_idle
# Authored from documented spectre idle layout; not a live capture.
SPECTRE_IDLE = "\n".join([
    "sr2-spectre --agent miranda --session-id work-a",
    "",
    "Miranda: Task complete. The sidebar renders the new icons.",
    "",
    ">",
])

# r13: fixture_prose_echo — Claude idle pane whose transcript OUTPUT quotes
# dialog phrases in ordinary assistant lines; no dialog structure.
# Authored from documented claude idle layout; not a live capture.
PROSE_ECHO = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    "⏺ I asked the user: do you want to proceed? The",
    "⏺ options were Accept or Decline. I also saw the",
    "⏺ text: allow command? and they said yes.",
    "",
    "──────────────────────────── gmap-80 ──",
    "❯ ",
    "────────────────────────────────────────",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
])

# r15: fixture_claude_bash_permission_with_busy — background-agent activity
# line above the dialog.
# Authored from documented claude bash-permission layout
# (herdr manifest claude.toml v2026.10.11.1 patterns; not a live capture).
CLAUDE_BASH_PERMISSION_BUSY = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v2.1.80                        │",
    "╰──────────────────────────────────────────────╯",
    "",
    "· Waiting for 2 background agents to finish",
    "",
    "⏺ Bash(cargo test)",
    "  Do you want to proceed?",
    "  ❯ 1. Yes",
    "    2. Yes, and don't ask again for: cargo test",
    "    3. No",
    "  tab to amend · ctrl+e to explain",
    "",
    "──────────────────────────── gmap-80 ──",
    "❯ ",
    "────────────────────────────────────────",
    "  ⏵⏵ accept edits on (shift+tab to cycle)",
])


class BlockedClassification(TestCase):
    """r1-r16: classify_activity over captured-pane strings."""

    # r1
    def test_claude_bash_permission_is_blocked(self):
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_BASH_PERMISSION),
            "blocked",
        )

    # r2
    def test_claude_generic_permission_is_blocked(self):
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_GENERIC_PERMISSION),
            "blocked",
        )

    # r3
    def test_claude_confirm_form_is_blocked(self):
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_CONFIRM_FORM),
            "blocked",
        )

    # r4
    def test_claude_picker_is_blocked(self):
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_PICKER),
            "blocked",
        )

    # r5
    def test_claude_mcp_elicitation_is_blocked(self):
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_MCP_ELICITATION),
            "blocked",
        )

    # r6
    def test_codex_trust_directory_is_blocked(self):
        self.assertEqual(
            sessions.classify_activity("codex", CODEX_TRUST_DIRECTORY),
            "blocked",
        )

    # r7
    def test_codex_allow_command_is_blocked(self):
        self.assertEqual(
            sessions.classify_activity("codex", CODEX_ALLOW_COMMAND),
            "blocked",
        )

    # r8
    def test_claude_running_is_not_blocked(self):
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_RUNNING),
            "running",
        )

    # r9
    def test_claude_idle_is_not_blocked(self):
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_IDLE),
            "idle",
        )

    # r10
    def test_claude_question_is_not_blocked(self):
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_QUESTION),
            "question",
        )

    # r11
    def test_codex_idle_is_not_blocked(self):
        self.assertEqual(
            sessions.classify_activity("codex", CODEX_IDLE),
            "idle",
        )

    # r12
    def test_spectre_idle_is_not_blocked(self):
        self.assertEqual(
            sessions.classify_activity("spectre", SPECTRE_IDLE),
            "idle",
        )

    # r13: prose quoting dialog phrases is not a dialog
    def test_prose_echo_is_not_blocked(self):
        self.assertNotEqual(
            sessions.classify_activity("claude", PROSE_ECHO),
            "blocked",
        )
        self.assertEqual(
            sessions.classify_activity("claude", PROSE_ECHO),
            "idle",
        )

    # r14: registry path — blocked check precedes registry idle/busy
    def test_registry_path_is_blocked(self):
        registry = {
            "claude": {
                "idle": sessions.ACTIVITY_SIGNATURES["claude"]["prompt"],
                "question": sessions.ACTIVITY_SIGNATURES["claude"]["question"],
                "busy": None,
            }
        }
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_BASH_PERMISSION, registry),
            "blocked",
        )

    # r15: dialog outranks busy text
    def test_dialog_outranks_busy_text(self):
        self.assertEqual(
            sessions.classify_activity("claude", CLAUDE_BASH_PERMISSION_BUSY),
            "blocked",
        )

    # r16: unknown harness — positive-evidence philosophy unchanged
    def test_unknown_harness_is_running(self):
        self.assertEqual(
            sessions.classify_activity("mystery", CLAUDE_BASH_PERMISSION),
            "running",
        )
        self.assertEqual(
            sessions.classify_activity("devin", CLAUDE_BASH_PERMISSION),
            "running",
        )


class PasteGuardBlocked(TestCase):
    """r17-r19: paste_poll must not paste into a blocked pane."""

    def _seam(self, screen_text):
        """Substitute gmap.sessions.tmux to record calls and return
        `screen_text` for capture-pane."""
        calls = []

        def fake_tmux(*args, input=None):
            calls.append([str(a) for a in args])
            if args and args[0] == "capture-pane":
                return screen_text
            if args and args[0] == "display-message":
                return "0:0"
            return ""

        return calls, fake_tmux

    def _harness(self, name="claude"):
        return {
            "name": name,
            "label": name.capitalize(),
            "key": name[0],
            "command": ["echo"],
            "agents": None,
            "idle": sessions.ACTIVITY_SIGNATURES[name]["prompt"],
            "question": sessions.ACTIVITY_SIGNATURES[name]["question"],
            "busy": None,
            "inject": "paste",
        }

    # r17: blocked pane — zero load-buffer/paste-buffer/send-keys
    def test_blocked_pane_pastes_nothing(self):
        calls, fake = self._seam(CLAUDE_BASH_PERMISSION)
        with patch("gmap.sessions.tmux", side_effect=fake):
            result = sessions.paste_poll(
                "gmap-x-abc", "hello", self._harness(), 10,
                time.monotonic() + 60,
            )
        self.assertIsNone(result, "should keep polling (None)")
        paste_calls = [
            c for c in calls
            if c[0] in ("load-buffer", "paste-buffer", "send-keys")
        ]
        self.assertEqual(paste_calls, [], f"no paste on blocked: {paste_calls}")

    # r18: blocked pane past deadline — timeout warning, zero paste
    def test_blocked_pane_past_deadline_is_timeout(self):
        calls, fake = self._seam(CLAUDE_BASH_PERMISSION)
        with patch("gmap.sessions.tmux", side_effect=fake):
            result = sessions.paste_poll(
                "gmap-x-abc", "hello", self._harness(), 10,
                time.monotonic() - 1,  # already past
            )
        self.assertIsNotNone(result, "timeout warning expected")
        self.assertIn("did not reach idle", result[0])
        paste_calls = [
            c for c in calls
            if c[0] in ("load-buffer", "paste-buffer", "send-keys")
        ]
        self.assertEqual(paste_calls, [], f"no paste on blocked: {paste_calls}")

    # r19: idle pane — one successful paste sequence
    def test_idle_pane_pastes_once(self):
        calls, fake = self._seam(CLAUDE_IDLE)
        with patch("gmap.sessions.tmux", side_effect=fake):
            result = sessions.paste_poll(
                "gmap-x-abc", "hello", self._harness(), 10,
                time.monotonic() + 60,
            )
        self.assertEqual(result, [], "successful paste returns []")
        paste_calls = [
            c for c in calls
            if c[0] in ("load-buffer", "paste-buffer", "send-keys")
        ]
        self.assertEqual(len(paste_calls), 3, f"one paste sequence: {paste_calls}")
        self.assertEqual(paste_calls[0][0], "load-buffer")
        self.assertEqual(paste_calls[1][0], "paste-buffer")
        self.assertEqual(paste_calls[2][0], "send-keys")
        self.assertIn("Enter", paste_calls[2])


class BlockedSidebar(TestCase):
    """r20-r23: sidebar surfaces Blocked distinctly and orders it as Question."""

    setUp = rows.WorkList.setUp
    manifest = rows.WorkList.manifest
    record = rows.WorkList.record
    render = rows.WorkList.render
    fg = rows.WorkList.fg
    plain = rows.WorkList.plain
    parse = rows.WorkList.parse

    def live(self, work_id, title, activity, status="open", updated=None,
             label="project:galaxy-map"):
        record = self.record(work_id, title, status, label, updated,
                             state="Alive")
        if activity:
            self.states[work_id][0]["activity"] = activity
        return record

    def session_cell(self, frames, title):
        frame, y = self.plain(frames, title)
        row = self.parse(frame, y)
        x = row["session"]
        return row["text"][x], self.fg(frame[y][x][1])

    # r20: tier(blocked) == tier(question) == 1; < running (3); < idle (4)
    def test_blocked_tier_equals_question(self):
        def row(activity):
            return dict(
                state="Alive",
                session={"activity": activity},
                record=dict(id="x-1", status="open", labels=["gmap:show"]),
            )
        blocked = row("blocked")
        question = row("question")
        running = row("running")
        idle = row("idle")
        self.assertEqual(sidebar.tier(blocked), 1)
        self.assertEqual(sidebar.tier(question), 1)
        self.assertEqual(sidebar.tier(blocked), sidebar.tier(question))
        self.assertLess(sidebar.tier(blocked), sidebar.tier(running))
        self.assertLess(sidebar.tier(blocked), sidebar.tier(idle))

    # r21: ACTIVITY_ICONS["blocked"] is distinct and red
    def test_blocked_icon_is_distinct_and_red(self):
        glyph, color = sidebar.ACTIVITY_ICONS["blocked"]
        self.assertNotIn(glyph, {"▶", "□", "!", "⧗", "·", "?", "-"})
        self.assertEqual(color, RED)

    # r22: help legend contains Blocked with the ACTIVITY_ICONS glyph;
    # every pre-existing legend token is still present
    def test_help_legend_lists_blocked(self):
        shown = "\n".join(sidebar.KEYS)
        glyph, _ = sidebar.ACTIVITY_ICONS["blocked"]
        self.assertIn(glyph + " Blocked", shown)
        for token, label in (
            ("▶", "Running"), ("□", "Idle"), ("!", "Question"),
            ("■", "Exited"), ("⧗", "Waiting"), ("·", "Not started"),
            ("?", "Unknown"),
        ):
            self.assertIn(token + " " + label, shown)
        # Every line fits the sidebar width
        for line_text in sidebar.KEYS:
            self.assertLessEqual(len(line_text), sidebar.WIDTH - 1, line_text)

    # r23: turn_ended with fresh activity "blocked"
    def test_turn_ended_on_blocked(self):
        row = dict(state="Alive", session={"activity": "running"})
        session = {"activity": "blocked"}
        self.assertTrue(sidebar.turn_ended(row, session, "Alive"))

    # Extra: a blocked row renders its distinct glyph
    def test_blocked_row_renders_distinct_glyph(self):
        records = [
            self.live("galaxy-map-1", "Blocked one", "blocked"),
            self.live("galaxy-map-2", "Running one", "running"),
        ]
        frames = self.render(records)
        cell = self.session_cell(frames, "Blocked one")
        glyph, color = sidebar.ACTIVITY_ICONS["blocked"]
        self.assertEqual(cell, (glyph, color))
