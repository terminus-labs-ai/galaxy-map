"""Work-list rows from row data: columns, glyphs, colours, short IDs and priority order.

Boundaries substituted: the tracker read, tmux session state, tmux commands and the
curses terminal (a cell-grid screen with a recorded colour-pair table)."""
import copy
import curses
import os
from contextlib import ExitStack
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch
from gmap import harnesses, mapping, sessions, sidebar

GRAY, GREEN, YELLOW, RED, CYAN = 8, curses.COLOR_GREEN, curses.COLOR_YELLOW, curses.COLOR_RED, curses.COLOR_CYAN
DEFAULT = -1
SESSION_GLYPHS = {"Alive": ("▶", GREEN), "Exited": ("■", YELLOW),
                  sessions.NOT_STARTED: ("·", GRAY), sessions.UNKNOWN: ("?", RED)}
BEAD_GLYPHS = {"open": ("○", DEFAULT), "in_progress": ("◐", CYAN), "blocked": ("●", RED),
               "deferred": ("‖", GRAY), "closed": ("✓", GRAY), "pinned": ("▪", DEFAULT),
               "hooked": ("◇", CYAN), "triage": ("-", GRAY)}


class Screen:
    """Cell-grid curses window; each wait for a key snapshots the drawn frame."""
    def __init__(self, keys, height=24, width=sidebar.WIDTH):
        self.keys, self.height, self.width = list(keys), height, width
        self.frames, self.overflow, self.attr, self.cursor = [], False, 0, (0, 0)
        self.erase()

    def erase(self):
        self.cells = [[(" ", 0)] * self.width for _ in range(self.height)]

    clear = erase

    def getmaxyx(self):
        return self.height, self.width

    def put(self, y, x, text, attr, advance=True):
        if not (0 <= y < self.height and 0 <= x < self.width):
            raise curses.error("write outside window")
        for i, ch in enumerate(text):
            if x + i >= self.width:
                self.overflow = True  # Real curses would wrap onto the next row.
                break
            self.cells[y][x + i] = (ch, attr | self.attr)
        if advance:
            self.cursor = (y, min(x + len(text), self.width - 1))

    def split(self, args, counted):
        """Accept both curses forms: (y, x, text[, n][, attr]) and (text[, n][, attr])."""
        args = list(args)
        y, x = (args.pop(0), args.pop(0)) if len(args) >= (4 if counted else 3) else self.cursor
        text = args.pop(0)
        if isinstance(text, int):
            args = [text & ~curses.A_CHARTEXT | (args[0] if args else 0)]
            text = chr(text & curses.A_CHARTEXT)
        text = str(text)
        if counted:
            text = text[:max(args.pop(0), 0)]
        return y, x, text, args[0] if args else 0

    def addstr(self, *args):
        self.put(*self.split(args, False))

    def addnstr(self, *args):
        self.put(*self.split(args, True))

    def addch(self, *args):
        self.put(*self.split(args, False))

    def insstr(self, *args):
        self.put(*self.split(args, False), advance=False)

    def chgat(self, *args):
        args = list(args)
        y, x = (args.pop(0), args.pop(0)) if len(args) >= 3 else self.cursor
        attr = args.pop()
        count = args[0] if args and args[0] >= 0 else self.width - x
        for i in range(x, min(x + count, self.width)):
            self.cells[y][i] = (self.cells[y][i][0], attr)

    def move(self, y, x):
        self.cursor = (y, x)

    def clrtoeol(self):
        y, x = self.cursor
        self.cells[y][x:] = [(" ", 0)] * (self.width - x)

    def attron(self, attr):
        self.attr |= attr

    def attroff(self, attr):
        self.attr &= ~attr

    def attrset(self, attr):
        self.attr = attr

    def noop(self, *args):
        pass

    refresh = noutrefresh = keypad = nodelay = timeout = bkgd = bkgdset = leaveok = noop

    def get_wch(self):
        if not self.keys:
            raise AssertionError("Scripted screen input exhausted; sidebar did not exit")
        self.frames.append([row[:] for row in self.cells])
        return self.keys.pop(0)

    def getch(self):
        key = self.get_wch()
        return ord(key) if isinstance(key, str) else key


def line(frame, y):
    return "".join(ch for ch, _ in frame[y])


def find(frame, needle):
    rows = [y for y in range(len(frame)) if needle in line(frame, y)]
    if len(rows) != 1:
        raise AssertionError(f"{needle!r} on rows {rows}: " + "\n".join(line(frame, y) for y in range(len(frame))))
    return rows[0]


