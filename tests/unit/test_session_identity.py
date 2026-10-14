"""Session identity in the batched pane read is the exact tmux session ID.

Boundaries substituted: the tracker (fixture `bd`), the native harness (fixture
executable) and tmux (a private socket server cleaned up by the fixture)."""
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))
from fixtures import Fixture
from gmap import sessions, sidebar

RUN = subprocess.run


class SessionIdentity(Fixture):
    def setUp(self):
        super().setUp()
        os.environ.pop("TMUX_PANE", None)
        self.cli("start", "work-a", "--harness", "claude")
        self.native = sessions.inspect(self.root, "work-a")
        self.wait_output(self.native, "NATIVE")

    def session_names(self):
        return set(sessions.tmux("list-sessions", "-F", "#{session_name}").splitlines())

    def test_bl1_batched_read_names_the_session_by_its_tmux_id(self):
        actual = sessions.tmux("display-message", "-p", "-t", self.native["pane"],
                               "#{session_id}")
        self.assertRegex(actual, r"^\$\d+$")
        self.assertEqual(self.native["name"], actual)
        session, _, reason = sessions.status_all(self.root, ["work-a"])["work-a"]
        self.assertEqual(reason, "")
        self.assertEqual(session["name"], actual)
        self.assertEqual(sessions.status(self.root, "work-a")[0]["name"], actual)

    def test_bl3_closing_a_vanished_session_never_kills_a_prefix_named_sibling(self):
        own = sessions.identity(self.root, "work-a")
        sibling = own + "-sibling"
        sessions.tmux("new-session", "-d", "-s", sibling, "sleep", "60")
        viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                               "#{pane_id}", "sleep", "60")
        # The viewer outlives the work session it shows, as in the close journeys.
        sessions.tmux("set-option", "-w", "-t", viewer, "remain-on-exit", "on")
        bar = sidebar.Sidebar(self.root, viewer)
        bar.confirm = next(row for row in bar.rows if row["record"]["id"] == "work-a")
        inspect = sessions.inspect

        def vanish_after_verify(root, work_id):
            # The row's own session ends between ownership verification and the kill.
            session = inspect(root, work_id)
            RUN(sessions.command("kill-session", "-t", "=" + own), capture_output=True)
            return session

        with patch("gmap.sidebar.sessions.inspect", side_effect=vanish_after_verify):
            bar.close()
        self.assertNotIn(own, self.session_names())
        self.assertIn(sibling, self.session_names(), "a prefix-named session was killed")
        self.assertIn("viewer", self.session_names())
        self.assertIn("Close failed for work-a", bar.message)
