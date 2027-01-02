"""[quick.<name>] with create = false: the key starts a session without a
record (a draft), and `gmap adopt`, run inside it, gives it to a bead.

Boundaries substituted: as in test_quick_start.
"""
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1]))  # tests/ for discovery.
from tests.unit.test_quick_start import QUICK, QuickStart as Base  # noqa: E402
from gmap import harnesses, sessions, sidebar  # noqa: E402

DRAFT = QUICK + "create = false\n"


class QuickDraft(Base):
    # Only the setup is shared; the inherited tests run in their own module.
    test_entries_are_validated_and_plus_is_free_on_the_work_list = None
    test_key_creates_in_the_topic_and_launches_with_the_prompt = None
    test_c_start_takes_the_focus_unless_a_paste_is_pending = None

    def setUp(self):
        super().setUp()
        self.config(DRAFT)
        self.before = self.durable()
        self.pool = ThreadPoolExecutor(2)
        self.addCleanup(self.pool.shutdown)
        self.bar = sidebar.Sidebar(self.root, self.viewer, runner=self.pool)
        self.bar.refresh()
        self.until(lambda: self.row("work-a"), "first read")

    def until(self, check, what):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            self.bar.collect()
            found = check()
            if found:
                return found
            time.sleep(.05)
        self.fail(f"timed out: {what}; {self.bar.message} {self.bar.error}")

    def row(self, work_id):
        return next((r for r in self.bar.all_rows if r["record"]["id"] == work_id), None)

    def settled(self, work_id):
        row = self.row(work_id)
        return row if row and row["session"] and not row.get("starting") else None

    def quick(self, work_id="~new-1"):
        self.bar.actions[ord("+")]()
        self.assertEqual(self.bar.selected()["record"]["id"], work_id)
        return self.until(lambda: self.settled(work_id), "draft started")["session"]

    def adopt(self, session, bead, ok=True):
        old = self.env.get("TMUX_PANE")
        self.env["TMUX_PANE"] = session["pane"]
        try:
            return self.cli("adopt", bead, ok=ok)
        finally:
            self.env.pop("TMUX_PANE") if old is None else self.env.update(TMUX_PANE=old)

    def test_create_must_be_a_boolean(self):
        self.config(QUICK + 'create = "no"\n')
        quick, warnings = harnesses.load_quick(*harnesses.load()[:2])
        self.assertEqual((quick, warnings), ({}, ["quick: new: create must be true or false; skipped"]))

    def test_key_starts_a_session_without_a_record(self):
        session = self.quick()
        command = sessions.tmux("display", "-p", "-t", session["pane"], "#{pane_start_command}")
        self.assertIn("Ask what the problem is.", command)
        self.assertNotIn("~new-1\n", command)  # No briefing about a bead that is not there.
        self.assertEqual(self.durable(), self.before)
        row = self.bar.selected()
        self.assertEqual((row["record"]["title"], row["folder"]["name"]), ("New problem", "a"))
        self.assertEqual([e["work_id"] for e in sessions.snapshot_read()], [])
        self.quick("~new-2")

    def test_a_restarted_sidebar_finds_the_draft(self):
        self.quick()
        bar = sidebar.Sidebar(self.root, self.viewer)
        bar.refresh()
        row = next(r for r in bar.rows if r["record"]["id"] == "~new-1")
        self.assertEqual((row["record"]["title"], row["folder"]["name"], row["state"]),
                         ("New problem", "a", "Alive"))

    def test_adopt_moves_the_session_and_the_selection_to_the_bead(self):
        session = self.quick()
        out = self.adopt(session, "work-b")
        self.assertIn("gmap: this session is now work-b", out)
        self.assertIn("work-b", out.split("\n", 1)[1])  # The bead's briefing.
        adopted = sessions.inspect(self.root, "work-b")
        self.assertEqual((adopted["name"], adopted["pane"], adopted["pid"]),
                         (session["name"], session["pane"], session["pid"]))
        self.assertIsNone(sessions.inspect(self.root, "~new-1"))
        self.bar.request_states()  # The reconcile tick notices it, then reads the tracker.
        self.until(lambda: self.settled("work-b") and not self.row("~new-1"), "bead row")
        self.assertEqual(self.bar.selected()["record"]["id"], "work-b")
        self.quick("~new-2")  # ~new-1 still names the adopted session's scope.

    def test_a_tracker_read_from_before_the_adoption_keeps_the_selection(self):
        session = self.quick()
        row = self.bar.selected()
        rows = [r for r in self.bar.all_rows if r is not row and r["record"]["id"] != "work-b"]
        self.adopt(session, "work-b")
        self.bar.request_states((rows, [], (self.bar._synced, self.bar._epoch)))
        seen = set()

        def moved():
            seen.add(self.bar.selected()["record"]["id"])
            return self.settled("work-b") and not self.row("~new-1")

        self.until(moved, "bead row")
        self.assertEqual(seen, {"~new-1", "work-b"})

    def test_adopt_refuses_and_changes_nothing(self):
        row = self.row("work-a")
        busy = sessions.launch(self.root, row["record"], row["folder"], "claude")
        session = self.quick()
        before = self.durable()
        self.assertIn("work-a already has a session", self.adopt(session, "work-a", ok=False))
        self.assertIn("not a record", self.adopt(session, "nope-1", ok=False))
        self.assertIn("already belongs to work-a", self.adopt(busy, "work-b", ok=False))
        self.assertIn("inside a gmap session", self.adopt(dict(pane=self.viewer), "work-b", ok=False))
        self.assertEqual(sessions.inspect(self.root, "~new-1")["pane"], session["pane"])
        self.assertEqual(self.durable(), before)

    def test_closing_a_draft_leaves_no_row_and_no_record(self):
        sessions.tmux("new-session", "-d", "-s", "keep", "sleep", "60")  # The server stays up.
        self.quick()
        self.bar.ask_close()
        self.bar.close()
        self.until(lambda: not self.row("~new-1"), "row gone")
        self.assertNotIn("no such session", self.bar.message)  # The dead session is not shown.
        self.assertEqual(self.durable(), self.before)

    def test_closing_an_adopted_session_stops_the_scope_it_started_in(self):
        from unittest.mock import patch
        session = self.quick()
        self.adopt(session, "work-b")
        # Only the close is pinned to Linux: the launch needs the real platform.
        with patch.object(sessions, "platform", return_value="linux"), \
                patch.object(sessions, "stop_scope") as stop:
            sessions.cleanup(self.root, "work-b", sessions.inspect(self.root, "work-b"),
                             lambda: sessions.tmux("kill-session", "-t", session["name"]))
        stop.assert_called_once_with(sessions.scope_unit(sessions.identity(self.root, "~new-1")))

    def test_a_draft_cannot_be_read_or_hidden(self):
        session = self.quick()
        self.bar.read()
        self.assertEqual(self.bar.message, "No bead yet; nothing to read")
        sessions.tmux("send-keys", "-t", session["pane"], "C-c")
        self.bar.selected()["state"] = "Exited"
        self.bar.hide()
        self.assertEqual(self.bar.message, "No bead yet; Ctrl-d closes the session")


del Base  # Discovery would run its tests here again.