class WorkList(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gmap-rows-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.manifest("alpha", "label: project:galaxy-map\nname: gmap\n")
        self.manifest("beta", "label: project:llama-router\nname: Llama Router\nid_prefix: llr\n")
        self.manifest("gamma", "label: topic:notes\nname: notes\n")
        self.manifest("delta", "label: project:delta\nname: TenLetters\n")
        self.manifest("eps", "label: project:eps\nname: ElevenChars\n")
        env = self.enterContext(patch.dict(os.environ))
        env.pop("TMUX_PANE", None)
        sr2 = tempfile.TemporaryDirectory(prefix="gmap-sr2-")
        self.addCleanup(sr2.cleanup)
        agents = Path(sr2.name) / "agents"
        agents.mkdir()
        (agents / "base.yaml").write_text("# shared squadron config\nmodels: {}\n")
        (agents / "liara.yaml").write_text("extends: base.yaml\nagent:\n  name: liara\n")
        env["SR2_HOME"] = sr2.name
        self.states, self.pairs = {}, {}

    def manifest(self, folder, text):
        (self.root / folder).mkdir(exist_ok=True)
        (self.root / folder / ".gmap.yaml").write_text(text)

    def record(self, work_id, title, status="open", label=None, updated=None, state=sessions.NOT_STARTED, reason="", labels=()):
        session = None if state == sessions.NOT_STARTED else dict(
            name="$" + work_id, pane="%" + work_id, state=state, pid="1",
            workspace=str(self.root), harness="claude")
        self.states[work_id] = (session, state, reason)
        record = dict(id=work_id, title=title, status=status,
                      labels=["gmap:show"] + ([label] if label else []) + list(labels))
        if updated:
            record["updated_at"] = updated
        return record

    def render(self, records, keys=("j", "q"), colors=256):
        """Run the sidebar over these records; colors=None means no colour support."""
        self.pairs.clear()
        with ExitStack() as stack:
            for target, kwargs in [
                    ("curses.has_colors", dict(return_value=colors is not None)),
                    ("curses.start_color", {}), ("curses.use_default_colors", {}),
                    ("curses.init_pair", dict(side_effect=lambda n, fg, bg: self.pairs.__setitem__(n, (fg, bg)))),
                    ("curses.color_pair", dict(side_effect=lambda n: n << 8)),
                    ("curses.pair_number", dict(side_effect=lambda a: (a & curses.A_COLOR) >> 8)),
                    ("curses.can_change_color", dict(return_value=False)),
                    ("curses.mousemask", {}), ("curses.mouseinterval", {}),
                    ("curses.curs_set", {}), ("curses.doupdate", {}),
                    ("gmap.tracker.selected", dict(return_value=copy.deepcopy(records))),
                    ("gmap.sessions.status", dict(side_effect=lambda root, work_id: self.states[work_id])),
                    ("gmap.sessions.tmux", dict(return_value=""))]:
                stack.enter_context(patch(target, **kwargs))
            stack.enter_context(patch.object(curses, "COLORS", colors or 0, create=True))
            stack.enter_context(patch.object(curses, "COLOR_PAIRS", 256 if colors else 0, create=True))
            self.bar = sidebar.Sidebar(self.root, "%viewer")
            ready = Screen(("a", "q"))
            self.bar.run(ready)  # Legacy row-format assertions need all records visible.
            self.screen = Screen(keys)
            self.bar.run(self.screen)
        self.assertFalse(self.screen.overflow, "a row wrote past the sidebar width")
        return self.screen.frames

    def fg(self, attr):
        pair = (attr & curses.A_COLOR) >> 8
        if not pair:
            return DEFAULT
        self.assertIn(pair, self.pairs, "colour pair used before init_pair")
        return self.pairs[pair][0]

    def plain(self, frames, title):
        """The first frame in which the row titled `title` is not the selected row."""
        for frame in frames:
            y = find(frame, title)
            if not any(attr & curses.A_REVERSE for _, attr in frame[y][line(frame, y).index(title):][:len(title)]):
                return frame, y
        self.fail(f"{title} is selected in every frame")

    def parse(self, frame, y):
        text = line(frame, y)
        def nonspace(start):
            return next(i for i in range(start, len(text)) if text[i] != " ")
        session = nonspace(10)
        bead = nonspace(session + 1)
        start = nonspace(bead + 1)
        end = text.index(" ", start)
        return dict(text=text, topic=text[:10], session=session, bead=bead,
                    id=text[start:end], id_x=start, title=nonspace(end))

    def colours(self, frame, y, start, stop):
        return {(self.fg(attr), bool(attr & curses.A_BOLD), bool(attr & curses.A_DIM))
                for ch, attr in frame[y][start:stop] if ch != " "}

    def mixed_rows(self):
        return [self.record("galaxy-map-123.1", "Strip slug title", "in_progress", "project:galaxy-map",
                            state="Alive"),
                self.record("obsidian-drjs", "Mismatched prefix", "open", "project:galaxy-map",
                            state=sessions.UNKNOWN, reason="foreign pane"),
                self.record("llr-12", "Manifest prefix", "blocked", "project:llama-router"),
                self.record("notes-7", "Topic label keeps", "deferred", "topic:notes"),
                self.record("loose-1", "No folder at all", "open"),
                self.record("delta-2", "Exact ten", "open", "project:delta"),
                self.record("eps-3", "Eleven cells", "open", "project:eps")]

    # R1
    def test_rows_are_flat_and_columns_align_at_sidebar_width(self):
        records = self.mixed_rows()
        frames = self.render(records)
        frame = frames[0]
        titles = [r["title"] for r in records]
        rows = {title: self.parse(frame, find(frame, title)) for title in titles}
        for key in ("session", "bead", "title"):
            self.assertEqual(len({row[key] for row in rows.values()}), 1, (key, rows))
        for row in rows.values():
            self.assertLess(row["bead"], row["id_x"])
            self.assertLess(row["id_x"] + len(row["id"]), row["title"])
        drawn = [y for y in range(1, len(frame) - 2) if line(frame, y).strip()]  # The footer is 2 lines.
        self.assertEqual(sorted(drawn), sorted(find(frame, t) for t in titles),
                         "only record rows may appear: no folder heading rows")
        self.assertEqual(len(drawn), len(records))

    def test_short_id_column_pads_to_longest_visible_id(self):
        def first_row(extra):
            records = [self.record("galaxy-map-1", "First row", "open", "project:galaxy-map"),
                       self.record("galaxy-map-2", "Second row", "open", "project:galaxy-map")] + extra
            frame = self.render(records)[0]
            return self.parse(frame, find(frame, "First row"))
        short = first_row([])
        long = first_row([self.record("obsidian-drjs", "Foreign row", "open", "project:galaxy-map")])
        self.assertEqual((short["id"], long["id"]), ("1", "1"))
        self.assertEqual(long["id_x"], short["id_x"])
        self.assertEqual(long["title"] - short["title"], len("obsidian-drjs") - len("1"))

    def test_title_is_bold_default_and_reason_gray(self):
        frames = self.render([self.record("galaxy-map-5", "Bold title", "open", "project:galaxy-map",
                                          state=sessions.UNKNOWN, reason="foreign pane"),
                              self.record("galaxy-map-6", "Other row", "open", "project:galaxy-map")])
        frame, y = self.plain(frames, "Bold title")
        text = line(frame, y)
        title = text.index("Bold title")
        self.assertEqual(self.colours(frame, y, title, title + len("Bold title")),
                         {(DEFAULT, True, False)})
        reason = text.index("foreign pane")
        self.assertGreater(reason, title)
        self.assertEqual({fg for fg, _, _ in self.colours(frame, y, reason, reason + len("foreign pane"))},
                         {GRAY})

    def test_long_title_drops_reason_then_truncates_with_ellipsis(self):
        long = "A very long title that cannot possibly fit beside the icons here"
        records = [self.record("galaxy-map-9", long, "open", "project:galaxy-map",
                               state=sessions.UNKNOWN, reason="foreign pane"),
                   self.record("galaxy-map-10", "Short", "open", "project:galaxy-map")]
        frame = self.render(records)[0]
        y = find(frame, long[:20])
        text = line(frame, y).rstrip()
        self.assertNotIn("foreign", text)
        self.assertTrue(text.endswith("…"), text)
        self.assertLessEqual(len(text), sidebar.WIDTH)
        self.assertEqual(self.parse(frame, y)["title"], self.parse(frame, find(frame, "Short"))["title"])

    # R2
    def test_topic_column_pads_truncates_and_marks_unfiled(self):
        frames = self.render(self.mixed_rows())
        frame = frames[0]
        # The first two cells hold the priority flag; the topic gets eight.
        expected = {"Strip slug title": "  gmap    ", "Manifest prefix": "  Llama R…",
                    "Topic label keeps": "  notes   ", "No folder at all": "  unfiled ",
                    "Exact ten": "  TenLett…", "Eleven cells": "  ElevenC…"}
        for title, topic in expected.items():
            with self.subTest(title=title):
                self.assertEqual(self.parse(frame, find(frame, title))["topic"], topic)
                plain, y = self.plain(frames, title)
                self.assertEqual({fg for fg, _, _ in self.colours(plain, y, 2, 10)}, {GRAY})

    # R3
    def test_each_session_state_and_bead_status_renders_glyph_and_colour(self):
        records, states = [], list(SESSION_GLYPHS)
        for i, status in enumerate(BEAD_GLYPHS):
            state = states[i % len(states)]
            records.append(self.record(f"galaxy-map-{i + 1}", f"Row {status} {state}", status,
                                       "project:galaxy-map", state=state))
        frames = self.render(records)
        for record in records:
            with self.subTest(title=record["title"]):
                frame, y = self.plain(frames, record["title"])
                row = self.parse(frame, y)
                state = self.states[record["id"]][1]
                for column, (glyph, colour) in (("session", SESSION_GLYPHS[state]),
                                                ("bead", BEAD_GLYPHS[record["status"]])):
                    x = row[column]
                    self.assertEqual(row["text"][x], glyph, column)
                    self.assertEqual(self.fg(frame[y][x][1]), colour, column)

    # R4
    def folders(self):
        folders, warnings = mapping.discover(self.root)
        self.assertEqual(warnings, [])
        return {f["path"].name: f for f in folders}

    def test_short_id_strips_exactly_the_matching_prefix(self):
        folders = self.folders()
        cases = [("galaxy-map-123.1", "alpha", "123.1"),
                 ("galaxy-map-7", "alpha", "7"),
                 ("obsidian-drjs", "alpha", "obsidian-drjs"),
                 ("galaxy-mapx-1", "alpha", "galaxy-mapx-1"),
                 ("galaxy-map", "alpha", "galaxy-map"),
                 ("galaxy-map-", "alpha", "galaxy-map-"),
                 ("llr-12", "beta", "12"),
                 ("llama-router-5", "beta", "llama-router-5"),
                 ("llr-", "beta", "llr-"),
                 ("notes-7", "gamma", "notes-7"),
                 ("topic:notes-7", "gamma", "topic:notes-7")]
        for work_id, folder, expected in cases:
            with self.subTest(work_id=work_id, folder=folder):
                self.assertEqual(sidebar.short_id(work_id, folders[folder]), expected)
        self.assertEqual(sidebar.short_id("galaxy-map-1", None), "galaxy-map-1")

    def test_id_prefix_applies_to_non_project_label(self):
        self.manifest("gamma", "label: topic:notes\nname: notes\nid_prefix: nt\n")
        folder = self.folders()["gamma"]
        self.assertEqual(sidebar.short_id("nt-4", folder), "4")
        self.assertEqual(sidebar.short_id("notes-4", folder), "notes-4")

    def test_invalid_id_prefix_is_a_manifest_warning(self):
        for value in ("7", "[]", "true", "null", '""', '"   "'):
            with self.subTest(value=value):
                self.manifest("beta", f"label: project:llama-router\nid_prefix: {value}\n")
                folders, warnings = mapping.discover(self.root)
                manifest = str(self.root / "beta" / ".gmap.yaml")
                self.assertTrue(any(manifest in w for w in warnings), warnings)
                self.assertNotIn("beta", [f["path"].name for f in folders])
                self.assertIn("alpha", [f["path"].name for f in folders])

    def test_rendered_rows_show_short_ids(self):
        frames = self.render(self.mixed_rows())
        frame = frames[0]
        expected = {"Strip slug title": "123.1", "Mismatched prefix": "obsidian-drjs",
                    "Manifest prefix": "12", "Topic label keeps": "notes-7",
                    "No folder at all": "loose-1", "Exact ten": "2", "Eleven cells": "3"}
        for title, short in expected.items():
            with self.subTest(title=title):
                self.assertEqual(self.parse(frame, find(frame, title))["id"], short)
        plain, y = self.plain(frames, "Manifest prefix")
        x = self.parse(plain, y)["id_x"]
        self.assertEqual({fg for fg, _, _ in self.colours(plain, y, x, x + 2)}, {GRAY})

    # R5
    def gray_cells(self, frames):
        frame, y = self.plain(frames, "Topic label keeps")
        row = self.parse(frame, y)
        cells = [frame[y][x][1] for x in range(10) if row["text"][x] != " "]
        cells += [frame[y][row["session"]][1], frame[y][row["bead"]][1]]  # · Not started, ‖ deferred
        cells += [frame[y][i][1] for i in range(row["id_x"], row["id_x"] + len(row["id"]))]
        return cells

    def test_sixteen_colours_use_colour_eight_for_gray(self):
        for count in (16, 256):
            with self.subTest(colors=count):
                frames = self.render(self.mixed_rows(), colors=count)
                self.assertEqual({self.fg(attr) for attr in self.gray_cells(frames)}, {GRAY})

    def test_eight_colours_use_dim_for_gray(self):
        frames = self.render(self.mixed_rows(), colors=8)
        for attr in self.gray_cells(frames):
            self.assertTrue(attr & curses.A_DIM)
            self.assertNotEqual(self.fg(attr), GRAY)
        self.assertNotIn(GRAY, [fg for fg, _ in self.pairs.values()])
        frame, y = self.plain(frames, "Strip slug title")
        self.assertEqual(self.fg(frame[y][self.parse(frame, y)["session"]][1]), GREEN)

    def test_no_colour_keeps_glyphs_and_uses_no_colour_pair(self):
        records = [self.record(f"galaxy-map-{i + 1}", f"Mono {status}", status, "project:galaxy-map",
                               state=list(SESSION_GLYPHS)[i % 4])
                   for i, status in enumerate(BEAD_GLYPHS)]
        frames = self.render(records, keys=("j", "?", "q"), colors=None)
        self.assertEqual(self.pairs, {})
        for frame in frames:
            self.assertFalse(any(attr & curses.A_COLOR for row in frame for _, attr in row))
        frame = frames[0]
        for record in records:
            row = self.parse(frame, find(frame, record["title"]))
            state = self.states[record["id"]][1]
            self.assertEqual(row["text"][row["session"]], SESSION_GLYPHS[state][0])
            self.assertEqual(row["text"][row["bead"]], BEAD_GLYPHS[record["status"]][0])
        plain, y = self.plain(frames, "Mono open")
        title = line(plain, y).index("Mono open")
        self.assertTrue(all(attr & curses.A_BOLD for _, attr in plain[y][title:title + 9]))
        self.assertTrue(all(attr & curses.A_DIM for ch, attr in plain[y][:10] if ch != " "))

    def test_selected_row_keeps_reverse_video(self):
        records = self.mixed_rows()
        frames = self.render(records)
        first = min((r["title"] for r in records), key=lambda title: find(frames[0], title))
        y = find(frames[0], first)
        x = line(frames[0], y).index(first)
        self.assertTrue(all(attr & curses.A_REVERSE for _, attr in frames[0][y][x:x + len(first)]))
        self.assertFalse(any(attr & curses.A_REVERSE for _, attr in frames[1][y][x:x + len(first)]))

    def key_and_label(self, frame, y, key, label):
        text = line(frame, y)
        x = text.index(label)
        k = text.rindex(key, 0, x)
        self.assertEqual(text[k + len(key):x].strip(), "", (key, label, text))
        self.assertTrue(all(self.fg(attr) == GREEN for _, attr in frame[y][k:k + len(key)]), (key, text))
        for _, attr in frame[y][x:x + len(label)]:
            self.assertEqual(self.fg(attr), DEFAULT, (label, text))
            self.assertFalse(attr & curses.A_BOLD, (label, text))

    def test_footer_and_keys_panel_shortcuts_are_green_labels_default(self):
        frames = self.render(self.mixed_rows(), keys=("?", "q"))
        footers = [("work", frames[0], (("Enter", "Select"), ("n", "Open"), ("v", "Details"),
                                        ("?", "Keys"), ("q", "Quit"))),
                   ("work harnesses", frames[0], (("c", "Claude"), ("x", "Codex"), ("s", "Spectre"))),
                   ("topic picker", self.render(self.mixed_rows(), keys=("n", "q"))[1],
                    (("Enter", "Choose"), ("Esc", "Cancel"), ("q", "Quit"))),
                   ("agent chooser", self.render(self.mixed_rows(), keys=("s", "q"))[1],
                    (("Enter", "Launch"), ("Esc", "Back"), ("q", "Quit")))]
        for name, footer, pairs in footers:
            y = len(footer) - 1 if name == "work harnesses" else find(footer, "Quit")
            for key, label in pairs:
                with self.subTest(footer=name, key=key):
                    self.key_and_label(footer, y, key, label)
        panel = frames[1]
        for key, label in (("Enter", "focus its terminal"), ("n", "pick topic"), ("r", "refresh"),
                           ("q", "quit sidebar")):
            with self.subTest(panel=key):
                self.key_and_label(panel, find(panel, label), key, label)

    # O1
    def row(self, status, state, updated=None, activity=None):
        record = self.record("galaxy-map-1", "T", status, "project:galaxy-map", updated, state)
        session, state, reason = self.states[record["id"]]
        if activity:
            session["activity"] = activity
        return dict(record=record, folder=None, reason=reason, session=session, state=state)

    def test_tier_classes_and_order(self):
        # FR 31: Question, Unknown/Exited, Running (or no activity), Idle, then
        # the bead tiers.
        tiers = [[("open", "Alive", "question"), ("closed", "Alive", "question")],
                 [("open", sessions.UNKNOWN, None), ("open", "Exited", None),
                  ("closed", "Exited", None), ("in_progress", sessions.UNKNOWN, None)],
                 [("open", "Alive", "running"), ("closed", "Alive", None),
                  ("in_progress", "Alive", "running")],
                 [("open", "Alive", "idle"), ("in_progress", "Alive", "idle")],
                 [("in_progress", sessions.NOT_STARTED, None), ("hooked", sessions.NOT_STARTED, None)],
                 [(status, sessions.NOT_STARTED, None) for status in
                  ("open", "blocked", "deferred", "pinned", "triage")],
                 [("closed", sessions.NOT_STARTED, None)]]
        values = []
        for members in tiers:
            found = {sidebar.tier(self.row(status, state, activity=activity))
                     for status, state, activity in members}
            self.assertEqual(len(found), 1, members)
            values.append(found.pop())
        self.assertEqual(values, sorted(values))
        self.assertEqual(len(set(values)), 7)

    def test_rows_sort_by_tier_then_updated_then_id_across_topics(self):
        records = [
            self.record("galaxy-map-8", "Closed newest", "closed", "project:galaxy-map", "2026-10-08T09:00:00Z"),
            self.record("loose-6", "Open missing", "open"),
            self.record("galaxy-map-7", "Deferred older", "deferred", "project:galaxy-map", "2026-08-01T00:00:00Z"),
            self.record("notes-5", "Blocked newer", "blocked", "topic:notes", "2026-10-07T00:00:00Z"),
            self.record("llr-3", "Alive missing", "open", "project:llama-router", state="Alive"),
            self.record("llr-4", "Hooked tie", "hooked", "project:llama-router", "2026-09-01T00:00:00Z"),
            self.record("galaxy-map-4", "Progress tie", "in_progress", "project:galaxy-map", "2026-09-01T00:00:00Z"),
            self.record("galaxy-map-1", "Exited old", "open", "project:galaxy-map", "2026-10-01T10:00:00Z",
                        state="Exited"),
            self.record("galaxy-map-2", "Unknown new", "open", "project:galaxy-map", "2026-10-05T10:00:00Z",
                        state=sessions.UNKNOWN)]
        frame = self.render(records, keys=("q",))[0]
        # Closed work without a session is omitted even in all mode.
        self.assertFalse(any("Closed newest" in line(frame, y) for y in range(len(frame))))
        order = sorted((r["title"] for r in records[1:]), key=lambda title: find(frame, title))
        self.assertEqual(order, ["Unknown new", "Exited old", "Alive missing", "Progress tie", "Hooked tie",
                                 "Blocked newer", "Deferred older", "Open missing"])
        self.assertEqual(self.bar.selected()["record"]["id"], "galaxy-map-2")


    def test_fractional_updated_at_sorts_after_whole_second_chronologically(self):
        records = [
            self.record("galaxy-map-a", "Whole second", label="project:galaxy-map",
                        updated="2026-10-09T15:00:00Z"),
            self.record("llr-z", "Fraction newer", label="project:llama-router",
                        updated="2026-10-09T15:00:00.900Z"),
            self.record("loose-0", "Missing timestamp")]
        frame = self.render(records, keys=("q",))[0]
        order = sorted((r["title"] for r in records), key=lambda title: find(frame, title))
        self.assertEqual(order, ["Fraction newer", "Whole second", "Missing timestamp"])

    def sort_row(self, work_id, status, state, updated=None, activity=None, labels=()):
        """row() with a caller-chosen record ID and extra labels, for ordering tests."""
        record = self.record(work_id, "T", status, "project:galaxy-map", updated, state, labels=labels)
        session, state, reason = self.states[work_id]
        if activity:
            session["activity"] = activity
        return dict(record=record, folder=None, reason=reason, session=session, state=state)

    def order(self, rows):
        return [r["record"]["id"] for r in sorted(rows, key=sidebar.work_key)]

    # K1-r1, K1-r2: a pinned row sorts above its live tier's unpinned rows.
    def test_pinned_row_leads_each_live_tier(self):
        rows = [self.sort_row("pin", "open", "Alive", "2026-10-01T00:00:00Z",
                              activity="idle", labels=["gmap:pinned"]),
                self.sort_row("new", "open", "Alive", "2026-10-09T00:00:00Z", activity="idle"),
                self.sort_row("mid", "open", "Alive", "2026-10-08T00:00:00Z", activity="idle")]
        self.assertEqual(self.order(rows), ["pin", "new", "mid"])
        for state, activity in (("Alive", "question"), ("Exited", None),
                                (sessions.UNKNOWN, None), ("Alive", "running")):
            with self.subTest(state=state, activity=activity):
                rows = [self.sort_row("pin", "open", state, "2026-10-01T00:00:00Z",
                                      activity=activity, labels=["gmap:pinned"]),
                        self.sort_row("new", "open", state, "2026-10-09T00:00:00Z",
                                      activity=activity)]
                self.assertEqual(self.order(rows), ["pin", "new"])

    # DRY-1: sidebar's pinned check follows harnesses.DISPATCH_SLOT_LABEL.
    def test_pinned_check_follows_dispatch_slot_label_constant(self):
        with patch.object(harnesses, "DISPATCH_SLOT_LABEL", "sentinel-label"):
            rows = [self.sort_row("plain", "open", sessions.NOT_STARTED, "2026-10-09T00:00:00Z"),
                    self.sort_row("sentinel", "open", sessions.NOT_STARTED, "2026-10-01T00:00:00Z",
                                  labels=["sentinel-label"])]
            self.assertEqual(self.order(rows), ["sentinel", "plain"])

    # K1-r3: no pinned row leaves its live tier.
    def test_pinned_row_stays_inside_its_live_tier(self):
        rows = [self.sort_row("pin-idle", "open", "Alive", "2026-10-09T00:00:00Z",
                              activity="idle", labels=["gmap:pinned"]),
                self.sort_row("question", "open", "Alive", "2026-10-01T00:00:00Z",
                              activity="question")]
        self.assertEqual(self.order(rows), ["question", "pin-idle"])
        for state in ("Exited", sessions.UNKNOWN):
            with self.subTest(state=state):
                rows = [self.sort_row("pin-run", "open", "Alive", "2026-10-09T00:00:00Z",
                                      activity="running", labels=["gmap:pinned"]),
                        self.sort_row("unpinned", "open", state, "2026-10-01T00:00:00Z")]
                self.assertEqual(self.order(rows), ["unpinned", "pin-run"])

    # K2-r1: a pinned no-session row leads every unpinned no-session row.
    def test_pinned_no_session_row_leads_unpinned_no_session_rows(self):
        rows = [self.sort_row("pin", "open", sessions.NOT_STARTED, "2026-10-01T00:00:00Z",
                              labels=["gmap:pinned"]),
                self.sort_row("a-prog", "in_progress", sessions.NOT_STARTED, "2026-10-09T00:00:00Z"),
                self.sort_row("b-hook", "hooked", sessions.NOT_STARTED, "2026-10-09T00:00:00Z"),
                self.sort_row("c-open", "open", sessions.NOT_STARTED, "2026-10-09T00:00:00Z")]
        self.assertEqual(self.order(rows), ["pin", "a-prog", "b-hook", "c-open"])

    # K2-r2: a pinned no-session row sorts directly below every live row.
    def test_pinned_no_session_row_sorts_below_every_live_row(self):
        rows = [self.sort_row("pin", "open", sessions.NOT_STARTED, "2026-10-09T00:00:00Z",
                              labels=["gmap:pinned"]),
                self.sort_row("idle", "open", "Alive", "2026-01-01T00:00:00Z", activity="idle"),
                self.sort_row("exited", "open", "Exited", "2026-01-01T00:00:00Z")]
        self.assertEqual(self.order(rows), ["exited", "idle", "pin"])

    # K2-r3: a pinned closed row keys below every non-closed row and leads the closed rows.
    def test_pinned_closed_row_leads_unpinned_closed_rows(self):
        rows = [self.sort_row("pin-closed", "closed", sessions.NOT_STARTED, "2026-10-09T00:00:00Z",
                              labels=["gmap:pinned"]),
                self.sort_row("closed", "closed", sessions.NOT_STARTED, "2026-10-10T00:00:00Z"),
                self.sort_row("open", "open", sessions.NOT_STARTED, "2026-01-01T00:00:00Z")]
        self.assertEqual(self.order(rows), ["open", "pin-closed", "closed"])

    # K2-r4: the a view renders live rows, then pinned no-session rows, then the rest.
    def test_pinned_row_renders_between_live_and_unpinned_no_session_rows(self):
        records = [self.record("galaxy-map-30", "Live row", "open", "project:galaxy-map",
                               "2026-01-01T00:00:00Z", state="Alive"),
                   self.record("galaxy-map-31", "Pinned waiting", "open", "project:galaxy-map",
                               "2026-10-01T00:00:00Z", labels=["gmap:pinned"]),
                   self.record("galaxy-map-32", "Progress newer", "in_progress", "project:galaxy-map",
                               "2026-10-09T00:00:00Z")]
        frame = self.render(records, keys=("q",))[0]
        self.assertLess(find(frame, "Live row"), find(frame, "Pinned waiting"))
        self.assertLess(find(frame, "Pinned waiting"), find(frame, "Progress newer"))

    # K3-r1: pinned rows in one position keep updated_at descending, then full ID, missing last.
    def test_pinned_rows_keep_updated_then_id_order_within_a_position(self):
        rows = [self.sort_row("run-old", "open", "Alive", "2026-10-01T00:00:00Z",
                              activity="running", labels=["gmap:pinned"]),
                self.sort_row("run-new", "open", "Alive", "2026-10-09T00:00:00Z",
                              activity="running", labels=["gmap:pinned"]),
                self.sort_row("x-b", "open", sessions.NOT_STARTED, "2026-10-09T00:00:00Z",
                              labels=["gmap:pinned"]),
                self.sort_row("x-a", "open", sessions.NOT_STARTED, "2026-10-09T00:00:00Z",
                              labels=["gmap:pinned"]),
                self.sort_row("x-c", "open", sessions.NOT_STARTED, labels=["gmap:pinned"])]
        self.assertEqual(self.order(rows), ["run-new", "run-old", "x-a", "x-b", "x-c"])

    # K3-r2: pinned no-session rows share one position whatever their status.
    def test_pinned_no_session_rows_share_one_position_regardless_of_status(self):
        rows = [self.sort_row("prog", "in_progress", sessions.NOT_STARTED, "2026-10-01T00:00:00Z",
                              labels=["gmap:pinned"]),
                self.sort_row("open", "open", sessions.NOT_STARTED, "2026-10-09T00:00:00Z",
                              labels=["gmap:pinned"])]
        self.assertEqual(self.order(rows), ["open", "prog"])

    def test_equivalent_timestamp_offsets_tie_break_by_full_id(self):
        for equivalent in ("2026-10-09T17:00:00+02:00", "2026-10-09T08:00:00-07:00"):
            for offset_id, utc_id in (("galaxy-map-a", "llr-z"), ("loose-z", "llr-a")):
                with self.subTest(updated_at=equivalent, offset_id=offset_id):
                    records = [
                        self.record(utc_id, "UTC representation", label="project:llama-router",
                                    updated="2026-10-09T15:00:00Z"),
                        self.record(offset_id, "Offset representation", label="project:galaxy-map",
                                    updated=equivalent)]
                    frame = self.render(records, keys=("q",))[0]
                    order = sorted((r["title"] for r in records), key=lambda title: find(frame, title))
                    expected = [r["title"] for r in sorted(records, key=lambda r: r["id"])]
                    self.assertEqual(order, expected)

    # O1, O2
    def test_launch_reorders_by_alive_tier_and_preserves_selected_record(self):
        for origin in ("work", "picker"):
            for key, harness in (("c", "claude"), ("x", "codex"), ("s", "spectre")):
                with self.subTest(origin=origin, harness=harness):
                    records = [
                        self.record("llr-new", "Newer idle", label="project:llama-router",
                                    updated="2026-10-09T15:00:00Z"),
                        self.record("galaxy-map-old", "Older launch", label="project:galaxy-map",
                                    updated="2026-10-08T15:00:00Z")]
                    def launch(root, record, folder, chosen_harness, agent):
                        session = dict(name="$" + record["id"], pane="%launched", state="Alive")
                        self.states[record["id"]] = (session, "Alive", "")
                        return session
                    prefix = ("j",) if origin == "work" else ("n", 10, 10)
                    confirm = (10,) if harness == "spectre" else ()
                    with patch("gmap.sessions.launch", side_effect=launch) as launched, \
                            patch("gmap.sessions.native_command", return_value=["native"]), \
                            patch("gmap.tracker.candidates", return_value=[copy.deepcopy(records[1])]):
                        frames = self.render(records, keys=(*prefix, key, *confirm, "q"))
                    self.assertEqual(launched.call_count, 1)
                    self.assertEqual(launched.call_args.args[1]["id"], "galaxy-map-old")
                    self.assertEqual(launched.call_args.args[3], harness)
                    self.assertEqual(self.bar.selected()["record"]["id"], "galaxy-map-old")
                    frame = frames[-1]
                    y = find(frame, "Older launch")
                    parsed = self.parse(frame, y)
                    self.assertEqual(parsed["text"][parsed["session"]], "▶")
                    x = parsed["title"]
                    self.assertTrue(all(attr & curses.A_REVERSE
                                        for _, attr in frame[y][x:x + len("Older launch")]))
                    self.assertLess(y, find(frame, "Newer idle"))
