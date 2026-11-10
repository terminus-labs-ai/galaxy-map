"""Create assignee (FR 34-35): tracker.create reads [tracker] assignee from the
gmap config fresh at each create; absent file, table or key creates the record
unassigned; an unparseable file or invalid value fails before any bd create.

Boundaries substituted: the tracker (fixture `bd`, which logs every argv to
reads.log) and the config home (XDG_CONFIG_HOME at this test's own temp dir)."""
import curses
import json
import os
from pathlib import Path
from unittest.mock import patch

from tests.fixtures import Fixture
from tests.test_sidebar_keys import Screen
from tests.unit.test_filter_hide import drive
from gmap import sessions, sidebar, tracker

LABELS = "project:a,gmap:show,gmap:session"


class CreateAssignee(Fixture):
    def setUp(self):
        super().setUp()
        self.config_dir = Path(self.temp.name) / "config"
        os.environ["XDG_CONFIG_HOME"] = str(self.config_dir)  # Fixture.restore resets it.
        self.path = self.config_dir / "gmap" / "config.toml"

    def config(self, text):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text)

    def creates(self):
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        return [c[c.index("create"):] for c in calls if "create" in c]

    def test_absent_file_table_or_key_creates_unassigned(self):
        """T1-r2, T1-r3, T1-r4."""
        cases = (("no file", None), ("table, no key", "[tracker]\nother = 1\n"),
                 ("no table", '[scope]\nmemory_max = "4G"\n'))
        for n, (name, text) in enumerate(cases):
            with self.subTest(name):
                if text is not None:
                    self.config(text)
                record = tracker.create(self.root, f"t{n}", "project:a")
                self.assertEqual(self.creates()[-1], ["create", f"t{n}", "-t", "task", "-l", LABELS])
                self.assertNotIn("assignee", record)

    def test_configured_assignee_is_passed_unchanged(self):
        """T2-r1, T2-r3."""
        for value in ("liara", " liara "):
            with self.subTest(value=value):
                self.config(f'[tracker]\nassignee = "{value}"\n')
                record = tracker.create(self.root, "t", "project:a")
                self.assertEqual(self.creates()[-1][-4:], ["-l", LABELS, "-a", value])
                self.assertEqual(record["assignee"], value)

    def test_assignee_is_read_fresh_at_each_create_in_one_sidebar(self):
        """T2-r2: two creates from the same sidebar follow the file between them."""
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        drive(bar, "a")
        for value, title in (("liara", "first"), ("edi", "second")):
            self.config(f'[tracker]\nassignee = "{value}"\n')
            bar.picker = None
            screen = Screen(("n", 10, "+", *title, 10, 27, 27, 27, "q"))
            screen.get_wch = screen.getch
            with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
                    patch("gmap.sidebar.curses.curs_set"), patch("gmap.sidebar.sessions.launch"):
                bar.run(screen)
        self.assertEqual([c[1] for c in self.creates()], ["first", "second"])
        self.assertEqual([c[-2:] for c in self.creates()], [["-a", "liara"], ["-a", "edi"]])

    def test_invalid_config_fails_naming_the_file_before_any_create(self):
        """T3-r1 .. T3-r5."""
        cases = (("[tracker", "cannot parse"), ('tracker = "x"\n', "invalid assignee in"),
                 ("[tracker]\nassignee = 3\n", "invalid assignee in"),
                 ('[tracker]\nassignee = "  "\n', "invalid assignee in"),
                 ('[tracker]\nassignee = ""\n', "invalid assignee in"))
        for text, kind in cases:
            with self.subTest(text=text):
                self.config(text)
                with self.assertRaises(ValueError) as caught:
                    tracker.create(self.root, "t", "project:a")
                self.assertEqual(str(caught.exception), f"tracker config: {kind} {self.path}")
        self.assertEqual(self.creates(), [])
        self.assertEqual([r["id"] for r in json.loads((self.root / "data.json").read_text())["records"]],
                         ["work-a", "work-b", "work-c"])


if __name__ == "__main__":
    import unittest
    unittest.main()
