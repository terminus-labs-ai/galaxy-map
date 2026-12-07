"""J2-J4: real installed CLI/curses/private tmux, rooted bd/native substitutes."""
import fcntl
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys
import termios
import threading
import time
import warnings

from tests.fixtures import Fixture, back_to_sidebar
from gmap import sessions


class SpectreChoiceJourneys(Fixture):
    def setUp(self):
        super().setUp()
        self.source = Path(__file__).resolve().parents[2] / "src"
        self.env["PYTHONPATH"] = str(self.source)
        os.environ["PYTHONPATH"] = str(self.source)
        self.assertEqual(Path(sessions.__file__).resolve(), self.source / "gmap/sessions.py")
        imported = subprocess.run([sys.executable, "-c", "import gmap.cli; print(gmap.cli.__file__)"],
                                  env=self.env, capture_output=True, text=True, check=True)
        self.assertEqual(Path(imported.stdout.strip()).resolve(), self.source / "gmap/cli.py")
        self.assertIn("from gmap.cli import main", Path(self.gmap).read_text())
        subprocess.run(["tmux", "-f", "/dev/null", "-S", self.env["GMAP_TMUX_SOCKET"],
                        "new-session", "-d", "-s", "unrelated", "sleep", "600"],
                       check=True, timeout=10)
        sessions.tmux("set-option", "-g", "assume-paste-time", "0")
        self.frontend = sessions.identity(self.root, "\0sidebar")
        self.outputs = []
        self.original_data = self.durable()
        self.mappings = {p: p.read_text() for p in self.root.glob("*/.gmap.yaml")}
        self.executable("sr2-spectre", '''import json, os, pathlib, sys
entry = dict(argv=sys.argv, cwd=os.getcwd(), pid=os.getpid())
with (pathlib.Path.cwd().parent / "native.jsonl").open("a") as log:
    log.write(json.dumps(entry) + "\\n")
print("NATIVE READY", flush=True)
for line in sys.stdin:
    print("USER:" + line.strip(), flush=True)
''')

    def tearDown(self):
        destination = os.environ.get("GMAP_E2E_ARTIFACT_DIR")
        if destination:
            for i, output in enumerate(self.outputs):
                (Path(destination) / f"{self._testMethodName}-{i}.pty").write_bytes(output)
        super().tearDown()

    def pty(self, tmux_args=None):
        argv = [self.gmap] if tmux_args is None else sessions.command(*tmux_args)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
            os.chdir(self.root)
            os.execvpe(argv[0], argv, self.env)
        output = bytearray()
        self.outputs.append(output)

        def drain():
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                output.extend(chunk)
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

    def until(self, check, what, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
            except (ValueError, FileNotFoundError, json.JSONDecodeError):
                result = None
            if result:
                return result
            time.sleep(.04)
        self.fail(f"timed out: {what}; PTYs={list(map(bytes, self.outputs))!r}")

    def exited(self, pid):
        def check():
            child, status = os.waitpid(pid, os.WNOHANG)
            return [os.waitstatus_to_exitcode(status)] if child else None
        self.assertEqual(self.until(check, "client exits"), [0])

    def sidebar_pane(self):
        rows = sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend,
                             "-F", "#{pane_id}\t#{pane_start_command}").splitlines()
        panes = [row.split("\t")[0] for row in rows if "gmap.sidebar" in row]
        if len(panes) != 1:
            raise ValueError("sidebar not ready")
        return panes[0]

    def screen(self, styled=False):
        args = ["capture-pane", "-p", "-t", self.sidebar_pane()]
        return sessions.tmux(*args, *(["-e"] if styled else []))

    def state(self, heading):
        return self.until(lambda: self.screen() if self.screen().startswith(heading) else None,
                          heading)

    def chooser(self, agent="Miranda"):
        # gmap-48: the chooser lists the discovered roster in sorted order.
        def complete():
            text = self.screen()
            return text if (text.startswith("Spectre: Choose agent") and
                            text.splitlines()[2:7] == ["EDI", "Liara", "Miranda", "Tali", "Vexa"] and
                            "Enter Launch" in text.splitlines()[-1]) else None
        text = self.until(complete, "complete chooser frame")
        self.assertEqual(text.splitlines()[2:7], ["EDI", "Liara", "Miranda", "Tali", "Vexa"])
        footer = text.splitlines()[-1]
        for action in ("Up/Down Choose agent", "Enter Launch", "Esc Back", "q Quit"):
            self.assertIn(action, footer)
        self.assertLessEqual(len(footer), 57)
        # Selection is actual reverse-video rendering, not an inferred launch default.
        return self.until(lambda: re.search(r"\x1b\[[0-9;]*7[0-9;]*m" + agent,
                                           self.screen(styled=True)), "selected " + agent)

    def durable(self):
        return json.loads((self.root / "data.json").read_text())

    def writes(self):
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        self.assertTrue(all(call[call.index("--db") + 1] == str(self.root / ".beads")
                            for call in calls))
        return [call for call in calls if "--readonly" not in call]

    def launches(self):
        path = self.root / "native.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def assert_native(self, work, agent, folder):
        def ready():
            session = sessions.inspect(self.root, work)
            return session if session and session["state"] == "Alive" else None
        session = self.until(ready, work + " alive")
        self.wait_output(session, "NATIVE READY")
        entries = self.until(lambda: [e for e in self.launches()
                                     if e["argv"][-1] == work], "native log " + work)
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["argv"], [str(self.bin / "sr2-spectre"), "--agent", agent,
                                         "--session-id", work])
        self.assertEqual(entry["cwd"], str(self.root / folder))
        self.assertEqual(str(entry["pid"]), session["pid"])
        self.assertEqual(session["harness"], "spectre")
        self.assertEqual(sessions.tmux("display-message", "-p", "-t", session["pane"],
                                       "#{session_name}"), sessions.identity(self.root, work))
        os.kill(entry["pid"], 0)
        return session

    def harness(self, fd):
        os.write(fd, b"n")
        self.state("New: topic")
        os.write(fd, b"\r")
        self.state("New: record")
        os.write(fd, b"Hidden idea")
        self.until(lambda: "work-c Hidden idea" in self.screen() and
                   "work-a Current A" not in self.screen(), "hidden record filtered")
        os.write(fd, b"\r")
        text = self.state("New: harness")
        self.assertIn("work-c Hidden idea", text)
        self.assertIn("s Spectre", text.splitlines()[-1])

    def test_j2_ordinary_default_alternate_and_cancel_are_transient(self):
        pid, fd = self.pty()
        self.state("Galaxy Map")
        os.write(fd, b"a")
        self.until(lambda: "work-a Current A" in self.screen() and
                   "show" in self.screen().splitlines()[0], "all work ready")
        os.write(fd, b"j")  # in_progress work-b precedes open work-a
        self.until(lambda: re.search(r"\x1b\[[0-9;]*7[0-9;]*m[^\n]*work-a",
                                     self.screen(styled=True)), "work-a selected")
        os.write(fd, b"s")
        self.chooser()
        self.assertEqual(self.durable(), self.original_data)
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.launches(), [])
        os.write(fd, b"\x1b")
        text = self.state("Galaxy Map")
        self.assertIn("s Spectre", text.splitlines()[-1])
        self.assertEqual(self.launches(), [])
        self.assertEqual(self.writes(), [])
        os.write(fd, b"s")
        self.chooser()
        os.write(fd, b"\r")
        self.state("Galaxy Map")
        first = self.assert_native("work-a", "miranda", "a")
        back_to_sidebar(self.root)
        os.write(fd, b"j")
        self.until(lambda: "work-b Current B" in self.screen() and
                   re.search(r"\x1b\[[0-9;]*7[0-9;]*m[^\n]*work-b", self.screen(styled=True)),
                   "second work selected")
        os.write(fd, b"s")
        self.chooser()
        for agent in ("Liara", "EDI"):
            os.write(fd, b"\x1bOA")
            self.chooser(agent)
            time.sleep(.15)  # Let the first key draw before the next arrives.
        os.write(fd, b"\r")
        self.state("Galaxy Map")
        # Sorted roster: Miranda up twice selects EDI.
        second = self.assert_native("work-b", "edi", "b")
        back_to_sidebar(self.root)
        before = self.launches()
        os.write(fd, b"s")
        self.chooser()
        os.write(fd, b"\x1b")
        self.state("Galaxy Map")
        self.assertEqual(self.launches(), before)
        self.assertEqual(sessions.inspect(self.root, "work-a"), first)
        self.assertEqual(sessions.inspect(self.root, "work-b"), second)
        self.assertEqual(self.durable(), self.original_data)
        self.assertEqual(self.writes(), [])
        os.write(fd, b"q")
        self.exited(pid)

    def test_j3_picker_cancel_returns_harness_then_confirmation_only_adds_show(self):
        pid, fd = self.pty()
        self.state("Galaxy Map")
        self.harness(fd)
        os.write(fd, b"s")
        self.chooser()
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.durable(), self.original_data)
        os.write(fd, b"\x1b")
        text = self.state("New: harness")
        self.assertIn("s Spectre", text.splitlines()[-1])
        self.assertEqual(self.launches(), [])
        self.assertEqual(self.writes(), [])
        os.write(fd, b"s")
        self.chooser()
        os.write(fd, b"\r")
        self.state("Galaxy Map")
        self.assert_native("work-c", "miranda", "a")
        back_to_sidebar(self.root)
        expected = json.loads(json.dumps(self.original_data))
        expected["records"][2]["labels"].append("gmap:show")
        self.assertEqual(self.durable(), expected)
        self.assertEqual(self.writes(), [["--sandbox", "--db", str(self.root / ".beads"),
                                         "--json", "update", "work-c", "--add-label", "gmap:show"]])
        os.write(fd, b"q")
        self.exited(pid)

    def test_j4_cli_default_explicit_and_different_agent_reuses_original_native(self):
        for work, agent, folder, options in (("work-a", "miranda", "a", ()),
                                            ("work-b", "edi", "b", ("--agent", "edi"))):
            with self.subTest(work=work):
                self.cli("start", work, "--harness", "spectre", *options)
                original = self.assert_native(work, agent, folder)
                before = self.launches()
                self.cli("start", work, "--harness", "spectre", "--agent", "tali")
                self.assertEqual(sessions.inspect(self.root, work), original)
                self.assertEqual(self.launches(), before)
                sessions.tmux("send-keys", "-t", original["pane"], "preserved", "Enter")
                self.wait_output(original, "USER:preserved")
                self.assertEqual(self.durable(), self.original_data)
                self.assertEqual(self.writes(), [])

    def test_j8_discovered_roster_chooses_sorted_agents_and_rejects_undiscovered(self):
        # AC 1: the chooser lists the discovered roster in sorted order, base
        # excluded, and Enter launches sr2-spectre --agent <stem> --session-id <work id>.
        pid, fd = self.pty()
        self.state("Galaxy Map")
        os.write(fd, b"a")
        self.until(lambda: "work-a Current A" in self.screen() and
                   "show" in self.screen().splitlines()[0], "all work ready")
        os.write(fd, b"s")
        text = self.state("Spectre: Choose agent")
        self.assertEqual(text.splitlines()[2:7],
                         ["EDI", "Liara", "Miranda", "Tali", "Vexa"])
        self.assertEqual(self.launches(), [])
        self.assertEqual(self.writes(), [])
        os.write(fd, b"\r")  # The default selection is Miranda; the selected
        # row is work-b (in_progress sorts first), as j2 establishes.
        self.state("Galaxy Map")
        self.assert_native("work-b", "miranda", "b")
        back_to_sidebar(self.root)
        os.write(fd, b"j")  # Move the selection to work-a, as j2 does.
        self.until(lambda: "work-a Current A" in self.screen() and
                   re.search(r"\x1b\[[0-9;]*7[0-9;]*m[^\n]*work-a",
                             self.screen(styled=True)), "second work selected")
        os.write(fd, b"s")
        self.chooser()
        os.write(fd, b"\x1bOB")  # Down from Miranda selects Tali.
        os.write(fd, b"\r")
        self.state("Galaxy Map")
        self.assert_native("work-a", "tali", "a")
        back_to_sidebar(self.root)
        # The sidebar holds the root controller, so a CLI start is rejected
        # while it runs; the launches stay untouched either way.
        self.cli("start", "work-a", "--harness", "spectre", "--agent", "diego", ok=False)
        self.assertEqual(len(self.launches()), 2)
        os.write(fd, b"q")
        self.exited(pid)
        # With the sidebar gone, the undiscovered name is rejected by discovery.
        self.assertIn("agent must be supported", self.cli("start", "work-a", "--harness",
                                                          "spectre", "--agent", "diego", ok=False))
        self.assertEqual(len(self.launches()), 2)

    def test_j9_missing_agents_dir_shows_one_message_and_touches_nothing(self):
        # AC 4: empty chooser, Enter does not launch and writes no label.
        # A short fixed SR2_HOME keeps the drawn message whole on the 58-cell
        # sidebar whatever TMPDIR is.
        absent = Path("/nonexistent-gmap-sr2")
        self.assertFalse(absent.exists())
        self.env["SR2_HOME"] = str(absent)
        os.environ["SR2_HOME"] = self.env["SR2_HOME"]
        directory = str(absent / "agents")
        self.assertLess(len(f"spectre: no agents in {directory}"), 58)
        pid, fd = self.pty()
        self.state("Galaxy Map")
        os.write(fd, b"a")
        self.until(lambda: "work-a Current A" in self.screen() and
                   "show" in self.screen().splitlines()[0], "all work ready")
        os.write(fd, b"s")
        text = self.state("Spectre: Choose agent")
        self.assertEqual(text.splitlines()[2], f"spectre: no agents in {directory}")
        os.write(fd, b"\r")
        # Enter on the empty chooser reports the message and stays put: no
        # launch, no selection-label write, no return to the work list.
        text = self.state("Spectre: Choose agent")
        self.assertEqual(text.splitlines()[2], f"spectre: no agents in {directory}")
        self.assertEqual(self.launches(), [])
        self.assertEqual(self.writes(), [])
        self.assertEqual(self.durable(), self.original_data)
        self.assertIsNone(sessions.inspect(self.root, "work-a"))
        os.write(fd, b"q")
        self.exited(pid)

    def chooser_quit(self, picker):
        self.cli("start", "work-a", "--harness", "spectre")
        work = self.assert_native("work-a", "miranda", "a")
        unrelated_pid, _ = self.pty(["attach-session", "-t", "=unrelated"])
        def clients(target):
            return sessions.tmux("list-clients", "-t", target, "-F",
                                 "#{client_tty}\t#{client_pid}").splitlines()
        unrelated = self.until(lambda: clients("=unrelated"), "unrelated client attached")
        pid, fd = self.pty()
        self.state("Galaxy Map")
        self.until(lambda: "work-a" in self.screen(), "rows loaded")
        pane = self.sidebar_pane()
        window = sessions.tmux("display-message", "-p", "-t", pane, "#{window_id}")
        extra = sessions.tmux("new-window", "-P", "-F", "#{window_id}", "-t",
                              "=" + self.frontend + ":", "sleep", "600")
        def extra_rows():
            return sessions.tmux("list-panes", "-t", extra, "-F",
                                 "#{window_id}\t#{pane_id}\t#{pane_pid}\t#{pane_start_command}")
        before = extra_rows()
        sessions.tmux("select-window", "-t", window)
        sessions.tmux("select-pane", "-t", pane)
        if picker:
            self.harness(fd)
        os.write(fd, b"s")
        self.chooser()
        launches = self.launches()
        os.write(fd, b"q")
        self.exited(pid)
        self.assertEqual(clients("=" + self.frontend), [])
        self.until(lambda: sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend,
                                        "-F", "#{pane_id}").splitlines() ==
                   [before.split("\t")[1]], "only extra pane survives")
        self.assertEqual(extra_rows(), before)
        os.kill(int(before.split("\t")[2]), 0)
        self.assertEqual(clients("=unrelated"), unrelated)
        os.kill(unrelated_pid, 0)
        self.assertEqual(sessions.inspect(self.root, "work-a"), work)
        os.kill(int(work["pid"]), 0)
        sessions.tmux("send-keys", "-t", work["pane"], "after-q", "Enter")
        self.wait_output(work, "USER:after-q")
        self.assertEqual(self.launches(), launches)
        self.assertEqual(self.durable(), self.original_data)
        self.assertEqual(self.writes(), [])
        self.assertEqual({p: p.read_text() for p in self.mappings}, self.mappings)
        with sessions.controller(self.root):
            pass

    def test_ordinary_chooser_q_detaches_preserving_extra_work_and_unrelated_client(self):
        self.chooser_quit(False)

    def test_picker_chooser_q_detaches_preserving_extra_work_and_unrelated_client(self):
        self.chooser_quit(True)
