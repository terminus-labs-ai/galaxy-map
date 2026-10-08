"""Frontend recovery safety at the tmux process boundary."""
import subprocess
from unittest.mock import patch
from tests.fixtures import Fixture
from gmap import sessions, sidebar


class FrontendLifecycle(Fixture):
    def setUp(self):
        super().setUp()
        self.name = sidebar.frontend_name(self.root)
        self.panes = [dict(window_id="@7", pane_id="%7", pane_dead="0",
                           pane_start_command="sleep 60")]
        self.attached = "0"
        self.failure = None
        self.calls = []
        self.frontend_locked = []
        self.recovery_locked = []
        self.process = self.enterContext(patch("gmap.sidebar.subprocess.run", side_effect=self.tmux))
        self.attach = self.enterContext(patch("gmap.sessions.attach"))

    def locked(self, identity):
        try:
            with sessions.lock(self.root, identity, "busy"):
                return False
        except ValueError:
            return True

    def tmux(self, argv, **kwargs):
        args = argv[3:]  # Fixture always supplies a private -S socket.
        self.calls.append(args)
        op = args[0]
        out = ""
        if op == "list-clients":
            out = ""
        elif op == "list-sessions":
            out = self.name + "\t" + self.attached
        elif op == "list-panes":
            self.frontend_locked.append(self.locked("\0sidebar"))
            self.assertIn("=" + self.name, args)
            fmt = args[args.index("-F") + 1]
            out = "\n".join(self.render(fmt, pane) for pane in self.panes)
        elif op == "new-window":
            self.recovery_locked.append((self.locked("\0sidebar"), self.locked("controller")))
            self.assertTrue(any(a.startswith("=" + self.name) for a in args))
            pane = dict(window_id="@9", pane_id="%9", pane_dead="0",
                        pane_start_command="python -m gmap.sidebar")
            self.panes.append(pane)
            out = self.render(args[args.index("-F") + 1], pane) if "-F" in args else ""
        elif op not in ("select-window", "set-option", "display-message"):
            self.fail("unexpected tmux mutation: " + repr(args))
        if op == self.failure:
            if kwargs.get("check"):
                raise subprocess.CalledProcessError(1, argv, out, "cannot verify fixture")
            return subprocess.CompletedProcess(argv, 1, out, "cannot verify fixture")
        return subprocess.CompletedProcess(argv, 0, out, "")

    @staticmethod
    def render(fmt, pane):
        for key, value in pane.items():
            fmt = fmt.replace("#{" + key + "}", value)
        return fmt

    def operations(self, name):
        return [args for args in self.calls if args[0] == name]

    def assert_untouched(self):
        self.attach.assert_not_called()
        self.assertFalse(self.operations("new-window"))
        self.assertFalse(self.operations("select-window"))

    def test_stale_recovery_holds_frontend_and_root_locks(self):
        sidebar.open_frontend(self.root)
        self.assertEqual(len(self.operations("new-window")), 1)
        self.assertEqual(self.recovery_locked, [(True, True)])
        self.assertEqual(self.operations("select-window")[-1][-1], "@9")
        self.attach.assert_called_once_with("=" + self.name)

    def test_dead_sidebar_is_stale_and_surviving_window_is_preserved(self):
        self.panes.append(dict(window_id="@8", pane_id="%8", pane_dead="1",
                               pane_start_command="python -m gmap.sidebar"))
        survivors = [dict(pane) for pane in self.panes]
        sidebar.open_frontend(self.root)
        self.assertEqual(len(self.operations("new-window")), 1)
        self.assertEqual(self.panes[:2], survivors)
        self.assertEqual(self.operations("select-window")[-1][-1], "@9")

    def test_healthy_sidebar_is_reused_under_frontend_lock(self):
        self.panes[0]["pane_start_command"] = "python -m gmap.sidebar"
        sidebar.open_frontend(self.root)
        self.assertFalse(self.operations("new-window"))
        self.assertTrue(self.frontend_locked and all(self.frontend_locked))
        self.assertEqual(self.operations("select-window")[-1][-1], "@7")

    def test_multiple_living_sidebar_windows_reject_without_mutation(self):
        self.panes = [dict(window_id=w, pane_id=p, pane_dead="0",
                           pane_start_command="python -m gmap.sidebar")
                      for w, p in (("@7", "%7"), ("@8", "%8"))]
        with self.assertRaises(ValueError):
            sidebar.open_frontend(self.root)
        self.assert_untouched()

    def test_attached_frontend_rejects_without_mutation(self):
        self.attached = "1"
        with self.assertRaises(ValueError):
            sidebar.open_frontend(self.root)
        self.assert_untouched()

    def test_held_frontend_lock_rejects_without_mutation(self):
        with sessions.lock(self.root, "\0sidebar", "busy"):
            with self.assertRaises(ValueError):
                sidebar.open_frontend(self.root)
        self.assert_untouched()

    def test_held_root_controller_prevents_stale_recovery(self):
        with sessions.controller(self.root):
            with self.assertRaises(ValueError):
                sidebar.open_frontend(self.root)
        self.assert_untouched()

    def test_verification_errors_fail_closed(self):
        for query in ("list-sessions", "list-panes"):
            with self.subTest(query=query):
                self.failure = query
                self.calls.clear()
                self.attach.reset_mock()
                with self.assertRaises(ValueError):
                    sidebar.open_frontend(self.root)
                self.assert_untouched()
