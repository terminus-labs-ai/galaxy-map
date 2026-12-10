import subprocess
from unittest.mock import patch
from fixtures import Fixture
from gmap import mapping, sessions


class Sessions(Fixture):
    def launch(self):
        folder = mapping.mapped(self.records[0], mapping.discover(self.root)[0])[0]
        return sessions.start(self.root, self.records[0], folder, "claude")

    def test_foreign_reserved_name_is_preserved_and_rejected(self):
        name = sessions.identity(self.root, "work-a")
        sessions.tmux("new-session", "-d", "-s", name, "sleep", "30")
        pane = sessions.tmux("list-panes", "-t", name, "-F", "#{pane_id}")
        self.assertIn("Unknown", self.cli("list"))
        self.assertIn("Unknown", self.cli("status", "work-a"))
        self.cli("start", "work-a", "--harness", "claude", ok=False)
        self.cli("open", "work-a", ok=False)
        self.assertEqual(sessions.tmux("list-panes", "-t", name, "-F", "#{pane_id}"), pane)

    def test_renamed_session_reuses_owned_pane_and_foreign_session_survives(self):
        first = self.launch()
        sessions.tmux("rename-session", "-t", first["name"], "renamed")
        sessions.tmux("new-session", "-d", "-s", "foreign", "sleep", "30")
        again = self.launch()
        self.assertEqual((again["pane"], again["pid"]), (first["pane"], first["pid"]))
        self.assertIn("foreign", sessions.tmux("list-sessions", "-F", "#{session_name}"))

    def test_duplicate_owned_panes_and_changed_tags_are_unknown(self):
        first = self.launch()
        foreign = sessions.tmux("new-session", "-d", "-s", "foreign", "-P", "-F", "#{pane_id}",
                                "sleep", "30")
        for key in ("root", "work"):
            value = sessions.tmux("show-options", "-p", "-v", "-t", first["pane"], "@gmap-" + key)
            sessions.tmux("set-option", "-p", "-t", foreign, "@gmap-" + key, value)
        with self.assertRaisesRegex(ValueError, "one exact pane"):
            self.launch()
        sessions.tmux("set-option", "-p", "-t", foreign, "@gmap-work", "foreign")
        sessions.tmux("set-option", "-p", "-t", first["pane"], "@gmap-ready", "unknown")
        self.assertEqual(sessions.inspect(self.root, "work-a")["state"], "Unknown")
        self.cli("open", "work-a", ok=False)
        with self.assertRaisesRegex(ValueError, "uncertain launch"):
            self.launch()

    def test_competing_start_is_rejected(self):
        with sessions.controller(self.root):
            self.assertIn("another start", self.cli("start", "work-a", "--harness", "claude", ok=False))
        self.assertIsNone(sessions.inspect(self.root, "work-a"))

    def test_failed_launch_reservation_never_retries(self):  # gmap-159 AC20-r4
        # The ready mark after the reservation fails at the tmux boundary.
        real, calls, armed = subprocess.run, [], [True]
        def run(*args, **kwargs):
            argv = [str(part) for part in (args[0] if args else kwargs["args"])]
            calls.append(argv)
            if armed[0] and "set-option" in argv and "@gmap-ready" in argv \
                    and argv[argv.index("@gmap-ready") + 1] == "yes":
                raise subprocess.CalledProcessError(1, argv, stderr="ready mark failed\n")
            return real(*args, **kwargs)
        with patch("subprocess.run", side_effect=run):
            with self.assertRaises(ValueError):
                self.launch()
        armed[0] = False
        reserved = sessions.inspect(self.root, "work-a")
        self.assertEqual(reserved["state"], "Unknown")
        with patch("subprocess.run", side_effect=run):
            with self.assertRaisesRegex(ValueError, "uncertain launch"):
                self.launch()
        self.assertEqual(len([argv for argv in calls if "new-session" in argv]), 1, calls)
        self.assertEqual(sessions.inspect(self.root, "work-a")["pid"], reserved["pid"])

    def test_refresh_mapping_changes_do_not_move_live_work(self):
        first = self.launch()
        (self.root / "a" / ".gmap.yaml").unlink()
        (self.root / "b" / ".gmap.yaml").write_text("label: project:a\n")
        self.records[0]["title"] = "New current title"
        self.save()
        self.assertIn("New current title", self.cli("list"))
        self.assertEqual(self.launch(), first)
        (self.root / "b" / ".beads").mkdir()
        self.assertEqual(self.launch(), first)

    def test_status_maps_missing_live_and_unverifiable_sessions(self):
        self.assertEqual(sessions.status(self.root, "work-a"), (None, "Not started", ""))
        live = self.launch()
        session, state, reason = sessions.status(self.root, "work-a")
        bare = {key: value for key, value in session.items() if key != "activity"}
        self.assertEqual((bare, state), (live, "Alive"))
        self.assertEqual(reason, "")
        self.assertIn(session.get("activity"), ("running", "idle"))
        with patch("gmap.sessions.inspect", side_effect=ValueError("tmux: uncertain")):
            self.assertEqual(sessions.status(self.root, "work-a"), (None, "Unknown", "tmux: uncertain"))
        sessions.tmux("set-option", "-p", "-t", live["pane"], "@gmap-ready", "unknown")
        session, state, reason = sessions.status(self.root, "work-a")
        self.assertEqual((session["pane"], state, reason), (live["pane"], "Unknown", ""))
