"""U5/U6/FR15 agent-track batched reconciliation.

The interface under test is the batched read `sessions.status_all`, which the
sidebar's agent track uses instead of one `sessions.status` call per row.  The
tmux server, the rooted tracker (`bd`) and the native harness are real (a
private socket plus the fixture substitutes from tests/fixtures.py); only the
clock (fake monotonic) and the curses terminal (cell-grid screen) are
substituted, so the ownership matrix, the bounded call count and the configured
reconciliation schedule are proven against real tmux behaviour.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from unittest.mock import patch

from tests.fixtures import Fixture
from tests.unit.test_row_format import Screen
from gmap import cli, mapping, sessions, sidebar


class FakeClock:
    """Controllable monotonic clock, started at the real current time so an
    already-recorded refresh timestamp stays consistent with the fake now."""
    def __init__(self):
        self.now = time.monotonic()
    def advance(self, seconds):
        self.now += seconds
    def __call__(self):
        return self.now


def drive(bar, keys, screen_cls=Screen):
    """Replay real sidebar input over a substituted curses terminal."""
    screen = screen_cls(list(keys) + ["q"], height=30)
    with patch("gmap.sidebar.curses.mousemask"), patch("gmap.sidebar.curses.mouseinterval"), \
            patch("gmap.sidebar.curses.curs_set"):
        bar.run(screen)
    return screen


class AgentRefresh(Fixture):
    def setUp(self):
        super().setUp()
        self.by_id = {r["id"]: r for r in self.records}
        self.viewer = sessions.tmux("new-session", "-d", "-s", "viewer", "-P", "-F",
                                    "#{pane_id}", "sleep", "60")

    # -- substituted boundaries ---------------------------------------------
    @staticmethod
    @contextlib.contextmanager
    def patched_clock(fake):
        """Patch the fake clock in for `fake`.  Keep this scope free of any
        wait that polls on time.monotonic with a deadline (wait_exited): the
        frozen clock would make its bound pass instantly, or spin forever if
        it were held open across the poll."""
        with patch("time.monotonic", new=fake), patch("time.time", new=fake):
            yield fake

    @contextmanager
    def clock(self):
        fake = FakeClock()
        with patch("time.monotonic", new=fake), patch("time.time", new=fake):
            yield fake

    def tmux_calls(self, fn):
        real = subprocess.run
        count = {"n": 0}
        def spy(*args, **kwargs):
            command = args[0] if args else kwargs.get("args")
            if command and str(command[0]).endswith("tmux"):
                count["n"] += 1
            return real(*args, **kwargs)
        with patch("subprocess.run", side_effect=spy):
            fn()
        return count["n"]

    # -- row helpers ---------------------------------------------------------
    def add_records(self, *ids):
        for work_id in ids:
            self.records.append(dict(id=work_id, title=work_id.title(), status="open",
                                     labels=["gmap:show", "project:a"]))
        self.save()
        self.by_id = {r["id"]: r for r in self.records}

    def folder(self, work_id):
        return mapping.mapped(self.by_id[work_id], mapping.discover(self.root)[0])[0]

    def alive(self, work_id):
        session = sessions.start(self.root, self.by_id[work_id], self.folder(work_id), "claude")
        self.wait_output(session, "NATIVE")
        return session

    def wait_exited(self, work_id):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if sessions.status(self.root, work_id)[1] == "Exited":
                return
            time.sleep(0.03)
        self.fail("session did not reach Exited")

    def kill(self, work_id):
        sessions.tmux("send-keys", "-t", sessions.inspect(self.root, work_id)["pane"],
                      "quit", "Enter")
        self.wait_exited(work_id)

    @contextmanager
    def batch_read(self, stderr=None):
        """Cage the tmux boundary for a batched read: count list-panes calls;
        if `stderr` is given, the next list-panes failure reports it."""
        real = subprocess.run
        state = dict(n=0, failed=False)
        def spy(*args, **kwargs):
            command = args[0] if args else kwargs.get("args")
            if command and str(command[0]).endswith("tmux") and "list-panes" in [str(part) for part in command]:
                state["n"] += 1
                if not state["failed"] and stderr is not None:
                    state["failed"] = True
                    return subprocess.CompletedProcess(command, 1, "", stderr)
            return real(*args, **kwargs)
        with patch("subprocess.run", side_effect=spy):
            yield state

    def state_of(self, bar, work_id):
        for row in bar.all_rows:
            if row["record"]["id"] == work_id:
                return row["state"]
        self.fail(work_id + " is absent from the authoritative row set")

    def ids(self, bar):
        return [r["record"]["id"] for r in bar.rows]

    # -- ownership-matrix state setups (U5) ----------------------------------
    def _tagged(self, work_id, root, work, harness="claude", ready="yes"):
        pane = sessions.tmux("new-session", "-d", "-s", sessions.identity(self.root, work_id),
                             "-P", "-F", "#{pane_id}", "sleep", "30")
        for key, value in (("root", json.dumps(root)), ("work", json.dumps(work)),
                           ("harness", harness), ("workspace", json.dumps(str(self.root))),
                           ("ready", ready)):
            sessions.tmux("set-option", "-p", "-t", pane, "@gmap-" + key, value)
        return pane

    def unknown_ready(self, work_id):
        session = self.alive(work_id)
        sessions.tmux("set-option", "-p", "-t", session["pane"], "@gmap-ready", "unknown")

    def foreign(self, work_id):
        self._tagged(work_id, str(self.root) + "/elsewhere", "some-other-work")

    def ambiguous(self, work_id):
        self._tagged(work_id, str(self.root), work_id)
        pane = sessions.tmux("new-session", "-d", "-s", "amb-" + work_id,
                             "-P", "-F", "#{pane_id}", "sleep", "30")
        for key, value in (("root", json.dumps(str(self.root))), ("work", json.dumps(work_id)),
                           ("harness", "claude"), ("workspace", json.dumps(str(self.root))),
                           ("ready", "yes")):
            sessions.tmux("set-option", "-p", "-t", pane, "@gmap-" + key, value)

    def foreign_sharing(self, work_id):
        name = "shared-" + work_id  # a session that is not the owned identity
        pane = sessions.tmux("new-session", "-d", "-s", name, "-P", "-F", "#{pane_id}",
                             "sleep", "30")
        sessions.tmux("split-window", "-t", pane, "-P", "-F", "#{pane_id}")
        for key, value in (("root", json.dumps(str(self.root))), ("work", json.dumps(work_id)),
                           ("harness", "claude"), ("workspace", json.dumps(str(self.root))),
                           ("ready", "yes")):
            sessions.tmux("set-option", "-p", "-t", pane, "@gmap-" + key, value)

    def unverifiable(self, work_id):
        self._tagged(work_id, str(self.root), work_id, harness="bogus-harness")

    # -- U5: parity, full ownership matrix and bounded call count ------------
    def test_status_all_parities_with_per_row_status_over_the_full_matrix(self):
        self.alive("work-a")            # Alive
        self.alive("work-b")
        self.kill("work-b")             # Exited
        self.unknown_ready("work-c")    # Unknown: ready tag unconfirmed
        self.foreign("work-d")          # Unknown: foreign pane (owned name, foreign content)
        self.ambiguous("work-e")        # Unknown: more than one matching pane
        self.unverifiable("work-f")     # Unknown: unverifiable harness tag
        self.foreign_sharing("work-h")  # Unknown: foreign panes share the owned session
        # work-g has no session: Not started.
        ids = ["work-a", "work-b", "work-c", "work-d", "work-e", "work-f", "work-g", "work-h"]
        batched = sessions.status_all(self.root, ids)
        per_row = {wid: sessions.status(self.root, wid) for wid in ids}
        self.assertEqual(batched, per_row,
                         "batched read must return the same full tuple as per-row status")
        self.assertEqual({per_row[w][1] for w in ids},
                         {"Alive", "Exited", sessions.UNKNOWN, sessions.NOT_STARTED})

    def test_status_all_tmux_call_count_does_not_grow_with_row_count(self):
        self.add_records("work-d", "work-e", "work-f", "work-g", "work-h")
        for wid in ("work-a", "work-b"):
            self.alive(wid)
        small = self.tmux_calls(lambda: sessions.status_all(
            self.root, ["work-a", "work-b", "work-c"]))
        for wid in ("work-d", "work-e", "work-f", "work-g", "work-h"):
            self.alive(wid)
        ids = ["work-a", "work-b", "work-c", "work-d", "work-e", "work-f", "work-g", "work-h"]
        large = self.tmux_calls(lambda: sessions.status_all(self.root, ids))
        # Diego ruling (gmap-34, 2026-10-19): FR 26 adds exactly one visible-screen
        # capture-pane per Alive owned session (2 in the small run, 7 in the large);
        # beyond that the call count must not grow with row count.
        self.assertLessEqual(large - 7, small - 2,
                             "batched tmux call count must not grow with row count")

    # -- U6: configured reconciliation, manual r and after-launch -----------
    def test_reconciliation_reflects_an_external_kill_within_30s(self):
        session = self.alive("work-a")
        # The fake clock is created before the real-time waits and patched in
        # around construction, so the reconcile deadline is seeded from this
        # frozen time point while send-keys and wait_exited below poll the
        # real tmux state against the real monotonic clock.
        now = FakeClock()
        bar = None
        with self.patched_clock(now):
            bar = sidebar.Sidebar(self.root, self.viewer)
            self.assertEqual(self.state_of(bar, "work-a"), "Alive")
        sessions.tmux("send-keys", "-t", session["pane"], "quit", "Enter")
        self.wait_exited("work-a")
        with self.patched_clock(now):
            now.advance(bar.reconcile_seconds - 1)
            drive(bar, ("z",))
            self.assertNotEqual(self.state_of(bar, "work-a"), "Exited",
                                "no reconciliation before the configured boundary")
            now.advance(2)
            drive(bar, ("z",))
            self.assertEqual(self.state_of(bar, "work-a"), "Exited",
                             "reconciliation reflects a session killed outside gmap")

    def test_manual_r_rereads_session_state(self):
        session = self.alive("work-a")
        bar = sidebar.Sidebar(self.root, self.viewer)
        self.assertEqual(self.state_of(bar, "work-a"), "Alive")
        sessions.tmux("send-keys", "-t", session["pane"], "quit", "Enter")
        self.wait_exited("work-a")
        drive(bar, ("r",))
        self.assertEqual(self.state_of(bar, "work-a"), "Exited")

    def test_after_launch_the_agent_track_reads_the_new_session(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        self.assertEqual(self.state_of(bar, "work-a"), sessions.NOT_STARTED)
        def fake_launch(root, record, folder, harness, agent=None):
            return dict(name="$" + record["id"], pane="%launched", state="Alive",
                        pid="1", workspace=str(self.root), harness=harness)
        with patch("gmap.sessions.launch", side_effect=fake_launch):
            bar.toggle_active()  # a Not started row is only selectable when the active filter is off
            bar.select(self.ids(bar).index("work-a"))
            drive(bar, ("c",))
        self.assertEqual(self.state_of(bar, "work-a"), "Alive")
        self.assertEqual(bar.selected()["record"]["id"], "work-a")

    # -- U5-through-sidebar: the batch path is the sidebar's own path ---------
    def test_sidebar_reconciles_through_the_batched_read_when_the_seam_is_untouched(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        self.add_records("work-d", "work-e", "work-f")
        for wid in ("work-a", "work-b", "work-c"):
            self.alive(wid)
        self.foreign("work-d")          # Unknown: foreign content
        self.ambiguous("work-e")        # Unknown: more than one matching pane
        self.unverifiable("work-f")     # Unknown: unverifiable harness tag
        # gmap.sessions.status is the untouched frozen seam, so the batched
        # read must be the code path the sidebar takes for every row.
        with patch("gmap.sessions.status_all",
                   side_effect=sessions.status_all) as seam:
            with self.batch_read() as state:
                bar.reconcile_sessions(bar.selected())
        self.assertEqual(seam.call_count, 1,
                         "the sidebar must reach the batched read exactly once")
        self.assertEqual(state["n"], 2,
                         "fixed and independent of row count: one list-panes read for the "
                         "live work IDs in tracker.selected, one for the batched status read")
        # The reconciliation syncs the live row set in place (records added
        # outside gmap appear), so parity is measured over the live rows.
        ids = [r["record"]["id"] for r in bar.all_rows]
        expected = {w: sessions.status(self.root, w) for w in ids}
        for row in bar.all_rows:
            self.assertEqual((row["session"], row["state"]), expected[row["record"]["id"]][:2],
                             "per-row state must match the per-row ownership outcome")
        # Every visible record has a session here (a/b Alive; d/e/f Unknown);
        # the Not started outcome is covered by the parity matrix tests.
        self.assertEqual({expected[w][1] for w in ids},
                         {"Alive", sessions.UNKNOWN})
        with patch("gmap.sessions.status_all",
                   side_effect=sessions.status_all) as seam:
            with self.batch_read() as state:
                bar.reconcile_sessions(bar.selected())
        self.assertEqual(seam.call_count, 1,
                         "a second reconciliation still routes through the batched read")
        self.assertEqual(state["n"], 2,
                         "a second reconciliation still costs exactly two list-panes reads")

    def test_sidebar_reroutes_to_the_substituted_seam_per_row(self):
        bar = sidebar.Sidebar(self.root, self.viewer)
        called = []
        with patch("gmap.sessions.status",
                   side_effect=lambda root, work_id: called.append(work_id)
                   or (None, sessions.NOT_STARTED, "")):
            bar.reconcile_sessions(bar.selected())
        self.assertEqual(called, [row["record"]["id"] for row in bar.all_rows],
                         "the frozen per-row seam routes the reads row by row")

    # -- FR15: modal hold, failure, selection, authoritative set -------------
    def _modal_hold(self, open_keys, close_keys):
        self.alive("work-a")
        bar = sidebar.Sidebar(self.root, self.viewer)
        self.assertEqual(self.state_of(bar, "work-a"), "Alive")
        self.kill("work-a")
        with self.clock() as now:
            drive(bar, open_keys)
            now.advance(5)
            drive(bar, ("z",))
            now.advance(40)
            drive(bar, ("z",))
            self.assertNotEqual(self.state_of(bar, "work-a"), "Exited",
                                "automatic results held while the modal is open")
            drive(bar, close_keys)
            drive(bar, ("z",))
            self.assertEqual(self.state_of(bar, "work-a"), "Exited",
                             "held results are applied when the modal closes")

    def test_auto_results_held_while_keys_panel_open_applied_on_close(self):
        self._modal_hold(("?",), ("?",))

    def test_auto_results_held_while_picker_open_applied_on_close(self):
        self._modal_hold(("n",), (27,))

    def test_auto_refresh_failure_keeps_previous_rows_and_reports(self):
        self.alive("work-a")
        bar = sidebar.Sidebar(self.root, self.viewer)
        self.assertEqual(self.ids(bar), ["work-a"])
        with patch("gmap.tracker.selected", side_effect=OSError("tracker down")):
            bar.refresh()
        self.assertEqual(self.ids(bar), ["work-a"])
        self.assertEqual(bar.error, "tracker down")
        with self.clock() as now, \
                patch("gmap.sessions.status_all", side_effect=OSError("tmux down")):
            now.advance(31)
            drive(bar, ("z",))
        self.assertEqual(self.ids(bar), ["work-a"])
        self.assertEqual(bar.error, "tmux down")

    def test_selection_stays_on_the_same_record_and_reorders_on_refresh(self):
        self.alive("work-a")
        self.alive("work-b")
        bar = sidebar.Sidebar(self.root, self.viewer)
        bar.select(self.ids(bar).index("work-a"))
        self.assertEqual(bar.selected()["record"]["id"], "work-a")
        self.kill("work-b")          # work-b -> Exited (tier 1), moves ahead of work-a
        with self.clock() as now:
            now.advance(5)
            drive(bar, ("z",))
            now.advance(40)
            drive(bar, ("z",))
        self.assertEqual(self.state_of(bar, "work-b"), "Exited")
        self.assertLess(self.ids(bar).index("work-b"), self.ids(bar).index("work-a"))
        self.assertEqual(bar.selected()["record"]["id"], "work-a",
                         "selection must stay on the same full record ID across a reorder")

    # -- Failure outcomes: distinct per-row behaviour preserved --------------
    def test_status_all_unreachable_server_reports_the_same_outcome_as_per_row(self):
        self.alive("work-a")
        stderr = "no server running on /tmp/x (No such file or directory)"
        with self.batch_read(stderr=stderr) as state:
            with self.assertRaises(ValueError) as raised:
                sessions.status_all(self.root, ["work-a", "work-b", "work-c"])
        self.assertEqual(state["n"], 1,
                         "an unreachable server is reported once per batched read")
        self.assertIn("no server running", str(raised.exception),
                      "the batched read must preserve the per-row unreachable outcome")

    def test_status_all_no_match_read_is_not_started(self):
        results = sessions.status_all(self.root, ["work-a", "work-b", "work-c"])
        self.assertEqual(results, {w: (None, sessions.NOT_STARTED, "") for w in results},
                         "a read with no matching pane is Not started for every ID")

    def _operator_cli(self, *args, fail_list_panes=False, ok=True):
        """Run the installed gmap CLI in-process with the tmux boundary caged.

        If `fail_list_panes` is set, every list-panes call fails with a
        non-"no server running" error; every other tmux call is passed
        through to the real private-socket server.
        """
        real = subprocess.run
        def spy(*args, **kwargs):
            command = args[0] if args else kwargs.get("args")
            if fail_list_panes and command and str(command[0]).endswith("tmux") and \
                    "list-panes" in [str(part) for part in command]:
                return subprocess.CompletedProcess(command, 1, "", "tmux: protocol error")
            return real(*args, **kwargs)
        out, err = io.StringIO(), io.StringIO()
        with patch("subprocess.run", side_effect=spy), \
                patch.object(sys, "argv", ["gmap", *args]), \
                patch("os.getcwd", return_value=str(self.root)), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main()
        self.assertEqual(code, 0 if ok else 1, err.getvalue() + out.getvalue())
        return err.getvalue() + out.getvalue()

    def test_operator_status_path_reports_list_panes_failure_without_traceback(self):
        output = self._operator_cli("status", "work-a", fail_list_panes=True, ok=False)
        self.assertIn("protocol error", output)
        self.assertNotIn("Traceback", output, "the operator path must report, not crash")

    def test_operator_list_path_reports_list_panes_failure_without_traceback(self):
        output = self._operator_cli("list", fail_list_panes=True, ok=False)
        self.assertIn("protocol error", output)
        self.assertNotIn("Traceback", output, "the operator path must report, not crash")

    # -- Held-read failure: keep the rows, keep the error, no re-read --------
    def _held_failure(self, open_keys, close_keys):
        self.alive("work-a")
        # The fake clock is created before the real-time waits and patched in
        # around construction, so the reconcile deadline is seeded from this
        # frozen time point while the kill below polls the real tmux state
        # against the real monotonic clock.
        now = FakeClock()
        bar = None
        with self.patched_clock(now):
            bar = sidebar.Sidebar(self.root, self.viewer)
            self.assertEqual(self.state_of(bar, "work-a"), "Alive")
        self.kill("work-a")
        with self.patched_clock(now):
            drive(bar, open_keys)
            now.advance(bar.reconcile_seconds - 1)
            # The configured schedule is anchored at construction, so no
            # automatic read is due yet.
            with patch("gmap.sessions.status_all", side_effect=OSError("tmux down")) as read:
                drive(bar, ("z",))
                self.assertEqual(read.call_count, 0,
                                 "no automatic read is due before the configured boundary")
            now.advance(2)
            with patch("gmap.sessions.status_all", side_effect=OSError("tmux down")) as read:
                drive(bar, ("z",))
                self.assertEqual(read.call_count, 1,
                                 "the held automatic read runs exactly once, when due")
            self.assertEqual(self.state_of(bar, "work-a"), "Alive",
                             "a failed automatic read keeps the previous rows")
            self.assertEqual(bar.error, "tmux down", "the failure is reported")
            with self.batch_read() as state:
                drive(bar, close_keys)
            self.assertEqual(state["n"], 0, "closing the modal applies nothing: no second read")
            self.assertEqual(bar.error, "tmux down",
                             "closing the modal does not clear the reported error")

    def test_held_failure_keys_panel(self):
        self._held_failure(("?",), ("?",))

    def test_held_failure_picker(self):
        self._held_failure(("n",), (27,))

    def test_reconciled_dataset_stays_authoritative_across_the_active_filter(self):
        self.alive("work-a")
        bar = sidebar.Sidebar(self.root, self.viewer)
        self.assertIn("work-a", self.ids(bar))
        self.assertIn("work-b", [r["record"]["id"] for r in bar.all_rows])
        self.assertNotIn("work-b", self.ids(bar), "Not started is hidden by the active filter")
        self.alive("work-b")   # the hidden row gains a real session externally
        self.kill("work-a")
        with self.clock() as now:
            now.advance(5)
            drive(bar, ("z",))
            now.advance(40)
            drive(bar, ("z",))
        self.assertEqual(self.state_of(bar, "work-a"), "Exited")
        self.assertEqual(self.state_of(bar, "work-b"), "Alive",
                         "a visible-rows-only batched read would never see the hidden row")
        self.assertIn("work-b", self.ids(bar),
                      "reconciliation changed the hidden row from filtered-out to shown")
        self.assertIn("work-b", [r["record"]["id"] for r in bar.all_rows],
                      "reconciliation keeps the full selected dataset authoritative")
