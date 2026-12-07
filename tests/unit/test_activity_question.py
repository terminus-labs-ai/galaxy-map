"""gmap-35 (S4, S5, S6): Question detection, its glyph and the FR 31 order.

`classify_activity` is pure over captured-pane strings, so S4 needs no tmux.
The row cases (S5, S6) reuse the row-format suite's sidebar harness, whose
patched `gmap.sessions.status` seam hands each row a prepared session dict;
the module is imported (not its TestCase) so its tests are not collected twice.
"""
import curses
import sys
from pathlib import Path
from unittest import TestCase

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from tests.unit import test_row_format as rows  # noqa: E402
from gmap import sessions, sidebar  # noqa: E402

RED = curses.COLOR_RED
QUESTION = "Should I also update the README?"

# Real stopped panes per harness (layouts as tuned in gmap-34): the agent's
# output above the input prompt, the prompt, and any footer under it.
LAYOUTS = {
    "claude": dict(
        lead="⏺ ",
        above=["⏺ I refactored the parser and the tests pass.", ""],
        below=["", "──────────────────────────── gmap-35 ──", "❯ ",
               "────────────────────────────────────────",
               "  ⏵⏵ accept edits on (shift+tab to cycle)"]),
    "codex": dict(
        lead="• ",
        above=["› Refactor the parser", "", "• Refactored the parser.", ""],
        below=["", "› Ask Codex to do anything", "",
               "  100% context left · ? for shortcuts"]),
    "spectre": dict(
        lead="Miranda: ",
        above=["sr2-spectre --agent miranda --session-id work-a", "",
               "Miranda: Refactored the parser.", ""],
        below=["", ">"]),
}


def stopped(harness, block):
    """A stopped screen whose last output block is `block` (lines)."""
    layout = LAYOUTS[harness]
    block = [layout["lead"] + block[0]] + list(block[1:])
    return "\n".join(layout["above"] + block + layout["below"]) + "\n"


class QuestionClassification(TestCase):
    """S4: Question only on the strongest signal; every ambiguity is Idle."""

    def classify(self, block):
        return {harness: sessions.classify_activity(harness, stopped(harness, block))
                for harness in LAYOUTS}

    def assert_all(self, block, expected):
        for harness, verdict in sorted(self.classify(block).items()):
            with self.subTest(harness=harness, block=block):
                self.assertEqual(verdict, expected)

    def test_signature_table_has_a_question_entry_per_harness(self):
        for harness in ("claude", "codex", "spectre"):
            with self.subTest(harness=harness):
                self.assertTrue(sessions.ACTIVITY_SIGNATURES[harness].get("question"))

    def test_short_block_ending_in_question_mark_is_question(self):
        self.assert_all([QUESTION], "question")
        self.assert_all(["I can update the README too.", QUESTION], "question")

    def test_no_trailing_question_mark_is_idle(self):
        self.assert_all(["I can also update the README if you want."], "idle")
        self.assert_all(["Should I update it? I will wait here."], "idle")
        self.assert_all(["Update the README next"], "idle")

    def test_long_block_ending_in_question_mark_is_idle(self):
        summary = [f"Step {n}: changed module {n} and its tests." for n in range(1, 6)]
        self.assert_all(summary + ["Want me to proceed?"], "idle")
        self.assert_all(["word " * 60 + "ok?"], "idle")

    def test_code_block_ending_in_question_mark_is_idle(self):
        self.assert_all(["```", "ready?"], "idle")
        self.assert_all(["Try this:", "    if ready?"], "idle")

    def test_only_the_last_block_counts(self):
        layout_block = [QUESTION, "", "Updated the README as well."]
        self.assert_all(layout_block, "idle")

    def test_question_text_without_a_waiting_prompt_stays_running(self):
        for harness in sorted(LAYOUTS):
            with self.subTest(harness=harness):
                screen = "\n".join(LAYOUTS[harness]["above"] + [QUESTION]) + "\n"
                self.assertEqual(sessions.classify_activity(harness, screen), "running")


