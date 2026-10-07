import time
from unittest.mock import patch
from fixtures import Fixture
from gmap import sessions, sidebar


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

    def test_tree_selection_and_starts_reuse_slice_one(self):
        self.records.append(dict(id="loose", title="No folder", status="open",
                                 labels=["gmap:show"]))
        self.save()
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F", "#{pane_id}",
                               "sleep", "60")
        bar = sidebar.Sidebar(self.root, viewer)
        self.assertEqual([sidebar.label(row) for row in bar.rows], [
            "a/", "  work-a Current A [open] Not started",
            "b/", "  work-b Current B [in_progress] Not started",
            "Unfiled/", "  loose No folder [open] Not started (no matching manifest)"])
        self.assertEqual(bar.selected()["record"]["id"], "work-a")
        with patch("gmap.sessions.launch", wraps=sessions.launch) as launch:
            bar.start("claude")
            bar.move(1)
            bar.start("codex")
            bar.move(1)
            bar.start("claude")
        self.assertEqual(launch.call_count, 3)
        self.assertIn("Unfiled", bar.message)
        self.assertIsNone(sessions.inspect(self.root, "loose"))
        self.shown(None)
        first = sessions.inspect(self.root, "work-a")
        second = sessions.inspect(self.root, "work-b")
        self.assertEqual((first["state"], second["state"]), ("Alive", "Alive"))
        bar.move(-1)
        self.shown(second)
        bar.move(-1)
        self.shown(first)
        self.assertEqual(sessions.inspect(self.root, "work-b"), second)
        bar.start("codex")  # Existing owned terminal is reused, not relaunched.
        self.assertEqual(sessions.inspect(self.root, "work-a"), first)
        bar.click(4)  # Screen row 4 is work-b below the title line.
        self.assertEqual(bar.selected()["record"]["id"], "work-b")
        self.shown(second)
        bar.refresh()
        self.assertEqual(bar.selected()["session"], second)
        self.assertIn("  work-a Current A [open] Alive", [sidebar.label(r) for r in bar.rows])
