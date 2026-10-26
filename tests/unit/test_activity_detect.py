"""gmap-34 (S1, S2, S3): Running vs Idle activity for live sessions.

Boundaries substituted: the tracker (fixture `bd`), the native harness (fixture
executable) and tmux (a private socket server cleaned up by the fixture).  The
tmux argv is observed by wrapping subprocess.run, never replaced, so the real
ownership checks run and every capture is counted where the existing suites
count calls.  `classify_activity` is pure over captured-pane strings and needs
no tmux at all.

The harness-specific waiting-for-input patterns are the implementer's tuning
(callable seam allowed, per the bead); this cage proves the model, never a
pattern: each classify case first asserts that the screen's bottom non-blank
line really matches sessions.ACTIVITY_SIGNATURES[harness]["prompt"] (so the
Idle verdict stands on that harness's own signature), then asserts the
classification.
"""
import curses
import json
import os
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit.test_row_format import Screen, line  # noqa: E402
from gmap import mapping, sessions, sidebar  # noqa: E402

GREEN, YELLOW, RED = curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED
GRAY = sidebar.GRAY
PROMPT_KEY = "prompt"  # FR 27: the waiting-for-input entry; gmap-35 adds "question".


def bottom_line(text):
    """The screen's bottom non-blank line."""
    for line_text in reversed(text.splitlines()):
        if line_text.strip():
            return line_text
    return ""


def bottom_line(text):
    """The screen's bottom non-blank line."""
    for line_text in reversed(text.splitlines()):
        if line_text.strip():
            return line_text
    return ""


def matches_signature(harness, text):
    """True when this harness's waiting-for-input signature matches the text.

    A compiled pattern is matched with .search against the whole screen and
    against its bottom non-blank line; a callable seam is called with the text
    and answers truthily.  A signature that crashes on the text simply does not
    match (the FR 28 no-match default)."""
    signature = sessions.ACTIVITY_SIGNATURES[harness][PROMPT_KEY]
    try:
        if callable(signature):
            return bool(signature(text))
        return bool(signature.search(text)) or bool(signature.search(bottom_line(text)))
    except Exception:
        return False


def signature_claims_prompt(harness, prompt):
    """True when the harness signature would call a screen ending in `prompt`
    Idle — i.e. it matches the prompt line and the classifier then says idle."""
    return (matches_signature(harness, prompt)
            and sessions.classify_activity(harness, "output above\n\n" + prompt + "\n")
            == "idle")


# -- captured-pane fixtures ----------------------------------------------------
# Real idle panes end at their input prompt (Codex and Spectre seeds confirmed
# from live panes 2026-10-18; Claude's marker is tuned by the implementer, so
# the Claude cases carry a fixture marker and prove it matches the table).
# The running screens show tool-activity or stream text at the bottom.

IDLE = {
    "codex": "\n".join([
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
    ]),
    "spectre": "\n".join([
        "sr2-spectre --agent miranda --session-id work-a",
        "",
        "Miranda: Task complete. The sidebar renders the new icons.",
        "",
        ">",
    ]),
}

RUNNING = {
    "codex": "\n".join([
        "╭──────────────────────────────────────────────╮",
        "│ >_ OpenAI Codex (v0.95.0)                      │",
        "╰────────────────────────────────────────────────╯",
        "",
        "› Refactor the parser",
        "",
        "• Running bash: pytest tests/unit (12s elapsed)",
    ]),
    "spectre": "\n".join([
        "sr2-spectre --agent miranda --session-id work-a",
        "",
        "Miranda: Running the test suite now.",
        "  test_row_format ... ok",
        "  test_activity_detect ...",
    ]),
}

# The Claude idle fixture is built around the implementer's own marker so the
# cage stays pattern-agnostic: the test proves the table claims the fixture's
# bottom line.  The running fixture keeps a tool line at the bottom, which no
# waiting-for-input signature may claim.
IDLE_MARKER = "› Ask Codex to do anything"  # the confirmed Codex idle prompt
CLAUDE_IDLE = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v1.0.60                         │",
    "╰──────────────────────────────────────────────╯",
    "",
    "╭─ user ─────────────────────────────────────────╮",
    "│ Refactor the parser                            │",
    "╰────────────────────────────────────────────────╯",
    "",
    "Done. The parser now tokenizes row by row.",
    "",
    "╰────────────────────────────────────────────────╯",
])
CLAUDE_RUNNING = "\n".join([
    "╭──────────────────────────────────────────────╮",
    "│ >  Claude Code v1.0.60                         │",
    "╰──────────────────────────────────────────────╯",
    "",
    "[Edit: updating src/gmap/sidebar.py]",
])

