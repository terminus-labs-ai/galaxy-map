"""H1/J2 filter journey: installed CLI, real curses/PTY/private tmux."""
import json
import os
from pathlib import Path
import subprocess
import sys

from tests.fixtures import Fixture, back_to_sidebar
from tests.e2e import test_spectre_choice as terminal
from gmap import sessions


class ActiveFilterJourneys(Fixture):
    # Reuse the established read-only PTY helpers; no inherited legacy tests.
    pty = terminal.SpectreChoiceJourneys.pty
    until = terminal.SpectreChoiceJourneys.until
    exited = terminal.SpectreChoiceJourneys.exited
    sidebar_pane = terminal.SpectreChoiceJourneys.sidebar_pane
    screen = terminal.SpectreChoiceJourneys.screen
    state = terminal.SpectreChoiceJourneys.state
    writes = terminal.SpectreChoiceJourneys.writes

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

    def tearDown(self):
        destination = os.environ.get("GMAP_E2E_ARTIFACT_DIR")
        if destination:
            for index, output in enumerate(self.outputs):
                (Path(destination) / f"{self._testMethodName}-{index}.pty").write_bytes(output)
        super().tearDown()

    def assert_view(self, mode, present, absent=()):
        def complete():
            text = self.screen()
            lines = text.splitlines()
            return text if (lines and mode in lines[0] and
                            all(title in text for title in present) and
                            all(title not in text for title in absent)) else None
        text = self.until(complete, mode + " filtered work")
        destination = os.environ.get("GMAP_E2E_ARTIFACT_DIR")
        if destination:
            (Path(destination) / f"{self._testMethodName}-{mode}.txt").write_text(text)
        return text

    def test_j2_active_states_toggle_and_restart_returns_active(self):
        self.data["records"].append(dict(id="work-d", title="Ended D", status="open",
                                         labels=["gmap:show", "project:a"]))
        self.save()
        self.cli("start", "work-a", "--harness", "claude")
        alive = sessions.inspect(self.root, "work-a")
        self.wait_output(alive, "NATIVE")
        self.cli("start", "work-d", "--harness", "claude")
        exited = sessions.inspect(self.root, "work-d")
        self.wait_output(exited, "NATIVE")
        sessions.tmux("send-keys", "-t", exited["pane"], "quit", "Enter")
        self.until(lambda: sessions.inspect(self.root, "work-d")["state"] == "Exited",
                   "owned native exited")
        exited = sessions.inspect(self.root, "work-d")
        sessions.tmux("new-session", "-d", "-s", sessions.identity(self.root, "work-b"),
                      "sleep", "600")
        self.assertEqual(sessions.status(self.root, "work-b")[1], "Unknown")
        self.data["records"].append(dict(id="work-e", title="Unstarted E", status="in_progress",
                                         labels=["gmap:show", "project:a"]))
        self.save()
        before = (self.root / "data.json").read_text()
        pid, fd = self.pty()
        active = ("Current A", "Current B", "Ended D")
        hidden = ("Unstarted E", "Hidden idea")
        text = self.assert_view("active", active, hidden)
        for title, glyph in (("Current A", "▶"), ("Current B", "?"), ("Ended D", "■")):
            self.assertTrue(any(title in line and glyph in line for line in text.splitlines()), title)
        os.write(fd, b"a")
        self.assert_view("show", (*active, "Unstarted E"), ("Hidden idea",))
        os.write(fd, b"aa")  # all -> open -> active
        self.assert_view("active", active, hidden)
        os.write(fd, b"a")
        self.assert_view("show", (*active, "Unstarted E"), ("Hidden idea",))
        os.write(fd, b"q")
        self.exited(pid)
        reopened, new_fd = self.pty()
        self.assert_view("active", active, hidden)
        self.assertEqual((self.root / "data.json").read_text(), before)
        self.assertEqual(self.writes(), [])
        self.assertEqual(sessions.inspect(self.root, "work-a"), alive)
        self.assertEqual(sessions.inspect(self.root, "work-d"), exited)
        os.write(new_fd, b"q")
        self.exited(reopened)

    def test_j2_empty_active_picker_launch_survives_filtered_refresh(self):
        before = json.loads((self.root / "data.json").read_text())
        pid, fd = self.pty()
        self.assert_view("active", ("No active work. a: show / open",),
                         ("Current A", "Current B", "Hidden idea"))
        # Refresh leaves selected Not started records hidden; picker remains usable.
        os.write(fd, b"r")
        self.assert_view("active", ("No active work. a: show / open",), ("Current A",))
        os.write(fd, b"n")
        self.state("New: topic")
        os.write(fd, b"\r")
        self.state("New: record")
        os.write(fd, b"Hidden idea")
        self.until(lambda: "work-c Hidden idea" in self.screen() and
                   "work-a Current A" not in self.screen(), "picker record")
        os.write(fd, b"\r")
        self.state("New: harness")
        os.write(fd, b"c")
        def started():
            work = sessions.inspect(self.root, "work-c")
            return work if work and work["state"] == "Alive" else None
        work = self.until(started, "filtered record launches after selection refresh")
        self.wait_output(work, "NATIVE")
        back_to_sidebar(self.root)
        self.assertEqual(work["harness"], "claude")
        self.assertIn(str(self.root / "a"), sessions.output(work).replace("\n", ""))  # Long paths wrap.
        self.assert_view("active", ("Hidden idea",), ("Current A", "Current B"))
        expected = json.loads(json.dumps(before))
        expected["records"][2]["labels"].append("gmap:show")
        self.assertEqual(json.loads((self.root / "data.json").read_text()), expected)
        self.assertEqual(self.writes(), [["--sandbox", "--db", str(self.root / ".beads"),
                                         "--json", "update", "work-c", "--add-label", "gmap:show"]])
        os.write(fd, b"r")
        self.assert_view("active", ("Hidden idea",), ("Current A", "Current B"))
        self.until(lambda: "starting…" not in self.screen(), "starting row cleared")
        os.write(fd, b"s")
        text = self.state("Spectre: Choose agent")
        self.assertIn("work-c Hidden idea", text.splitlines()[1])
        os.write(fd, b"\x1b")
        self.assert_view("active", ("Hidden idea",))
        os.write(fd, b"c")
        self.assert_view("active", ("Hidden idea",))
        self.assertEqual(sessions.inspect(self.root, "work-c"), work)
        self.assertEqual(self.writes(), [["--sandbox", "--db", str(self.root / ".beads"),
                                         "--json", "update", "work-c", "--add-label", "gmap:show"]])
        os.write(fd, b"q")
        self.exited(pid)
