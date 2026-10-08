"""busy_message multi-client and no-server branches at the subprocess boundary."""
from unittest import TestCase
from unittest.mock import patch
import shlex
import subprocess
import tests.fixtures  # noqa: F401  # Keeps standalone layer discovery working.
from gmap import sidebar

BUSY = "controller: another gmap sidebar is open for this root"


class BusyMessage(TestCase):
    def setUp(self):
        self.socket = "/tmp/gmap test/tmux.sock"
        patcher = patch.dict("os.environ", {"GMAP_TMUX_SOCKET": self.socket})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.run = self.enterContext(patch("gmap.sidebar.subprocess.run"))

    def result(self, returncode=0, stdout="", stderr=""):
        self.run.return_value = subprocess.CompletedProcess(
            ["fake-query"], returncode, stdout, stderr)
        return sidebar.busy_message("gmap-frontend")

    def query(self):
        self.assertEqual(self.run.call_count, 1, "detach commands must never run")
        return self.run.call_args

    def call(self, argv, **kwargs):
        self.run.assert_called_once_with(argv, capture_output=True, text=True, **kwargs)

    def test_query_targets_only_the_named_frontend(self):
        self.result()
        (argv,), kwargs = self.query()
        self.assertEqual(argv, ["tmux", "-S", self.socket, "list-clients", "-t",
                                "=gmap-frontend", "-F", "#{client_tty}"])
        self.assertEqual(kwargs, dict(capture_output=True, text=True, timeout=10))

    def test_multiple_clients_join_quoted_detach_commands_in_order(self):
        message = self.result(stdout="/dev/pts/1\n/dev/pts/3\n\n/dev/pts/2\n")
        ttys = ["/dev/pts/1", "/dev/pts/3", "/dev/pts/2"]
        self.assertNotIn("\n\n", message)
        detach = "; ".join(shlex.join(["tmux", "-S", self.socket, "detach-client",
                                       "-t", tty]) for tty in ttys)
        self.assertEqual(
            message,
            f"{BUSY} (client {', '.join(ttys)}); to take over run: {detach}, then rerun gmap")
        self.query()

    def test_ttys_needing_shell_quoting_are_quoted_in_message_and_command(self):
        with patch.dict("os.environ", {"GMAP_TMUX_SOCKET": "/tmp/we ird's sock"}):
            message = self.result(stdout="/dev/pts/a b\n/dev/pts/c'd\n")
        self.assertIn("(client /dev/pts/a b, /dev/pts/c'd)", message)
        self.assertIn("tmux -S '/tmp/we ird'\"'\"'s sock' detach-client -t '/dev/pts/a b'",
                      message)
        self.assertIn("detach-client -t '/dev/pts/c'\"'\"'d'", message)
        self.query()

    def test_generic_text_for_empty_client_list(self):
        self.assertEqual(self.result(stdout="\n\n"), BUSY)
        self.query()

    def test_generic_text_when_no_server_despite_misleading_stdout(self):
        self.assertEqual(
            self.result(1, "/dev/pts/stale\n",
                        "no server running on /tmp/tmux-1000/default\n"),
            BUSY)
        self.query()

    def test_generic_text_on_other_list_clients_failure_with_misleading_stdout(self):
        self.assertEqual(
            self.result(2, "/dev/pts/stale\n/dev/pts/staler\n", "can't find session\n"),
            BUSY)
        self.query()

