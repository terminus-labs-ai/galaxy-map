"""Slice 1: real installed CLI, curses and private tmux; only bd/native substitutes."""
import fcntl
import json
import os
from pathlib import Path
import re
import struct
import termios
import threading
import time
import warnings

from tests.fixtures import Fixture
from gmap import sessions


def styled_lines(text):
    """Decode a whole capture-pane -e screen into per-line lists of per-character
    (foreground, bold, reverse).  tmux emits SGR as differences from the previous
    cell and carries them across line breaks without a reset, so style state is
    tracked through the whole screen rather than restarted on each line."""
    fg, bold, reverse = None, False, False
    lines, cells = [], []
    for token in re.split(r"(\x1b\[[0-9;]*m|\n)", text):
        if token == "\n":
            lines.append(cells)
            cells = []
        elif token.startswith("\x1b["):
            codes = [int(n or 0) for n in token[2:-1].split(";")]
            while codes:
                code = codes.pop(0)
                if code == 0:
                    fg, bold, reverse = None, False, False
                elif code in (1, 22):
                    bold = code == 1
                elif code in (7, 27):
                    reverse = code == 7
                elif code == 39:
                    fg = None
                elif 30 <= code <= 37:
                    fg = code - 30
                elif 90 <= code <= 97:
                    fg = code - 90 + 8
                elif code == 38 and codes[:1] == [5]:
                    codes.pop(0)
                    fg = codes.pop(0)
        else:
            cells.extend((char, fg, bold, reverse) for char in token)
    return lines + [cells] if cells else lines


