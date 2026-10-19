from tests.unit.test_filter_hide import drive
import time
from unittest.mock import patch
from fixtures import Fixture
from gmap import sessions, sidebar
from test_sidebar_keys import Screen


class SidebarSelection(Fixture):
    def shown(self, session):
        """The viewer pane holds one native tmux client on the selected session."""
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            clients = sessions.tmux("list-clients", "-F", "#{session_id}").split()
            if clients == ([session["name"]] if session else []):
                return
            time.sleep(.03)
        self.fail(f"viewer shows {clients}, expected {session}")

    def ids(self, bar):
        return [row["record"] and row["record"]["id"] for row in bar.rows]

    def choose(self, bar, work_id):
        bar.select(self.ids(bar).index(work_id))

    def test_flat_selection_and_starts_reuse_slice_one(self):
        self.records.append(dict(id="loose", title="No folder", status="open",
                                 labels=["gmap:show"]))
        self.save()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        drive(bar, "a")  # Legacy scenarios exercise the complete work list.
        # One flat list, no folder headings: in_progress first, then open rows by full ID.
        self.assertEqual(self.ids(bar), ["work-b", "loose", "work-a"])
        screen = Screen([], width=sidebar.WIDTH)
        bar.draw(screen)
        unfiled = [line for line in screen.frames[0] if "No folder" in line]
        self.assertEqual(len(unfiled), 1, screen.frames[0])
        self.assertIn("no matching manifest", unfiled[0])  # The mapping reason still renders (FR 6).
        self.assertEqual(bar.selected()["record"]["id"], "work-b")
        bar.move(1)
        self.assertEqual(bar.selected()["record"]["id"], "loose")
        bar.move(5)
        self.assertEqual(bar.selected()["record"]["id"], "work-a")
        bar.move(-5)
        self.assertEqual(bar.selected()["record"]["id"], "work-b")
        with patch("gmap.sessions.launch", wraps=sessions.launch) as launch:
            self.choose(bar, "work-a")
            bar.start("claude")
            self.choose(bar, "work-b")
            bar.start("codex")
            self.choose(bar, "loose")
            bar.start("claude")
        self.assertEqual(launch.call_count, 3)
        self.assertIn("Unfiled", bar.message)
        self.assertIsNone(sessions.inspect(self.root, "loose"))
        self.shown(None)
        first = sessions.inspect(self.root, "work-a")
        second = sessions.inspect(self.root, "work-b")
        self.assertEqual((first["state"], second["state"]), ("Alive", "Alive"))
        self.choose(bar, "work-b")
        self.shown(second)
        self.choose(bar, "work-a")
        self.shown(first)
        self.assertEqual(sessions.inspect(self.root, "work-b"), second)
        bar.start("codex")  # Existing owned terminal is reused, not relaunched.
        self.assertEqual(sessions.inspect(self.root, "work-a"), first)
        bar.click(self.ids(bar).index("work-b") - bar.top + 1)  # Screen rows start below the title line.
        self.assertEqual(bar.selected()["record"]["id"], "work-b")
        self.shown(second)
        bar.refresh()
        # Both Alive rows now share the second tier ahead of loose; selection stays on work-b.
        self.assertEqual(self.ids(bar), ["work-a", "work-b", "loose"])
        selected = bar.selected()["session"]
        self.assertEqual({k: v for k, v in selected.items() if k != "activity"}, second)
        self.assertIn(selected.get("activity"), ("running", "idle"))
        self.assertEqual(bar.rows[0]["state"], "Alive")
