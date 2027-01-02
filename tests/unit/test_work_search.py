"""/ searches the work list: typed text filters rows by id or title; Enter
keeps the filter (and the title shows it), Esc clears it; while typing, q and
harness keys are text.

Boundaries substituted: the tracker (fixture `bd`), tmux (a private socket
server) and the curses terminal (the scripted Screen).
"""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from fixtures import Fixture  # noqa: E402
from tests.unit.test_filter_hide import drive  # noqa: E402
from gmap import sessions, sidebar, tracker  # noqa: E402


class FirstLevel(unittest.TestCase):
    def test_roots_and_grandchildren_are_left_out(self):
        records = [dict(id="area-0"), dict(id="area-1", parent="area-0"),
                   dict(id="area-1.1", parent="area-1"), dict(id="lone"),
                   dict(id="orphan", parent="closed-epic")]
        self.assertEqual(tracker.first_level(records), {"area-1", "lone", "orphan"})


class WorkSearch(Fixture):
    def setUp(self):
        super().setUp()
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")

    def ids(self, bar):
        return [row["record"]["id"] for row in bar.rows]

    def test_typing_filters_by_id_or_title_and_enter_keeps_it(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        frames = drive(bar, "a", "/", "c", "u", "r", "q", "\n")  # "q" and "c" are text here.
        self.assertEqual(bar.query, "curq")
        self.assertEqual(self.ids(bar), [])
        self.assertTrue(any('No match for "curq"' in line for line in frames[-1]), frames[-1])
        bar = sidebar.Sidebar(self.root, self.viewer)
        frames = drive(bar, "a", "/", "w", "o", "r", "k", "-", "b", "\n")
        self.assertEqual(self.ids(bar), ["work-b"])
        self.assertFalse(bar.searching)
        self.assertIn("· /work-b", frames[-1][0])
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "a", "/", "N", "t", " ", "A", "\n")  # Title match, case-insensitive.
        self.assertEqual(self.ids(bar), ["work-a"])

    def test_esc_clears_while_typing_and_after_enter(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "a")
        everything = self.ids(bar)
        drive(bar, "/", "b", "\x1b")
        self.assertEqual((bar.query, bar.searching, self.ids(bar)), ("", False, everything))
        drive(bar, "/", "b", "\n", "\x1b")
        self.assertEqual((bar.query, self.ids(bar)), ("", everything))

    def test_backspace_edits_the_query(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "a", "/", "b", "x", "\x7f", "\n")
        self.assertEqual((bar.query, self.ids(bar)), ("b", ["work-b"]))

    def test_search_covers_unselected_open_records_and_c_selects_them(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "/", "h", "i", "d", "d", "e", "n", "\n")
        self.assertEqual(self.ids(bar), ["work-c"])
        self.assertTrue(bar.rows[0]["ledger"])
        bar.start("claude")
        labels = next(r for r in json.loads((self.root / "data.json").read_text())["records"]
                      if r["id"] == "work-c")["labels"]
        self.assertIn("gmap:show", labels)
        self.assertIsNotNone(sessions.inspect(self.root, "work-c"))

    def test_starting_a_session_clears_the_search_and_keeps_the_selection(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "a")
        everything = self.ids(bar)
        frames = drive(bar, "/", *"work-b", "\n", "c")
        self.assertIsNotNone(sessions.inspect(self.root, "work-b"))
        self.assertEqual((bar.query, sorted(self.ids(bar))), ("", sorted(everything)))
        self.assertEqual(bar.selected()["record"]["id"], "work-b")
        self.assertNotIn("/work-b", frames[-1][0])

    def test_a_failed_start_keeps_the_search(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        drive(bar, "a", "/", *"work-b", "\n")
        with patch("gmap.sessions.launch", side_effect=ValueError("launch: nope")):
            bar.start("claude")
        self.assertEqual((bar.query, self.ids(bar), bar.message), ("work-b", ["work-b"], "launch: nope"))

    def test_a_cycles_to_the_first_level_open_view_and_back(self):
        self.records += [
            dict(id="area-0", title="Area epic", status="open", issue_type="epic", labels=["project:a"]),
            dict(id="area-1", title="Area task", status="open", parent="area-0", labels=["project:a"]),
            dict(id="area-1.1", title="Subtask", status="open", parent="area-1", labels=["project:a"]),
            dict(id="bare-1", title="No labels at all", status="open"),  # bd omits empty labels.
        ]
        self.save()
        bar = sidebar.Sidebar(self.root, self.viewer)
        frames = drive(bar, "a", "a")
        self.assertTrue(frames[-1][0].startswith("Galaxy Map: open"), frames[-1][0])
        shown = set(self.ids(bar))
        self.assertTrue({"area-1", "bare-1"} <= shown, shown)
        self.assertTrue({"area-0", "area-1.1"}.isdisjoint(shown), shown)
        drive(bar, "a")
        self.assertTrue(bar.active)
        self.assertFalse(any(row.get("ledger") for row in bar.rows))
    def test_open_view_groups_by_topic_then_status_then_id(self):
        self.records += [
            dict(id="work-10", title="Ten", status="open", labels=["project:a"]),
            dict(id="work-9", title="Nine", status="open", labels=["project:a"]),
            dict(id="work-e", title="Busy", status="in_progress", labels=["project:a"]),
            dict(id="loose-1", title="Loose", status="open", labels=[]),
        ]
        self.save()
        bar = sidebar.Sidebar(self.root, self.viewer)
        frames = drive(bar, "a", "a")
        # a: in_progress, then open by number (9 before 10), then deferred; b; unfiled last.
        self.assertEqual(self.ids(bar), ["work-e", "work-9", "work-10", "work-a", "work-c",
                                         "work-b", "loose-1"])
        rows = [line for line in frames[-1][1:8]]
        self.assertTrue(rows[0].startswith("  a "), rows)  # Two flag cells first.
        self.assertTrue(all(line.startswith(" " * 10) for line in rows[1:5]), rows)
        self.assertTrue(rows[5].startswith("  b "), rows)
        self.assertTrue(rows[6].startswith("  unfiled"), rows)
        drive(bar, "a")  # Back to active: no group blanks remain.
        self.assertEqual(bar._tails, set())
