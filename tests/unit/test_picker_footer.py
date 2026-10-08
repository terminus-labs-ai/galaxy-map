import curses
import json
from unittest.mock import patch

from tests.fixtures import Fixture
from gmap import sessions, sidebar


class FrameScreen:
    def __init__(self, keys, width=sidebar.WIDTH, height=20):
        self.keys = list(keys)
        self.width, self.height = width, height
        self.frames, self.raw_frames, self.focus = [], [], []
        self.erase()

    def erase(self):
        self.lines, self.raw, self.attrs = {}, {}, {}

    def getmaxyx(self):
        return self.height, self.width

    def addnstr(self, y, x, text, n, attr=0):
        if not (0 <= y < self.height and 0 <= x < self.width and
                0 <= n <= self.width - x - 1):
            raise curses.error("unbounded frame write")
        self.lines[y], self.raw[y], self.attrs[y] = text[:n], text, attr

    def refresh(self):
        self.frames.append([self.lines.get(y, "") for y in range(self.height)])
        self.raw_frames.append([self.raw.get(y, "") for y in range(self.height)])
        self.focus.append([y for y, attr in self.attrs.items() if attr == curses.A_REVERSE])

    def get_wch(self):
        return self.keys.pop(0)

    getch = get_wch


class PickerFooter(Fixture):
    def setUp(self):
        super().setUp()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        self.bar = sidebar.Sidebar(self.root, viewer)

    def run_keys(self, *keys, width=sidebar.WIDTH):
        screen = FrameScreen(keys, width)
        with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                patch("gmap.sidebar.curses.curs_set"):
            self.bar.run(screen)
        return screen

    def footer(self, screen, index=-1):
        return " ".join(screen.frames[index][-4:]).strip()

    def has(self, text, *patterns):
        for pattern in patterns:
            self.assertRegex(text.lower(), pattern)

    def navigation(self, text):
        self.has(text, r"j\s*/\s*k")
        self.assertTrue(any(token in text.lower() for token in ("arrow", "↑", "up/down")), text)

    def record_footer(self, text):
        self.has(text, r"id", r"title", r"filter", r"\+\s*create", r"esc\s*back",
                 r"enter", r"q\s*quit")
        self.navigation(text)
        self.assertNotIn(sidebar.HELP, text)

    def title_footer(self, text):
        self.has(text, r"printable|type|text", r"backspace", r"enter\s*create", r"esc\s*back")
        self.assertNotRegex(text.lower(), r"q\s*quit|j\s*/\s*k")

    def writes(self):
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        return [call for call in calls if "create" in call or "update" in call]

    def test_normal_work_footer_and_heading_focus_are_preserved(self):
        screen = self.run_keys("q")
        self.assertEqual(screen.frames[0][-1], sidebar.HELP)
        self.assertEqual(screen.focus[0], [2])
        self.assertEqual(self.writes(), [])

    def test_topic_footer_describes_navigation_choose_cancel_and_quit(self):
        screen = self.run_keys("n", "q")
        text = self.footer(screen)
        self.navigation(text)
        self.has(text, r"enter", r"esc\s*(cancel|back)", r"q\s*quit")
        self.assertNotIn(sidebar.HELP, text)
        self.assertNotRegex(text.lower(), r"c\s*claude|\+\s*create")
        self.assertEqual(self.writes(), [])

    def test_empty_record_footer_advertises_creation_and_reserved_filter_keys(self):
        (self.root / "a/.gmap.yaml").write_text("label: project:absent\n")
        screen = self.run_keys("n", 10, "q")
        self.assertIn("No matching records", " ".join(screen.frames[-1]))
        self.record_footer(self.footer(screen))
        self.assertEqual(self.writes(), [])

    def test_record_filter_printable_work_shortcuts_keep_record_guidance(self):
        screen = self.run_keys("n", 10, *"cxsnr?", curses.KEY_BACKSPACE, "q")
        self.record_footer(self.footer(screen))
        self.assertIn("cxsnr", screen.frames[-1][0])
        self.assertEqual(self.writes(), [])

    def test_title_footer_describes_editing_and_q_is_printable(self):
        screen = self.run_keys("n", 10, "+", "q", curses.KEY_BACKSPACE, 27, "q")
        self.title_footer(self.footer(screen, 3))
        self.title_footer(self.footer(screen, 4))
        self.assertIn("Title: q", " ".join(screen.frames[4]))
        self.assertIn("Title:", " ".join(screen.frames[5]))
        self.record_footer(self.footer(screen))
        self.assertEqual(self.writes(), [])

    def test_harness_footer_describes_only_available_launch_choices(self):
        screen = self.run_keys("n", 10, 10, "q")
        self.has(self.footer(screen), r"c\s*claude", r"x\s*codex", r"s\s*spectre",
                 r"esc\s*back", r"q\s*quit")
        self.assertNotIn(sidebar.HELP, self.footer(screen))
        self.assertNotRegex(self.footer(screen).lower(), r"\+\s*create|n\s*new")
        self.assertEqual(self.writes(), [])

    def test_escape_restores_record_topic_then_work_guidance_and_focus(self):
        screen = self.run_keys("n", 10, 10, 27, 27, 27, "q")
        self.record_footer(self.footer(screen, 4))
        self.navigation(self.footer(screen, 5))
        self.has(self.footer(screen, 5), r"esc\s*(back|cancel)")
        self.assertEqual(screen.frames[6][-1], sidebar.HELP)
        self.assertEqual(screen.focus[6], screen.focus[0])
        self.assertEqual(self.bar.selected()["record"]["id"], "work-a")
        self.assertEqual(self.writes(), [])

    def test_blank_title_cancellation_restores_record_footer_without_writes(self):
        for title in ("", "   "):
            with self.subTest(title=title):
                screen = self.run_keys("n", 10, "+", *title, 10, 27, 27, "q")
                self.record_footer(self.footer(screen, 4 + len(title)))
                self.assertEqual(screen.frames[-1][-1], sidebar.HELP)
        self.assertEqual(self.writes(), [])

    def test_successful_launch_restores_work_footer_and_only_selection_label_write(self):
        mapping = (self.root / "a/.gmap.yaml").read_text()
        screen = self.run_keys("n", 10, 10, "c", "q")
        self.assertEqual(screen.frames[-1][-1], sidebar.HELP)
        self.assertIsNotNone(sessions.inspect(self.root, "work-c"))
        self.assertEqual(self.bar.selected()["record"]["id"], "work-c")
        self.assertEqual(len(self.writes()), 1)
        self.assertEqual(self.writes()[0][-3:], ["work-c", "--add-label", "gmap:show"])
        self.assertEqual((self.root / "a/.gmap.yaml").read_text(), mapping)
        self.assertTrue(all(screen.frames[-1][y].startswith("  ") for y in screen.focus[-1]))

    def test_failed_launch_restores_work_footer_without_extra_tracker_write(self):
        with patch("gmap.sessions.shutil.which", return_value=None):
            screen = self.run_keys("n", 10, 10, "c", "q")
        self.assertEqual(screen.frames[-1][-1], sidebar.HELP)
        self.assertIn("native harness unavailable", " ".join(screen.frames[-1]))
        self.assertIsNone(sessions.inspect(self.root, "work-c"))
        self.assertEqual(len(self.writes()), 1)
        self.assertEqual(self.writes()[0][-3:], ["work-c", "--add-label", "gmap:show"])

    def test_tracker_write_failure_keeps_harness_footer_and_preserves_record(self):
        self.data["fail_update"] = True
        self.save()
        labels = {record["id"]: list(record["labels"]) for record in self.data["records"]}
        screen = self.run_keys("n", 10, 10, "c", "q")
        self.assertIn("New: harness", screen.frames[-1][0])
        self.assertIn("work-c Hidden idea", screen.frames[-1][1])
        self.assertIn("tracker:", " ".join(screen.frames[-1]))
        self.assertIsNone(sessions.inspect(self.root, "work-c"))
        records = json.loads((self.root / "data.json").read_text())["records"]
        self.assertEqual({record["id"]: record["labels"] for record in records}, labels)
        self.assertNotIn("gmap:show", next(r for r in records if r["id"] == "work-c")["labels"])
        self.has(self.footer(screen), r"c\s*claude", r"x\s*codex", r"s\s*spectre",
                 r"esc\s*back", r"q\s*quit")
        self.assertNotIn(sidebar.HELP, self.footer(screen))

    def test_complete_footers_fit_normal_width_and_small_frames_stay_bounded(self):
        keys = ("n", 10, "+", 27, 10, 27, 27, 27, "q")
        for width in (sidebar.WIDTH, 18):
            with self.subTest(width=width):
                screen = self.run_keys(*keys, width=width)
                self.assertEqual(screen.frames[-1][-1], sidebar.HELP[:width - 1])
                if width == sidebar.WIDTH:
                    for raw, visible in zip(screen.raw_frames, screen.frames):
                        self.assertTrue(all(len(line) <= 57 for line in raw[-4:]), raw[-4:])
                        self.assertEqual(raw[-4:], visible[-4:])