# Screens that match no harness signature: an agent's own text, and a pane
# whose prompt-looking line is not one of the table's prompts.
NO_MATCH = {
    "claude": "Traceback (most recent call last):\n  File \"x.py\", line 1\n",
    "codex": "plain working text, no prompt at all\n",
    "spectre": "  waiting on a long tool call ...\n",
}


class PureSignature(TestCase):
    """The pure surface: the signature table and classify_activity over strings."""

    def test_signature_table_shape(self):
        self.assertIsInstance(sessions.ACTIVITY_SIGNATURES, dict)
        for harness in ("claude", "codex", "spectre"):
            with self.subTest(harness=harness):
                self.assertIn(harness, sessions.ACTIVITY_SIGNATURES)
                entry = sessions.ACTIVITY_SIGNATURES[harness]
                self.assertIsInstance(entry, dict)
                self.assertIn(PROMPT_KEY, entry)
                self.assertTrue(entry[PROMPT_KEY])

    def test_classify_is_pure_over_strings(self):
        # No tmux exists in this test process; a pure classifier never touches
        # it and never raises over an ordinary string.
        self.assertEqual(sessions.classify_activity("codex", "anything at all\n"),
                         "running")

    def test_bottom_line_matching_signature_is_idle(self):
        for harness, screen in sorted(IDLE.items()):
            with self.subTest(harness=harness):
                self.assertTrue(matches_signature(harness, screen),
                                "the idle fixture's bottom non-blank line must match "
                                "this harness's waiting-for-input signature")
                self.assertEqual(sessions.classify_activity(harness, screen), "idle")

    def test_bottom_line_not_signature_is_running(self):
        for harness, screen in sorted(RUNNING.items()):
            with self.subTest(harness=harness):
                self.assertFalse(matches_signature(harness, screen),
                                 "the running fixture must not match the signature")
                self.assertEqual(sessions.classify_activity(harness, screen), "running")

    def test_claude_idle_marker_is_in_the_table_and_reads_idle(self):
        self.assertTrue(signature_claims_prompt("claude", bottom_line(CLAUDE_IDLE)),
                        "the claude idle fixture's bottom line must be the table's "
                        "claude waiting-for-input prompt")
        self.assertFalse(matches_signature("claude", CLAUDE_RUNNING),
                         "a tool-activity bottom line must never match")
        self.assertEqual(sessions.classify_activity("claude", CLAUDE_IDLE), "idle")
        self.assertEqual(sessions.classify_activity("claude", CLAUDE_RUNNING), "running")

    def test_no_match_screen_is_running_per_harness(self):
        for harness, screen in sorted(NO_MATCH.items()):
            with self.subTest(harness=harness):
                self.assertFalse(matches_signature(harness, screen))
                self.assertEqual(sessions.classify_activity(harness, screen), "running")

    def test_empty_and_blank_screens_are_running(self):
        for harness in ("claude", "codex", "spectre"):
            for screen in ("", "   ", "\n \n\t\n"):
                with self.subTest(harness=harness, screen=repr(screen)):
                    self.assertEqual(sessions.classify_activity(harness, screen),
                                     "running")

    def test_prompt_mid_screen_is_running_bottom_line_decides(self):
        # The signature applies to the bottom non-blank line: a prompt scrolled
        # above live output is not Idle.
        for harness, screen in sorted(IDLE.items()):
            with self.subTest(harness=harness):
                working = screen + "\nCompiling the answer, one token at a time\n"
                self.assertFalse(matches_signature(harness, working))
                self.assertEqual(sessions.classify_activity(harness, working), "running")

    def test_trailing_blank_lines_are_skipped_to_the_bottom_line(self):
        for harness, screen in sorted(IDLE.items()):
            with self.subTest(harness=harness):
                padded = screen + "\n\n   \n\n"
                self.assertTrue(matches_signature(harness, padded))
                self.assertEqual(sessions.classify_activity(harness, padded), "idle")