class QuestionRows(TestCase):
    """S5 and S6 through the rendered sidebar rows."""

    setUp = rows.WorkList.setUp
    manifest = rows.WorkList.manifest
    record = rows.WorkList.record
    render = rows.WorkList.render
    fg = rows.WorkList.fg
    plain = rows.WorkList.plain
    parse = rows.WorkList.parse

    def live(self, work_id, title, activity, status="open", updated=None, label="project:galaxy-map"):
        record = self.record(work_id, title, status, label, updated, state="Alive")
        if activity:
            self.states[work_id][0]["activity"] = activity
        return record

    def session_cell(self, frames, title):
        frame, y = self.plain(frames, title)
        row = self.parse(frame, y)
        x = row["session"]
        return row["text"][x], self.fg(frame[y][x][1])

    # S5
    def test_question_row_renders_red_bang_distinct_from_unknown(self):
        records = [self.live("galaxy-map-1", "Asks Diego", "question"),
                   self.record("galaxy-map-2", "Lost pane", "open", "project:galaxy-map",
                               state=sessions.UNKNOWN, reason="foreign pane")]
        frames = self.render(records)
        question = self.session_cell(frames, "Asks Diego")
        unknown = self.session_cell(frames, "Lost pane")
        self.assertEqual(question, ("!", RED))
        self.assertEqual(unknown, ("?", RED))
        self.assertNotEqual(question[0], unknown[0])

    def test_waiting_row_renders_cyan_hourglass_and_sorts_with_running(self):
        records = [self.live("galaxy-map-3", "Idle one", "idle"),
                   self.live("galaxy-map-2", "Waits on a monitor", "waiting"),
                   self.live("galaxy-map-1", "Runs", "running")]
        frames = self.render(records)
        self.assertEqual(self.session_cell(frames, "Waits on a monitor"), ("⧗", curses.COLOR_CYAN))
        order = [title for title in ("Runs", "Waits on a monitor", "Idle one")
                 for y in range(len(frames[-1])) if title in rows.line(frames[-1], y)]
        lines = [rows.line(frames[-1], y) for y in range(len(frames[-1]))]
        at = {t: next(i for i, l in enumerate(lines) if t in l) for t in order}
        self.assertLess(at["Waits on a monitor"], at["Idle one"])  # Tier 3 with running, above idle.

    def test_keys_panel_legend_lists_question(self):
        shown = "\n".join(sidebar.KEYS)
        self.assertIn("! Question", shown)
        for glyph, label in (("▶", "Running"), ("□", "Idle"), ("■", "Exited"),
                             ("·", "Not started"), ("?", "Unknown")):
            self.assertIn(glyph + " " + label, shown)
        for line_text in sidebar.KEYS:
            self.assertLessEqual(len(line_text), sidebar.WIDTH - 1, line_text)
        frames = self.render([self.live("galaxy-map-1", "Asks Diego", "question")], keys=("?", "q"))
        self.assertTrue(any("! Question" in rows.line(frame, y)
                            for frame in frames for y in range(len(frame))))

    # S6
    def test_rows_sort_in_fr31_order_with_fr8_within_tiers(self):
        records = [
            self.record("galaxy-map-9", "Progress no session", "in_progress", "project:galaxy-map",
                        "2026-10-19T12:00:00Z"),
            self.live("galaxy-map-8", "Idle new", "idle", updated="2026-10-19T11:00:00Z"),
            self.live("galaxy-map-7", "Idle tie b", "idle", updated="2026-10-01T00:00:00Z"),
            self.live("galaxy-map-6", "Idle tie a", "idle", updated="2026-10-01T00:00:00Z"),
            self.live("galaxy-map-5", "Running", "running", updated="2026-10-19T10:00:00Z"),
            self.live("galaxy-map-4", "No activity", None, updated="2026-10-02T00:00:00Z"),
            self.record("galaxy-map-3", "Exited", "open", "project:galaxy-map",
                        "2026-10-19T09:00:00Z", state="Exited"),
            self.record("galaxy-map-2", "Unknown", "open", "project:galaxy-map",
                        "2026-10-03T00:00:00Z", state=sessions.UNKNOWN),
            self.live("galaxy-map-1", "Question old", "question", updated="2026-09-01T00:00:00Z"),
            self.live("galaxy-map-0", "Question missing", "question"),
            self.live("galaxy-map-10", "Question new", "question", updated="2026-10-05T00:00:00Z"),
        ]
        frame = self.render(records, keys=("q",))[0]
        order = sorted((r["title"] for r in records), key=lambda title: rows.find(frame, title))
        self.assertEqual(order, [
            "Question new", "Question old", "Question missing",
            "Exited", "Unknown",
            "Running", "No activity",
            "Idle new", "Idle tie a", "Idle tie b",
            "Progress no session"])
