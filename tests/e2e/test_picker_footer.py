"""J1: installed gmap, real curses/private tmux, rooted/native substitutes."""
import fcntl
import json
import os
import struct
import subprocess
import termios
import threading
import time
import warnings

from tests.fixtures import Fixture, back_to_sidebar
from gmap import sessions


class PickerFooterJourney(Fixture):
    def setUp(self):
        super().setUp()
        self.data = dict(records=[], wisps=[])
        self.save()
        (self.root / "b/.gmap.yaml").unlink()
        self.mapping = (self.root / "a/.gmap.yaml").read_text()
        self.frontend = sessions.identity(self.root, "\0sidebar")
        subprocess.run(["tmux", "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
                        "new-session", "-d", "-s", "fixture-survivor", "sleep", "600"],
                       check=True, timeout=10)
        self.executable("claude", '''import json, os, pathlib, sys
entry = dict(argv=sys.argv, cwd=os.getcwd(), pid=os.getpid())
with (pathlib.Path.cwd().parent / "native.jsonl").open("a") as log:
    log.write(json.dumps(entry) + "\\n")
print("NATIVE READY", flush=True)
for line in sys.stdin:
    print("USER:" + line.strip(), flush=True)
''')

    def frontend_pty(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
            os.chdir(self.root)
            os.execve(self.gmap, [self.gmap], self.env)
        self.transcript = bytearray()

        def drain():
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                self.transcript.extend(chunk)
        threading.Thread(target=drain, daemon=True).start()

        def stop():
            try:
                os.kill(pid, 15)
                os.waitpid(pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            os.close(fd)
        self.addCleanup(stop)
        return pid, fd

    def until(self, check, description, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                found = check()
            except (ValueError, FileNotFoundError, json.JSONDecodeError):
                found = None
            if found:
                return found
            time.sleep(.04)
        self.fail(f"timed out: {description}; PTY={bytes(self.transcript)!r}")

    def screen(self):
        pane = sessions.tmux("list-panes", "-t", "=" + self.frontend,
                             "-F", "#{pane_id}").splitlines()[0]
        return sessions.tmux("capture-pane", "-p", "-t", pane)

    def state(self, heading):
        def ready():
            text = self.screen()
            return text if text and text.splitlines()[0].startswith(heading) else None
        return self.until(ready, heading)

    def footer_has(self, text, *patterns, lines=1):
        # Read actual bottom pane rows, never production constants/body help.
        footer = " ".join(text.splitlines()[-lines:]).lower()
        for pattern in patterns:
            self.assertRegex(footer, pattern)
        self.assertTrue(all(len(line) <= 57 for line in text.splitlines()[-lines:]))

    def durable(self):
        return json.loads((self.root / "data.json").read_text())

    def calls(self):
        return [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]

    def test_empty_topic_creation_guidance_launch_and_quit_keeps_native_running(self):
        # gmap-92 (FR 28): claude without injection, so its launch argv stays bare.
        config = os.path.join(self.temp.name, "config")
        os.makedirs(os.path.join(config, "gmap"))
        with open(os.path.join(config, "gmap", "config.toml"), "w") as file:
            file.write('[harness.claude]\ninject = "none"\n[harness.codex]\n[harness.spectre]\n')
        os.environ["XDG_CONFIG_HOME"] = self.env["XDG_CONFIG_HOME"] = config
        sessions.tmux("set-environment", "-g", "XDG_CONFIG_HOME", config)  # The sidebar's env.
        pid, fd = self.frontend_pty()
        work = self.state("Galaxy Map")
        self.footer_has(work, r"enter\s*select", r"n\s*open", r"v\s*details", r"c\s*claude", r"q\s*quit",
                        lines=2)
        self.assertEqual(self.durable(), dict(records=[], wisps=[]))

        os.write(fd, b"n")
        topic = self.state("New: topic")
        self.assertIn("a/", topic)
        self.footer_has(topic, r"j/k", r"arrows|up/down|↑", r"enter", r"esc\s*(cancel|back)")
        os.write(fd, b"\r")
        records = self.state("New: record")
        records = self.until(lambda: (lambda t: t if "No matching records" in t else None)(self.state("New: record")), "record step loaded")
        self.assertIn("No matching records", records)
        self.footer_has(records, r"id", r"title", r"filter", r"j/k", r"arrows|up/down|↑",
                        r"\+\s*create", r"esc\s*back", r"q\s*quit", lines=2)
        self.assertEqual(self.durable()["records"], [])

        os.write(fd, b"+")
        title = self.state("New: title")
        self.footer_has(title, r"printable|type|text", r"backspace", r"enter\s*create",
                        r"esc\s*back", lines=2)
        self.assertNotRegex(" ".join(title.splitlines()[-2:]).lower(), r"q\s*quit")
        name = "First empty topic session"
        os.write(fd, name.encode())
        self.until(lambda: "Title: " + name in self.screen(), "title entered")
        os.write(fd, b"\r")
        harness = self.state("New: harness")
        self.assertIn(name, harness)
        self.footer_has(harness, r"c\s*claude", r"x\s*codex", r"s\s*spectre", r"esc\s*back")
        self.until(lambda: len(self.durable()["records"]) == 1, "created record durable")
        record = self.durable()["records"]
        self.assertEqual(len(record), 1)
        self.assertEqual(record[0], dict(id="new-1", title=name, status="open",
                                       issue_type="task", labels=["project:a", "gmap:show", "gmap:session"]))
        self.assertFalse((self.root / "native.jsonl").exists())

        os.write(fd, b"c")
        normal = self.state("Galaxy Map")
        self.footer_has(normal, r"enter\s*select", r"n\s*open", r"c\s*claude", r"q\s*quit", lines=2)
        def alive():
            session = sessions.inspect(self.root, "new-1")
            return session if session and session["state"] == "Alive" else None
        session = self.until(alive, "native alive")
        self.wait_output(session, "NATIVE READY")
        native_path = self.root / "native.jsonl"
        launches = [json.loads(line) for line in native_path.read_text().splitlines()]
        self.assertEqual(len(launches), 1)
        self.assertEqual(launches[0]["argv"], [str(self.bin / "claude")])
        self.assertEqual(launches[0]["cwd"], str(self.root / "a"))
        self.assertEqual(str(launches[0]["pid"]), session["pid"])
        before_quit = self.durable()
        writes = [call for call in self.calls() if "--readonly" not in call]
        self.assertEqual(writes, [["--sandbox", "--db", str(self.root / ".beads"), "--json",
                                   "create", name, "--id", "a-1", "-t", "task", "-l",
                                   "project:a,gmap:show,gmap:session"]])
        self.assertTrue(all(call[call.index("--db") + 1] == str(self.root / ".beads")
                            for call in self.calls()))
        back_to_sidebar(self.root)
        os.write(fd, b"q")

        def exited():
            child, status = os.waitpid(pid, os.WNOHANG)
            return [os.waitstatus_to_exitcode(status)] if child else None
        self.assertEqual(self.until(exited, "default gmap client exit"), [0])
        self.assertEqual(sessions.inspect(self.root, "new-1"), session)
        os.kill(launches[0]["pid"], 0)
        sessions.tmux("send-keys", "-t", session["pane"], "still-running", "Enter")
        self.wait_output(session, "USER:still-running")
        self.assertEqual(self.durable(), before_quit)
        self.assertEqual(len(self.durable()["records"]), 1)
        self.assertEqual(len(native_path.read_text().splitlines()), 1)
        self.assertEqual((self.root / "a/.gmap.yaml").read_text(), self.mapping)
        names = sessions.tmux("list-sessions", "-F", "#{session_name}").splitlines()
        self.assertNotIn(self.frontend, names)
        self.assertIn("fixture-survivor", names)