class SessionFixture(Fixture):
    """Shared launcher/spy for the tmux-backed classes."""

    def setUp(self):
        super().setUp()
        self.by_id = {r["id"]: r for r in self.records}
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")

    def add_records(self, *ids):
        for work_id in ids:
            self.records.append(dict(id=work_id, title=work_id.title(), status="open",
                                     labels=["gmap:show", "project:a"]))
        self.save()
        self.by_id = {r["id"]: r for r in self.records}

    def folder(self, work_id):
        return mapping.mapped(self.by_id[work_id], mapping.discover(self.root)[0])[0]

    def launch(self, work_id, harness="claude"):
        session = sessions.start(self.root, self.by_id[work_id], self.folder(work_id), harness)
        self.wait_output(session, "NATIVE")
        return session

    def wait_state(self, work_id, state):
        if state == "Exited":
            # Reach Exited deterministically: the fixture native quits on a
            # "quit" line, so send it and wait for the state, as the existing
            # suites do (tests/unit/test_agent_refresh.py kill/wait_exited).
            sessions.tmux("send-keys", "-t", sessions.inspect(self.root, work_id)["pane"],
                          "quit", "Enter")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if sessions.status(self.root, work_id)[1] == state:
                return
            time.sleep(0.03)
        self.fail("session did not reach " + state)

    def unknown(self, work_id):
        session = self.launch(work_id)
        sessions.tmux("set-option", "-p", "-t", session["pane"], "@gmap-ready", "unknown")
        return session

    def spy(self):
        """Observe tmux argv without replacing it."""
        real, calls = subprocess.run, []

        def wrapper(*args, **kwargs):
            command = args[0] if args else kwargs.get("args")
            calls.append([str(part) for part in command])
            return real(*args, **kwargs)

        patcher = patch("subprocess.run", side_effect=wrapper)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    @staticmethod
    def captures_for(calls, pane):
        hits = 0
        for call in calls:
            if "capture-pane" not in call:
                continue
            tail = call[call.index("capture-pane"):]
            if "-t" in tail and tail[tail.index("-t") + 1] == pane:
                hits += 1
        return hits


class VisibleScreen(SessionFixture):
    """sessions.visible_output: one bounded visible-screen capture-pane."""

    def test_visible_output_captures_the_visible_screen_once(self):
        session = self.launch("work-a")
        calls = self.spy()
        screen = sessions.visible_output(session)
        self.assertIn("NATIVE", screen)
        captures = [call for call in calls if "capture-pane" in call]
        self.assertEqual(len(captures), 1, captures)
        capture = captures[0][captures[0].index("capture-pane"):]
        self.assertIn("-p", capture)
        self.assertIn("-t", capture)
        self.assertEqual(capture[capture.index("-t") + 1], session["pane"])
        self.assertNotIn("-S", capture,
                         "visible_output is the visible screen only: no scrollback")

    def test_visible_output_raises_valueerror_on_failure(self):
        with self.assertRaises(ValueError):
            sessions.visible_output(dict(pane="%does-not-exist"))