class WorkListJourneys(Fixture):
    def setUp(self):
        super().setUp()
        self.env["TERM"] = "xterm-256color"
        os.environ["TERM"] = self.env["TERM"]
        # Three topics: slug fallback, long name, and explicit manifest prefix.
        for folder, name, extra in (("a", "Alpha", ""), ("b", "VeryLongTopicName", ""),
                                    ("c", "Third", "id_prefix: z\n")):
            path = self.root / folder
            path.mkdir(exist_ok=True)
            (path / ".gmap.yaml").write_text(f"label: project:{folder}\nname: {name}\n" + extra)
        entries = [
            ("a-exit", "E", "open", "a", "2026-10-09T18:00:00Z"),
            ("b-unknown", "U", "blocked", "b", "2026-10-09T17:00:00Z"),
            ("a-alive", "Living", "open", "a", "2026-10-09T16:00:00Z"),
            ("z-hook", "Hooked", "hooked", "c", "2026-10-09T15:00:00Z"),
            ("b-progress", "Progress", "in_progress", "b", None),
            ("wrong-7777", "Mismatch", "pinned", "a", "2026-10-09T14:00:00Z"),
            ("z-defer", "Deferred", "deferred", "c", "2026-10-09T13:00:00Z"),
            ("orphan", "Unmapped", "strange", None, "2026-10-09T12:00:00Z"),
            ("a-", "Bare", "open", "a", None),
            ("b-done", "Done", "closed", "b", "2026-10-09T20:00:00Z"),
        ]
        self.data = dict(records=[dict(id=id, title=title, status=status,
                                      labels=["gmap:show"] + ([f"project:{topic}"] if topic else []),
                                      **({"updated_at":stamp} if stamp else {}))
                                  for id, title, status, topic, stamp in entries], wisps=[])
        self.save()
        self.cli("start", "a-alive", "--harness", "claude")
        self.cli("start", "a-exit", "--harness", "claude")
        ended = sessions.inspect(self.root, "a-exit")
        self.wait_output(ended, "NATIVE")
        sessions.tmux("send-keys", "-t", ended["pane"], "quit", "Enter")
        self.until(lambda: sessions.inspect(self.root, "a-exit")["state"] == "Exited", "exited fixture")
        # A foreign real tmux session occupying the record identity must render Unknown.
        sessions.tmux("new-session", "-d", "-s", sessions.identity(self.root, "b-unknown"),
                      "sleep", "600")
        sessions.tmux("set-option", "-g", "default-terminal", "tmux-256color")
        sessions.tmux("set-option", "-g", "assume-paste-time", "0")
        self.frontend = sessions.identity(self.root, "\0sidebar")
        self.output = bytearray()
        self.before = (self.root / "data.json").read_text()

    def until(self, check, description, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                result = check()
            except (ValueError, FileNotFoundError):
                result = None
            if result:
                return result
            time.sleep(.04)
        self.fail(f"timed out: {description}; PTY={bytes(self.output)!r}")

    def open(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            pid, fd = os.forkpty()
        if pid == 0:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
            os.chdir(self.root)
            os.execvpe(self.gmap, [self.gmap], self.env)
        def drain():
            while True:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    return
                if not data:
                    return
                self.output.extend(data)
        threading.Thread(target=drain, daemon=True).start()
        def cleanup():
            try:
                os.kill(pid, 15)
                os.waitpid(pid, 0)
            except (ProcessLookupError, ChildProcessError):
                pass
            os.close(fd)
        self.addCleanup(cleanup)
        self.fd = fd
        def ready():
            rows = sessions.tmux("list-panes", "-s", "-t", "=" + self.frontend,
                                 "-F", "#{pane_id}\t#{pane_start_command}").splitlines()
            panes = [r.split("\t")[0] for r in rows if "gmap.sidebar" in r]
            if len(panes) == 1:
                self.pane = panes[0]
                return "Living" in self.screen() and "active" in self.screen().splitlines()[0]
        self.until(ready, "active work list")
        os.write(self.fd, b"a")
        self.until(lambda: "Bare" in self.screen() and "show" in self.screen().splitlines()[0],
                   "all work list for legacy J1")
        self.assertEqual(sessions.tmux("display-message", "-p", "-t", self.pane,
                                       "#{pane_width}"), "58")

    def screen(self, styled=False):
        text = sessions.tmux("capture-pane", "-p", "-t", self.pane,
                             *(["-e"] if styled else []))
        destination = os.environ.get("GMAP_E2E_ARTIFACT_DIR")
        if destination:
            (Path(destination) / f"{self._testMethodName}-{'styled' if styled else 'plain'}.txt").write_text(text)
        return text

    def rows(self):
        return styled_lines(self.screen(True))[1:11]

    def selected_title(self):
        for row in self.rows():
            if row and row[0][3]:
                return "".join(cell[0] for cell in row)[26:].strip()
        return None

    def test_j1_flat_columns_states_colors_and_priority_without_toggles(self):
        self.open()
        expected = [
            ("  Alpha   ", "■", 3, "○", None, "exit", "E"),
            ("  VeryLon…", "?", 1, "●", 1, "unknown", "U"),
            ("  Alpha   ", "▶", 2, "○", None, "alive", "Living"),
            ("  Third   ", "·", 8, "◇", 6, "hook", "Hooked"),
            ("  VeryLon…", "·", 8, "◐", 6, "progress", "Progress"),
            ("  Alpha   ", "·", 8, "▪", None, "wrong-7777", "Mismatch"),
            ("  Third   ", "·", 8, "‖", 8, "defer", "Deferred"),
            ("  unfiled ", "·", 8, "-", 8, "orphan", "Unmapped"),
            ("  Alpha   ", "·", 8, "○", None, "a-", "Bare"),
        ]
        self.assertNotIn("Done", self.screen())  # closed work without a session
        rows = self.rows()
        self.assertEqual("".join(c[0] for c in rows[len(expected)]).strip(), "")
        rows = rows[:len(expected)]
        for row, (topic, session, sc, bead, bc, short, title) in zip(rows, expected):
            text = "".join(c[0] for c in row)
            self.assertEqual(text[:10], topic)
            self.assertEqual(row[11][:2], (session, sc))
            self.assertEqual(row[13][:2], (bead, bc))
            self.assertEqual(text[15:25], short.ljust(10))
            self.assertEqual(text[26:26 + len(title)], title)
            if title == "Unmapped":
                self.assertEqual(text[26 + len(title):], " (no matching manifest)")
                self.assertTrue(all(c[1] == 8 for c in row[27 + len(title):]))
            self.assertTrue(all(c[1] == 8 for c in row[2:10] + row[15:25]))
            self.assertTrue(all(c[1] is None and c[2] for c in row[26:26 + len(title)]))
        self.assertEqual((self.root / "data.json").read_text(), self.before)
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        self.assertTrue(all("--readonly" in call for call in calls))
        self.assertTrue(all(call[call.index("--db") + 1] == str(self.root / ".beads") for call in calls))
        footer = styled_lines(self.screen(True))[-2]  # The actions line; the harnesses follow.
        self.assertEqual(footer[0][:3], ("E", 2, False))
        self.assertEqual(footer[6][1:3], (None, False))

    def test_o2_refresh_reorder_keeps_selected_full_id(self):
        self.open()
        os.write(self.fd, b"j")
        self.until(lambda: self.selected_title() == "U", "unknown selected")
        # Move the selected b-unknown above Exited without changing its full ID.
        self.data["records"][0]["updated_at"] = "2026-10-09T16:30:00Z"
        self.data["records"][1]["updated_at"] = "2026-10-09T19:00:00Z"
        self.save()
        os.write(self.fd, b"r")
        self.until(lambda: self.selected_title() == "U" and
                   "".join(c[0] for c in self.rows()[0])[26:].strip() == "U", "selection follows full ID to first row")
        os.write(self.fd, b"s")
        self.until(lambda: self.screen().startswith("Spectre: Choose agent"), "identity exposed by chooser")
        self.assertIn("b-unknown U", self.screen().splitlines()[1])
        self.assertNotIn("a-exit", self.screen().splitlines()[1])
        self.assertFalse((self.root / "native.jsonl").exists())

    def test_r6_keys_documents_actions_and_every_icon_with_green_shortcuts(self):
        self.open()
        os.write(self.fd, b"?")
        self.until(lambda: "any other status" in self.screen(), "complete legend")
        plain = self.screen()
        self.assertRegex(plain, r"(?m)^a\s+.*active")
        self.assertRegex(plain, r"(?m)^h\s+.*hide")
        for glyph, label in (("▶", "Running"), ("□", "Idle"), ("!", "Question"), ("■", "Exited"),
                             ("⧗", "Waiting"), ("·", "Not started"),
                             ("?", "Unknown"), ("○", "open"), ("◐", "in_progress"),
                             ("●", "blocked"), ("‖", "deferred"), ("✓", "closed"),
                             ("▪", "pinned"), ("◇", "hooked"), ("-", "any other status")):
            self.assertIn(glyph + " " + label, plain)
        for cells in styled_lines(self.screen(True)):
            if cells and cells[0][0] in ("a", "h") and len(cells) > 10:
                self.assertEqual(cells[0][1:3], (2, False))
                self.assertTrue(all(c[1] is None and not c[2] for c in cells[20:]))
        self.assertEqual((self.root / "data.json").read_text(), self.before)
