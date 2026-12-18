import json
import os
import select
import time
from fixtures import Fixture
from gmap import sessions


class InstalledCLI(Fixture):
    def attach(self, work, interactive=True):
        pid, fd = os.forkpty()
        if pid == 0:
            os.chdir(self.root)
            os.execve(self.gmap, [self.gmap, "open", work], self.env)
        self.addCleanup(lambda: os.close(fd))
        try:
            deadline = time.monotonic() + .8
            while time.monotonic() < deadline:
                if select.select([fd], [], [], .05)[0]:
                    os.read(fd, 65536)
                self.assertEqual(os.waitpid(pid, os.WNOHANG), (0, 0),
                                 "open detached before user action")
            if interactive:
                os.write(fd, b"hello\r")
                session = sessions.inspect(self.root, work)
                self.wait_output(session, "USER:hello")
            os.write(fd, b"\x02d")  # The user's native tmux detach.
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                child, status = os.waitpid(pid, os.WNOHANG)
                if child:
                    self.assertEqual(os.waitstatus_to_exitcode(status), 0)
                    return
                if select.select([fd], [], [], .05)[0]:
                    try:
                        os.read(fd, 65536)
                    except OSError:
                        pass
            self.fail("native detach did not return to shell")
        finally:
            try:
                os.kill(pid, 15)
                os.waitpid(pid, 0)
            except ProcessLookupError:
                pass
            except ChildProcessError:
                pass

    def test_two_native_terminals_detach_reopen_exit(self):
        self.assertIn("work-a (Current A)", self.cli("list"))
        for work, harness in (("work-a", "claude"), ("work-b", "codex")):
            self.assertIn("Alive", self.cli("start", work, "--harness", harness, "--no-warmup"))
        first = sessions.inspect(self.root, "work-a")
        second = sessions.inspect(self.root, "work-b")
        for session, folder in ((first, "a"), (second, "b")):
            output = self.wait_output(session, "NATIVE")
            self.assertIn(str(self.root / folder) + " []", output.replace("\n", ""))  # Long paths wrap.
        self.attach("work-a")
        self.attach("work-b")
        self.attach("work-a")
        self.assertEqual(sessions.inspect(self.root, "work-a"), first)
        self.assertEqual(sessions.inspect(self.root, "work-b"), second)
        self.cli("start", "work-a", "--harness", "codex")
        self.assertEqual(sessions.inspect(self.root, "work-a"), first)
        sessions.tmux("send-keys", "-t", first["pane"], "quit", "Enter")
        self.wait_output(first, "USER:quit")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline and sessions.inspect(self.root, "work-a")["state"] != "Exited":
            time.sleep(.03)
        self.assertIn("Exited", self.cli("status", "work-a"))
        self.assertIn("USER:quit", self.cli("status", "work-a"))
        self.attach("work-a", interactive=False)
        self.cli("start", "work-a", "--harness", "claude")
        self.assertEqual(sessions.inspect(self.root, "work-a")["pane"], first["pane"])
        self.assertEqual(sessions.inspect(self.root, "work-b")["state"], "Alive")

    def test_live_wisp_refresh_readonly_and_tracker_failures(self):
        self.data["wisps"] = [dict(id="wisp-live", title="Live only", status="open",
                                 labels=["gmap:show", "project:a"])]
        self.save()
        self.assertIn("wisp-live (Live only)", self.cli())
        self.data["wisps"][0]["title"] = "Changed live title"
        self.save()
        self.assertIn("Changed live title", self.cli("list"))
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        self.assertTrue(all("--readonly" in call and "--sandbox" in call for call in calls))
        self.assertTrue(all(call[call.index("--db")+1] == str(self.root / ".beads") for call in calls))
        self.assertTrue(all(any(command in call for command in ("context", "list", "show")) for call in calls))
        for update in (dict(context="/foreign/.beads"), dict(fail=True)):
            self.data.update(update)
            self.save()
            self.assertIn("tracker:", self.cli("list", ok=False))
        (self.root.parent / ".beads").mkdir()
        (self.root / ".beads").rmdir()
        self.assertIn("tracker:", self.cli("list", ok=False))
        (self.root / ".beads").symlink_to(self.bin, target_is_directory=True)
        self.assertIn("tracker:", self.cli("list", ok=False))

    def test_unfiled_closed_and_terminal_text(self):
        self.records[0]["labels"] = ["gmap:show"]
        self.records[1]["status"] = "closed"
        self.records[1]["title"] = "\x1b[2JTitle"
        self.save()
        self.assertIn("Unfiled", self.cli("list"))
        self.assertNotIn("\x1b", self.cli("list"))
        self.assertIn("Unfiled", self.cli("start", "work-a", "--harness", "claude", ok=False))
        # A closed record no longer reads as selected, so start rejects it as unselected.
        self.assertIn("not selected", self.cli("start", "work-b", "--harness", "codex", ok=False))

    def test_select_adds_only_show_and_unknown_id_fails(self):
        before = dict(self.records[2], labels=list(self.records[2]["labels"]))
        self.assertIn("work-c (Hidden idea)", self.cli("select", "work-c"))
        after = json.loads((self.root / "data.json").read_text())["records"][2]
        self.assertEqual(after, dict(before, labels=before["labels"] + ["gmap:show"]))
        self.assertIn("work-c (Hidden idea)", self.cli("list"))
        self.assertIn("tracker:", self.cli("select", "unknown", ok=False))
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        writes = [call for call in calls if "update" in call]
        self.assertEqual(len(writes), 2)
        for call in writes:
            self.assertNotIn("--readonly", call)
            self.assertIn("--sandbox", call)
            self.assertEqual(call[call.index("--db") + 1], str(self.root / ".beads"))
            self.assertEqual(call[call.index("update") + 2:], ["--add-label", "gmap:show"])