class StatusEnrichment(SessionFixture):
    """S1: status/status_all set session["activity"] for Alive sessions only,
    from exactly one visible capture per Alive owned session per run."""

    def test_status_sets_activity_for_an_alive_session(self):
        launched = self.launch("work-a")
        session, state, reason = sessions.status(self.root, "work-a")
        self.assertEqual(state, "Alive")
        self.assertEqual(reason, "")
        self.assertEqual(session["name"], launched["name"])
        self.assertIn(session.get("activity"), ("running", "idle"),
                      "an Alive session carries session['activity']")

    def test_status_all_matches_per_row_status_over_the_matrix(self):
        # The two surfaces classify identically (FR 26): the frozen per-row
        # seam keeps agreeing with the batched read, activity included.
        self.add_records("work-d")
        self.launch("work-a")
        self.launch("work-b")
        self.wait_state("work-b", "Exited")
        self.unknown("work-c")
        ids = ["work-a", "work-b", "work-c", "work-d"]
        batched = sessions.status_all(self.root, ids)
        per_row = {wid: sessions.status(self.root, wid) for wid in ids}
        self.assertEqual(batched, per_row)
        self.assertIn(batched["work-a"][0].get("activity"), ("running", "idle"))

    def test_status_all_sets_activity_for_alive_sessions_only(self):
        self.add_records("work-d")
        self.launch("work-a")
        self.launch("work-b")
        self.wait_state("work-b", "Exited")
        self.unknown("work-c")
        results = sessions.status_all(self.root, ["work-a", "work-b", "work-c", "work-d"])
        self.assertEqual({wid: value[1] for wid, value in results.items()},
                         {"work-a": "Alive", "work-b": "Exited",
                          "work-c": sessions.UNKNOWN, "work-d": sessions.NOT_STARTED})
        self.assertIn(results["work-a"][0].get("activity"), ("running", "idle"))
        for work_id in ("work-b", "work-c"):
            self.assertNotIn("activity", results[work_id][0],
                             "a non-Alive session carries no activity")
        self.assertIsNone(results["work-d"][0])

    def test_batched_run_captures_exactly_once_per_alive_owned_pane(self):
        self.add_records("work-d")
        alive_a = self.launch("work-a")
        alive_b = self.launch("work-b")
        self.wait_state("work-b", "Exited")
        unknown = self.unknown("work-c")
        foreign = sessions.tmux("new-session", "-d", "-s", "foreign-pane", "-P", "-F",
                                "#{pane_id}", "sleep", "30")  # no gmap tags at all
        calls = self.spy()
        sessions.status_all(self.root, ["work-a", "work-b", "work-c", "work-d"])
        self.assertEqual(self.captures_for(calls, alive_a["pane"]), 1,
                         "exactly one visible-screen capture per Alive owned session")
        for pane, label in ((alive_b["pane"], "Exited"), (unknown["pane"], "Unknown"),
                            (foreign, "foreign")):
            self.assertEqual(self.captures_for(calls, pane), 0,
                             f"a {label} pane is never captured")

    def test_status_run_captures_exactly_once_for_the_alive_session(self):
        alive = self.launch("work-a")
        other = self.launch("work-b")
        calls = self.spy()
        sessions.status(self.root, "work-a")
        self.assertEqual(self.captures_for(calls, alive["pane"]), 1)
        self.assertEqual(self.captures_for(calls, other["pane"]), 0,
                         "the per-row probe captures only its own session")

    def test_batched_ownership_read_stays_a_single_list_panes(self):
        self.add_records("work-d", "work-e", "work-f", "work-g", "work-h")
        for work_id in ("work-a", "work-b", "work-c"):
            self.launch(work_id)
        ids = ["work-a", "work-b", "work-c", "work-d", "work-e", "work-f",
               "work-g", "work-h"]

        def list_panes_count(work_ids):
            calls = self.spy()
            sessions.status_all(self.root, work_ids)
            return sum(1 for call in calls
                       if "list-panes" in call and "capture-pane" not in call)

        self.assertEqual(list_panes_count(ids[:3]), 1)
        self.assertEqual(list_panes_count(ids), 1,
                         "the batched ownership read stays a single list-panes")

    def test_capture_failure_keeps_the_session_alive_and_running(self):
        self.launch("work-a")
        real = sessions.tmux

        def fail_captures(*args):
            if args and args[0] == "capture-pane":
                raise ValueError("tmux: capture-pane failed")
            return real(*args)

        with patch("gmap.sessions.tmux", side_effect=fail_captures):
            session, state, reason = sessions.status(self.root, "work-a")
        self.assertEqual((state, reason), ("Alive", ""))
        self.assertEqual(session.get("activity"), "running",
                         "a failed capture classifies as Running, never Idle")
        with patch("gmap.sessions.tmux", side_effect=fail_captures):
            batched = sessions.status_all(self.root, ["work-a"])["work-a"]
        self.assertEqual(batched[1], "Alive")
        self.assertEqual(batched[0].get("activity"), "running")

    def test_inspect_stays_capture_free(self):
        self.launch("work-a")
        calls = self.spy()
        sessions.inspect(self.root, "work-a")
        self.assertEqual([call for call in calls if "capture-pane" in call], [],
                         "inspect (the launch/open/close seam) never captures")


class ActivityRows(SessionFixture):
    """S2/S3 through the row surface: the glyph follows (state, activity), the
    active filter and the h refusal follow the unchanged liveness state."""

    def setUp(self):
        super().setUp()
        env = self.enterContext(patch.dict(os.environ))
        env.pop("TMUX_PANE", None)
        self.pairs = {}

    def render(self, keys=("a", "q")):
        """Run the sidebar over the fixture tracker and the real tmux state.

        The leading "a" shows all rows (the active filter is on by default),
        so Not started rows render too; row-state assertions read the rows
        from `bar`, the frames only for glyphs."""
        self.pairs.clear()
        with ExitStack() as stack:
            for target, kwargs in [
                    ("curses.has_colors", dict(return_value=True)),
                    ("curses.start_color", {}), ("curses.use_default_colors", {}),
                    ("curses.init_pair", dict(side_effect=lambda n, fg, bg: self.pairs.__setitem__(n, (fg, bg)))),
                    ("curses.color_pair", dict(side_effect=lambda n: n << 8)),
                    ("curses.pair_number", dict(side_effect=lambda a: (a & curses.A_COLOR) >> 8)),
                    ("curses.can_change_color", dict(return_value=False)),
                    ("curses.mousemask", {}), ("curses.mouseinterval", {}),
                    ("curses.curs_set", {}), ("curses.doupdate", {}),
                    ("gmap.sessions.tmux", dict(return_value=""))]:
                stack.enter_context(patch(target, **kwargs))
            stack.enter_context(patch.object(curses, "COLORS", 256, create=True))
            stack.enter_context(patch.object(curses, "COLOR_PAIRS", 256, create=True))
            bar = sidebar.Sidebar(self.root, self.viewer)
            screen = Screen(list(keys), height=30)
            bar.run(screen)
        self.assertFalse(screen.overflow, "a row wrote past the sidebar width")
        return bar, screen.frames

    def fg(self, attr):
        pair = (attr & curses.A_COLOR) >> 8
        if not pair:
            return -1
        self.assertIn(pair, self.pairs, "colour pair used before init_pair")
        return self.pairs[pair][0]

    def glyph(self, frames, work_id):
        """(glyph, foreground) of the session column of the row showing this ID."""
        for frame in frames:
            for y in range(len(frame)):
                text = line(frame, y)
                if work_id in text:
                    x = next(i for i in range(10, len(text)) if text[i] != " ")
                    return text[x], self.fg(frame[y][x][1])
        self.fail(f"no row for {work_id}")

    # -- S2: glyphs and legend -------------------------------------------------
    def test_alive_running_renders_green_play(self):
        self.launch("work-a")
        bar, frames = self.render()
        row = next(r for r in bar.rows if r["record"]["id"] == "work-a")
        self.assertEqual(row["state"], "Alive")
        self.assertEqual(row["session"].get("activity"), "running",
                         "the fixture pane (echoed text at the bottom) is Running")
        glyph, colour = self.glyph(frames, "work-a")
        self.assertEqual(glyph, "▶")
        self.assertEqual(colour, GREEN)

    def test_alive_idle_renders_yellow_square(self):
        self.launch("work-a", "codex")  # IDLE_MARKER is the Codex prompt
        screen = sessions.output(sessions.inspect(self.root, "work-a"))
        idle_screen = screen + "\n" + IDLE_MARKER + "\n"
        with patch("gmap.sessions.visible_output", return_value=idle_screen):
            bar, frames = self.render()
        row = next(r for r in bar.rows if r["record"]["id"] == "work-a")
        self.assertEqual((row["state"], row["session"].get("activity")),
                         ("Alive", "idle"))
        glyph, colour = self.glyph(frames, "work-a")
        self.assertEqual(glyph, "□")
        self.assertEqual(colour, YELLOW)

    def test_alive_without_activity_still_renders_green_play(self):
        # FR 30: Alive with no activity renders ▶; the row surface must not
        # crash or invent a glyph when a seam returns no activity.
        self.launch("work-a")
        real = sessions.status_all

        def stripped(root, work_ids):
            results = dict(real(root, work_ids))
            session = dict(results["work-a"][0])
            session.pop("activity", None)
            results["work-a"] = (session, "Alive", "")
            return results

        with patch("gmap.sessions.status_all", side_effect=stripped):
            bar, frames = self.render()
        row = next(r for r in bar.rows if r["record"]["id"] == "work-a")
        self.assertEqual(row["state"], "Alive")
        glyph, colour = self.glyph(frames, "work-a")
        self.assertEqual(glyph, "▶")
        self.assertEqual(colour, GREEN)

    def test_keys_panel_legend_lists_running_and_idle(self):
        shown = "\n".join(sidebar.KEYS)
        self.assertIn("▶ Running", shown)
        self.assertIn("□ Idle", shown)
        for glyph, label in (("■", "Exited"), ("·", "Not started"), ("?", "Unknown")):
            self.assertIn(glyph + " " + label, shown)
        self.assertNotIn("▶ Alive", shown,
                         "the Alive legend entry is renamed Running (FR 33)")
        for line_text in sidebar.KEYS:
            self.assertLessEqual(len(line_text), sidebar.WIDTH - 1, line_text)

    # -- S3: non-Alive rows, the filter and the refusal -------------------------
    def test_non_alive_rows_carry_no_activity_and_keep_their_glyphs(self):
        # work-d is Not started; work-c is Unknown (owned name, foreign
        # content); work-b's native is quit so its row renders Exited.  All
        # three keep their FR 3 glyphs and carry no activity (S3).
        self.add_records("work-c", "work-d")
        self.launch("work-b")
        self.wait_state("work-b", "Exited")
        self.unknown("work-c")
        bar, frames = self.render()
        rows = {r["record"]["id"]: r for r in bar.all_rows}
        self.assertEqual(rows["work-b"]["state"], "Exited")
        self.assertEqual(rows["work-c"]["state"], sessions.UNKNOWN)
        self.assertEqual(rows["work-d"]["state"], sessions.NOT_STARTED)
        self.assertNotIn("activity", rows["work-b"]["session"])
        self.assertNotIn("activity", rows["work-c"]["session"])
        self.assertIsNone(rows["work-d"]["session"])
        for work_id, glyph, colour in (("work-b", "■", YELLOW),
                                       ("work-c", "?", RED),
                                       ("work-d", "·", GRAY)):
            drawn, drawn_colour = self.glyph(frames, work_id)
            self.assertEqual(drawn, glyph, work_id)
            self.assertEqual(drawn_colour, colour, work_id)

    def test_active_filter_shows_every_live_row_and_hides_not_started(self):
        self.add_records("work-d")
        # Both panes get the same captured screen ending at the Codex prompt:
        # the Claude row stays Running, the Codex row reads Idle.
        self.launch("work-a")  # Alive Running
        self.launch("work-b", "codex")
        screen = sessions.output(sessions.inspect(self.root, "work-b"))
        with patch("gmap.sessions.visible_output",
                   return_value=screen + "\n" + IDLE_MARKER + "\n"):
            bar, _ = self.render(keys=("q",))  # the default active filter stays on
        rows = {r["record"]["id"]: r for r in bar.all_rows}
        self.assertEqual((rows["work-a"]["state"], rows["work-a"]["session"]["activity"]),
                         ("Alive", "running"))
        self.assertEqual((rows["work-b"]["state"], rows["work-b"]["session"]["activity"]),
                         ("Alive", "idle"))
        self.assertEqual(rows["work-d"]["state"], sessions.NOT_STARTED)
        shown = {r["record"]["id"] for r in bar.rows}
        self.assertIn("work-a", shown, "Running is a live row")
        self.assertIn("work-b", shown, "Idle is a live row")
        self.assertNotIn("work-d", shown, "Not started stays hidden")

    def test_h_refuses_a_live_row_with_no_tracker_write(self):
        self.launch("work-a", "codex")  # IDLE_MARKER is the Codex prompt
        bar, _ = self.render(keys=("q",))
        bar.select(next(i for i, row in enumerate(bar.rows)
                        if row["record"]["id"] == "work-a"))
        (self.root / "reads.log").write_text("")
        screen = sessions.output(sessions.inspect(self.root, "work-a"))
        for activity, screen_text in (("running", None),
                                      ("idle", screen + "\n" + IDLE_MARKER + "\n")):
            with self.subTest(activity=activity):
                if screen_text is None:
                    bar.hide()
                else:
                    # Re-read with a waiting-for-input screen: the row is now
                    # Alive Idle, and the refusal must be unchanged (FR 32).
                    with patch("gmap.sessions.visible_output", return_value=screen_text):
                        bar.reconcile_sessions(bar.selected())
                        self.assertEqual(bar.selected()["session"]["activity"], "idle")
                        bar.hide()
                self.assertTrue(bar.message or bar.error,
                                f"h on a {activity} live row shows a refusal")
                writes = [call for call in
                          (json.loads(entry) for entry in
                           (self.root / "reads.log").read_text().splitlines())
                          if "update" in call]
                self.assertEqual(writes, [], "h on a live row makes no tracker write")
                self.assertEqual(bar.selected()["record"]["id"], "work-a")
