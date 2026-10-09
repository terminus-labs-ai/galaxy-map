"""Persistent curses sidebar composed beside native tmux work terminals."""
from contextlib import ExitStack
import curses
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import textwrap
import time
from gmap import mapping, sessions, tracker

WIDTH = 58
GRAY = 8  # Color 8 on 16+ color terminals; A_DIM below that (FR 7).
TOPIC_CELLS = 10
SESSION_ICONS = {"Alive": ("▶", curses.COLOR_GREEN), "Exited": ("■", curses.COLOR_YELLOW),
                 sessions.NOT_STARTED: ("·", GRAY), sessions.UNKNOWN: ("?", curses.COLOR_RED)}
BEAD_ICONS = {"open": ("○", None), "in_progress": ("◐", curses.COLOR_CYAN),
              "blocked": ("●", curses.COLOR_RED), "deferred": ("‖", GRAY),
              "closed": ("✓", GRAY), "pinned": ("▪", None), "hooked": ("◇", curses.COLOR_CYAN)}
HELP = "Enter open n New c Claude x Codex s Spectre ? Keys q Quit"
PICKER_HELP = {
    "topic": ["j/k, arrows move  Enter Choose  Esc Cancel  q Quit"],
    "record": ["Other text filters ID/title; Backspace edits",
               "j/k, arrows  Enter Choose  + Create  Esc Back  q Quit"],
    "title": ["Type printable text (including q); Backspace edits",
              "Enter Create  Esc Back"],
    "harness": ["c Claude  x Codex  s Spectre  Esc Back  q Quit"],
}
KEYS = ["Keys (? or Esc closes)",
        "j/k, arrows, click  select work",
        "Enter               focus its terminal",
        "Ctrl-b ; or click   back to this sidebar",
        "Ctrl-b Ctrl-b       send Ctrl-b to work terminal",
        "Ctrl-b 0            recover sidebar window",
        "c / x / s           start Claude / Codex / Spectre",
        "n                   pick topic and work to start",
        "r                   refresh",
        "q                   quit sidebar; work runs",
        "",
        "Icons  ▶ Alive  ■ Exited  · Not started  ? Unknown",
        "       ○ open  ◐ in_progress  ● blocked",
        "       ‖ deferred  ✓ closed  ▪ pinned",
        "       ◇ hooked  - any other status"]
AGENT_HELP = ["Up/Down Choose agent  Enter Launch  Esc Back  q Quit"]
PLACEHOLDER = [sys.executable, "-c",
               "import sys, time; print(sys.argv[1], flush=True); time.sleep(1e9)"]


def frontend_name(root):
    return sessions.identity(root, "\0sidebar")


def open_frontend(root):
    """Reuse a living sidebar or create one without replacing surviving windows."""
    name = frontend_name(root)
    busy = busy_message(name)
    with sessions.lock(root, "\0sidebar", busy) as fd:
        listed = subprocess.run(sessions.command("list-sessions", "-F",
                                                 "#{session_name}\t#{session_attached}"),
                                capture_output=True, text=True, timeout=10)
        if listed.returncode and not any(message in listed.stderr for message in
                                         ("no server running", "No such file")):
            raise ValueError("tmux: cannot verify frontend: " + listed.stderr.strip())
        rows = listed.stdout.splitlines() if listed.returncode == 0 else []
        if any(len(row.split("\t")) != 2 for row in rows):
            raise ValueError("tmux: cannot verify frontend sessions")
        attached = dict(row.split("\t") for row in rows).get(name)
        if attached not in (None, "0"):
            raise ValueError(busy)
        window = select_sidebar(name) if attached is not None else None
        if window is None:
            with sessions.controller(root):
                size = shutil.get_terminal_size()
                env = [item for key in ("PATH", "PYTHONPATH", "GMAP_TMUX_SOCKET")
                       if key in os.environ for item in ("-e", key + "=" + os.environ[key])]
                if attached is None:
                    sessions.tmux("new-session", "-d", "-s", name, "-c", str(root),
                                  "-x", str(size.columns), "-y", str(size.lines), *env,
                                  sys.executable, "-m", "gmap.sidebar", "--startup")
                    # Session-scoped options only; user key bindings stay untouched.
                    sessions.tmux("set-option", "-t", name, "mouse", "on")
                    if os.environ.get("TMUX"):
                        sessions.tmux("set-option", "-t", name, "detach-on-destroy", "off")
                else:
                    sessions.tmux("new-window", "-d", "-t", "=" + name + ":", "-c", str(root),
                                  *env, sys.executable, "-m", "gmap.sidebar", "--startup")
            if select_sidebar(name) is None:
                raise ValueError("tmux: cannot verify created sidebar")
        # The exec'd tmux client inherits the lock and holds it while attached.
        os.set_inheritable(fd, True)
        sessions.attach("=" + name)


def busy_message(name):
    """Return the sidebar-busy rejection, naming attached client ttys and the detach command that frees the sidebar."""
    listed = subprocess.run(sessions.command("list-clients", "-t", "=" + name, "-F", "#{client_tty}"),
                            capture_output=True, text=True, timeout=10)
    ttys = [tty for tty in listed.stdout.splitlines() if tty] if listed.returncode == 0 else []
    busy = "controller: another gmap sidebar is open for this root"
    if not ttys:
        return busy
    commands = "; ".join(shlex.join(sessions.command("detach-client", "-t", tty)) for tty in ttys)
    return f"{busy} (client {', '.join(ttys)}); to take over run: {commands}, then rerun gmap"


def select_sidebar(name):
    """Select the unique living sidebar window, returning its ID when present."""
    rows = sessions.tmux("list-panes", "-s", "-t", "=" + name, "-F",
                         "#{window_id}\t#{pane_dead}\t#{pane_start_command}").splitlines()
    panes = [row.split("\t", 2) for row in rows]
    if not panes or any(len(row) != 3 or row[1] not in ("0", "1") for row in panes):
        raise ValueError("tmux: cannot verify frontend panes")
    windows = {window for window, dead, command in panes
               if dead == "0" and "gmap.sidebar" in command}
    if len(windows) > 1:
        raise ValueError("tmux: multiple living sidebar windows")
    if windows:
        window = windows.pop()
        sessions.tmux("select-window", "-t", window)
        return window
    return None


def detach_frontend(root):
    """Detach the sole client of this exact frontend, never the nested viewer."""
    name = frontend_name(root)
    clients = sessions.tmux("list-clients", "-t", "=" + name, "-F", "#{client_tty}").splitlines()
    if len(clients) > 1:
        raise ValueError("tmux: cannot identify the current frontend client")
    if clients:
        sessions.tmux("detach-client", "-t", clients[0])


def nested(*args):
    """A native tmux client for the viewer pane, on the sidebar's own server."""
    socket = os.environ.get("TMUX", "").split(",")[0]
    base = ["tmux", "-S", socket] if socket else sessions.command()
    return ["/usr/bin/env", "-u", "TMUX", *base, *args]


def short_id(work_id, folder):
    """Strip exactly one matching '<prefix>-' with a non-empty remainder (FR 5)."""
    if folder is None:
        return work_id
    prefix = folder.get("id_prefix")
    if not prefix:
        label = folder.get("label", "")
        prefix = label[len("project:"):] if label.startswith("project:") else None
    if prefix and work_id.startswith(prefix + "-") and len(work_id) > len(prefix) + 1:
        return work_id[len(prefix) + 1:]
    return work_id


def tier(row):
    """Priority tier (FR 8): 1 needs Diego now, 4 is closed."""
    if row["state"] in (sessions.UNKNOWN, "Exited"):
        return 1
    if row["state"] == "Alive" or row["record"]["status"] in ("in_progress", "hooked"):
        return 2
    if row["record"]["status"] == "closed":
        return 4
    return 3


def work_key(row):
    record = row["record"]
    # Descending updated_at via per-character complements: longer timestamps sort first,
    # and the empty key of a missing timestamp compares last in its tier.
    return (tier(row), tuple(-ord(c) for c in record.get("updated_at", "")), record["id"])


def work_rows(root, records, folders):
    """One flat list of record rows; tiers depend on session state, so rows are
    priority-sorted after the session probe (FR 1, FR 8)."""
    rows = []
    for record in records:
        folder, reason = mapping.mapped(record, folders)
        rows.append(dict(record=record, folder=folder, reason=reason,
                         session=None, state=sessions.NOT_STARTED))
    return rows


def topic_cell(row):
    name = row["folder"]["name"] if row["folder"] else "unfiled"
    name = mapping.text(name)
    if len(name) > TOPIC_CELLS:
        name = name[:TOPIC_CELLS - 1] + "…"
    return name.ljust(TOPIC_CELLS)


def footer_segments(text):
    """Shortcut words green, everything else the terminal default (FR 7)."""
    words = text.split()
    segments = []
    for index, word in enumerate(words):
        segments.append((word, "green" if index % 2 == 0 else None))
        if index + 1 < len(words):
            segments.append((" ", None))
    if not segments:
        segments = [(text, None)]
    return segments


def keys_segments(line):
    """Shortcut keys green and labels default; icon-legend lines stay default."""
    if any(glyph in line for glyph in ("▶", "■", "·", "?", "○", "◐", "●", "‖", "✓", "▪", "◇")):
        return [(line, None)]
    return footer_segments(line)


class Palette:
    """Gray is color 8 on 256-pair terminals. Elsewhere a gray cell carries no
    color pair: at 8 colors it dims, and on monochrome terminals the
    ALT_CHARSET bit maps high codepoints to blank screen codes, so raw glyphs
    never masquerade as color pairs and styling falls back to bold, dim and
    reverse (FR 7)."""

    def __init__(self, screen):
        self.screen = screen
        self.colorable = curses.has_colors() and curses.COLOR_PAIRS > 1
        self.width = WIDTH
        # COLOR_PAIRS is 64 before real init_color, so gray pairs only on 256-pair terminals.
        self.gray_pair = 1 if (self.colorable and curses.COLORS >= 16
                               and curses.COLOR_PAIRS >= 256) else 0
        self.pairs = {8: 1} if self.gray_pair else {}
        if self.gray_pair:
            curses.start_color()
            curses.use_default_colors()
            curses.init_pair(1, GRAY, -1)
        self.monochrome = not curses.COLORS
        self.dim = curses.A_DIM if curses.COLORS else 0

    def cells(self, text):
        """Readable text with every cell bound to the text's own codepoint."""
        return [(ch, curses.A_ALTCHARSET | ord(ch)) if self.monochrome and ord(ch) > 0xff
                else (ch, 0) for ch in text]

    def gray(self):
        return curses.color_pair(self.gray_pair) if self.gray_pair else (
            curses.A_DIM if curses.COLORS else 0)

    def color(self, color):
        """Attribute for one glyph; color 8 means gray, None means terminal default."""
        if color == GRAY:
            return self.gray()
        if not self.colorable or color is None:
            return 0
        if color not in self.pairs:
            self.pairs[color] = len(self.pairs) + 1
            curses.init_pair(self.pairs[color], color, -1)
        return curses.color_pair(self.pairs[color])

    def error(self):
        return self.color(curses.COLOR_RED) | curses.A_BOLD if curses.COLORS >= 16 else curses.A_BOLD

    def draw(self, screen, y, segments, reverse=False):
        """Write segments left to right from column 0 of row y; a reverse row
        fills to the last writable column so selection reads as full width."""
        x = 0
        last = self.color(GRAY)
        for text, color in segments:
            text = mapping.text(text)
            if x >= self.width:
                break
            if color == "bold":
                attr = curses.A_BOLD
            elif color == "error":
                attr = self.error()
            else:
                attr = self.color(GRAY if color == "gray" else
                                  curses.COLOR_GREEN if color == "green" else None)
            last = attr
            full = reverse and text and x + len(text) > self.width
            if full:
                text = text[:self.width - x]
            self.put(y, x, text, attr, reverse)
            x += len(text)
            if full:
                return
        if reverse and x < self.width:
            self.put(y, x, " " * (self.width - x), last, True)

    def put(self, y, x, text, attr, reverse=False):
        if reverse:
            attr |= curses.A_REVERSE
        if self.monochrome and not (attr & curses.A_REVERSE) and str(text):
            for ch in str(text):
                if x >= self.width:
                    return
                self.put(y, x, ch, attr | (curses.A_ALTCHARSET | ord(ch)) if ord(ch) > 0xff else attr)
                x += 1
            return
        try:
            self.screen.addnstr(y, x, str(text), max(self.width - x, 1), attr)
        except curses.error:
            pass

    def pad(self, y, x, reverse=False):
        """Extend the row's final attribute to the last writable column."""
        if reverse:
            step = max(self.width - x, 1)
            for offset in range(0, self.width - x, step):
                self.put(y, x + offset, " " * min(step, self.width - x - offset), 0, True)


def row_draw(palette, screen, y, row, id_width, limit, selected):
    """Draw one work row: gray topic, colored session and bead icons, gray short
    ID, bold title, gray reason. Truncation drops the reason first, then ends
    the title with an ellipsis; the icon and ID columns never shift (FR 1-7)."""
    record = row["record"]
    session_glyph, session_color = SESSION_ICONS.get(row["state"], ("?", curses.COLOR_RED))
    bead_glyph, bead_color = BEAD_ICONS.get(record["status"], ("-", GRAY))
    short = mapping.text(short_id(record["id"], row["folder"]))
    title = mapping.text(record["title"])
    reason = mapping.text(row["reason"]) if row["reason"] else ""
    topic = topic_cell(row)
    fixed = len(topic) + 3 + id_width + 1  # topic + " s b " (3 gaps) + id and pad + gap
    if len(title) > limit - fixed:
        title, reason = title[:max(limit - fixed - 1, 0)] + "\u2026", ""
    elif fixed + len(title) + (3 + len(reason) if reason else 0) > limit:
        reason = ""
    segments = [(topic, "gray"), (" ", None),
                (session_glyph, session_color), (" ", None),
                (bead_glyph, bead_color), (" ", None),
                (short.ljust(id_width), "gray"), (" ", None),
                (title, "bold")]
    if reason:
        segments.append((" ", None))
        segments.append(("(" + reason + ")", "gray"))
    palette.draw(screen, y, segments, reverse=selected)


class Sidebar:
    def __init__(self, root, viewer):
        self.root, self.viewer = root, viewer
        self.rows, self.index, self.shown, self.top = [], None, None, 0
        self.follow = True
        self.error = self.message = ""
        self.keys = False
        self.picker = None
        self.agent_choice = None
        self.refresh()

    def refresh(self):
        try:
            records = tracker.selected(self.root)
            folders, warnings = mapping.discover(self.root)
        except (OSError, ValueError) as exc:
            self.error = str(exc)  # Keep the last rows; existing terminals continue.
            return
        selected = self.selected()
        self.error, self.message = "", "; ".join(warnings)
        self.rows = work_rows(self.root, records, folders)
        for row in self.rows:
            self.inspect(row)
        self.rows.sort(key=work_key)  # Priority order once tiers know their session state.
        choices = [i for i, row in enumerate(self.rows) if row["record"]]
        kept = [i for i in choices if selected and
                self.rows[i]["record"]["id"] == selected["record"]["id"]]
        self.index = None
        if choices:
            self.select((kept or choices)[0])

    def inspect(self, row):
        row["session"], row["state"], reason = sessions.status(self.root, row["record"]["id"])
        if reason:
            row["reason"] = reason

    def selected(self):
        return self.rows[self.index] if self.index is not None else None

    def select(self, index):
        if 0 <= index < len(self.rows) and self.rows[index]["record"]:
            self.index = index
            self.follow = True  # Keyboard and clicks restore the selection-following view.
            self.show()

    def move(self, delta):
        choices = [i for i, row in enumerate(self.rows) if row["record"]]
        if choices and self.index in choices:
            position = min(max(choices.index(self.index) + delta, 0), len(choices) - 1)
            self.select(choices[position])

    def show(self):
        """Display the selected owned terminal; other natives keep running."""
        row = self.selected()
        session = row and row["session"]
        if session and row["state"] != sessions.UNKNOWN:
            try:  # The wheel belongs to the agent pane, not to the viewer's copy-mode.
                # Window targets ("name:") work across tmux builds; bare "=name" does not.
                sessions.tmux("set-option", "-t", "=" + session["name"] + ":", "mouse", "on")
            except ValueError as exc:
                self.message = str(exc)
            key, command = session["name"], nested("attach-session", "-t", session["name"])
        else:
            key, command = None, [*PLACEHOLDER, "No managed terminal here. Sidebar: c Claude, x Codex"]
        if key != self.shown:
            sessions.tmux("respawn-pane", "-k", "-t", self.viewer, *command)
            self.shown = key

    def open(self):
        self.show()
        if self.shown:
            sessions.tmux("select-pane", "-t", self.viewer)
        else:
            self.message = "No managed terminal to open"

    def start(self, harness, agent=None):
        row = self.selected()
        if row is None:
            return
        if self.error:
            self.message = "Start disabled until Refresh succeeds"
            return
        if harness == "spectre" and agent is None:
            self.choose_agent(row["record"], "work")
            return
        try:
            row["session"] = sessions.launch(self.root, row["record"], row["folder"], harness, agent)
            row["state"] = row["session"]["state"]
            self.show()
        except ValueError as exc:
            self.message = str(exc)

    def open_picker(self):
        try:
            topics, warnings = mapping.discover(self.root)
            self.picker = dict(step="topic", topics=sorted(topics, key=lambda f: f["path"]),
                               topic=None, records=[], filter="", index=0, record=None)
            self.keys = False
            self.message = "; ".join(warnings)
        except (OSError, ValueError) as exc:
            self.message = str(exc)

    def picker_choices(self):
        picker = self.picker
        if picker["step"] == "topic":
            return picker["topics"]
        query = picker["filter"].lower()
        return [r for r in picker["records"] if query in f"{r['id']} {r['title']}".lower()]

    def pick_record(self, record):
        self.picker.update(step="harness", record=record)

    def pick_harness(self, harness, agent=None):
        record = self.picker["record"]
        if harness == "spectre" and agent is None:
            self.choose_agent(record, "harness")
            return
        try:
            sessions.native_command(harness, record, agent)
            if "gmap:show" not in record.get("labels", []):
                tracker.select(self.root, record["id"])
                record.setdefault("labels", []).append("gmap:show")
            self.picker = None
            self.refresh()
            for i, row in enumerate(self.rows):
                if row["record"] and row["record"]["id"] == record["id"]:
                    self.select(i)
                    self.start(harness, agent)
                    return
            self.message = self.error or "selection: chosen record is absent after Refresh"
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            self.message = str(exc)

    def choose_agent(self, record, origin):
        self.agent_choice = dict(record=record, origin=origin, index=0)
        self.message = ""

    def agent_key(self, key):
        if self.agent_choice is None or key == ord("q"):
            return False
        choice = self.agent_choice
        if key == 27:
            self.agent_choice = None
            self.message = ""
        elif key in (curses.KEY_DOWN, curses.KEY_UP):
            delta = 1 if key == curses.KEY_DOWN else -1
            choice["index"] = min(max(choice["index"] + delta, 0),
                                  len(sessions.SPECTRE_AGENTS) - 1)
        elif key in (10, 13, curses.KEY_ENTER):
            agent = sessions.SPECTRE_AGENTS[choice["index"]]
            self.agent_choice = None
            if choice["origin"] == "harness":
                self.pick_harness("spectre", agent)
            else:
                self.start("spectre", agent)
        return True

    def picker_key(self, key):
        character = key if isinstance(key, str) else chr(key) if 0 <= key <= 255 else ""
        key = ord(key) if isinstance(key, str) else key
        if self.picker is None or (key == ord("q") and self.picker["step"] != "title"):
            return False
        picker = self.picker
        if key == 27:
            if picker["step"] == "topic":
                self.picker = None
            elif picker["step"] in ("harness", "title"):
                picker["step"] = "record"
            else:
                picker.update(step="topic", index=0)
            self.message = ""
        elif picker["step"] == "title":
            if key in (10, 13, curses.KEY_ENTER):
                title = picker["title"].strip()
                if not title:
                    picker["step"] = "record"
                else:
                    try:
                        record = tracker.create(self.root, title, picker["topic"]["label"])
                        picker["records"].insert(0, record)
                        self.pick_record(record)
                        self.message = ""
                    except (OSError, ValueError) as exc:
                        self.message = str(exc)
            elif key in (curses.KEY_BACKSPACE, 127, 8):
                picker["title"] = picker["title"][:-1]
            elif character.isprintable():
                picker["title"] += character
        elif picker["step"] == "record" and key == ord("+"):
            picker.update(step="title", title="")
            self.message = ""
        elif picker["step"] == "harness":
            harness = {ord("c"): "claude", ord("x"): "codex", ord("s"): "spectre"}.get(key)
            if harness:
                self.message = ""
                self.pick_harness(harness)
        elif key in (ord("j"), curses.KEY_DOWN, ord("k"), curses.KEY_UP):
            delta = 1 if key in (ord("j"), curses.KEY_DOWN) else -1
            picker["index"] = min(max(picker["index"] + delta, 0),
                                  max(len(self.picker_choices()) - 1, 0))
        elif key in (10, 13, curses.KEY_ENTER):
            choices = self.picker_choices()
            if choices:
                choice = choices[picker["index"]]
                if picker["step"] == "topic":
                    try:
                        records = tracker.candidates(self.root, choice["label"])
                        picker.update(step="record", topic=choice, records=records, filter="", index=0)
                        self.message = ""
                    except (OSError, ValueError) as exc:
                        self.message = str(exc)
                else:
                    self.pick_record(choice)
        elif picker["step"] == "record":
            if key in (curses.KEY_BACKSPACE, 127, 8):
                picker["filter"] = picker["filter"][:-1]
            elif character.isprintable():
                picker["filter"] += character
            picker["index"] = 0
        return True

    def toggle_keys(self):
        """Show or hide the keys panel in place of the rows."""
        self.keys = not self.keys

    def click(self, y):
        if y >= 1:
            self.select(self.top + y - 1)

    def wheel(self, delta):
        """Scroll the visible rows without moving the selection or the viewer."""
        self.follow = False
        self.top += delta

    def draw(self, screen):
        screen.erase()
        height, width = screen.getmaxyx()
        palette = Palette(screen)
        footer = (AGENT_HELP if self.agent_choice else
                  PICKER_HELP[self.picker["step"]] if self.picker else [HELP])
        # The footer is a single logical line (curses wraps a narrow one), so the
        # list body leaves one line for the title plus one gap and the message.
        body = max(height - 3, 1)
        if self.follow:
            self.top = max(0, (self.index or 0) - body + 1)
        self.top = min(max(self.top, 0), max(0, len(self.rows) - body))
        # Row 0 is the title; the list starts below one blank line.
        first = 1

        def put(y, text, attr=0):
            try:
                screen.addnstr(y, 0, mapping.text(text), max(width - 1, 1), attr)
            except curses.error:
                pass
        put(0, "Galaxy Map", curses.A_BOLD)
        if self.agent_choice:
            choice = self.agent_choice
            put(0, "Spectre: Choose agent", curses.A_BOLD)
            record = choice["record"]
            put(1, f"{record['id']} {record['title']}")
            for i, agent in enumerate(sessions.SPECTRE_AGENTS):
                put(i + 2, "EDI" if agent == "edi" else agent.title(),
                    curses.A_REVERSE if i == choice["index"] else 0)
        elif self.picker:
            picker = self.picker
            put(0, f"New: {picker['step']} {picker['filter']}", curses.A_BOLD)
            if picker["step"] == "title":
                put(1, "Title: " + picker["title"])
            elif picker["step"] == "harness":
                put(1, f"{picker['record']['id']} {picker['record']['title']}")
            else:
                choices = self.picker_choices()
                top = max(0, picker["index"] - body + 1)
                for y, choice in enumerate(choices[top:top + body], 1):
                    text = str(choice["path"].relative_to(self.root)) + "/" if picker["step"] == "topic" else (
                        ("* " if "gmap:show" in choice.get("labels", []) else "  ")
                        + f"{choice['id']} {choice['title']} [{choice['status']}]")
                    put(y, text, curses.A_REVERSE if top + y - 1 == picker["index"] else 0)
                if not choices:
                    put(1, "No mapped topics" if picker["step"] == "topic" else "No matching records")
        elif self.keys:
            for y, line in enumerate(KEYS[:body], first):
                palette.draw(screen, y, keys_segments(line))
        drawn = [] if self.keys or self.picker or self.agent_choice else self.rows[self.top:self.top + body]
        if drawn:
            id_width = max(len(short_id(row["record"]["id"], row["folder"])) for row in drawn)
            for y, row in enumerate(drawn, first):
                row_draw(palette, screen, y, row, id_width, width - 1,
                         self.top + y - first == self.index)
        if not (self.keys or self.picker or self.agent_choice or self.error) and not any(row["record"] for row in self.rows):
            for y, line in enumerate(textwrap.wrap(tracker.NONE_SELECTED, max(width - 1, 1)), len(drawn) + 1):
                if y >= height - 2:
                    break
                put(y, line)
        put(height - len(footer) - 2, self.message)
        if self.error:
            palette.draw(screen, height - len(footer) - 1,
                         [(f"Refresh failed: {self.error}; starts disabled", "error")])
        for y, line in enumerate(footer, height - len(footer)):
            if line is HELP:
                palette.draw(screen, y, keys_segments(line))
            else:
                put(y, line)
        screen.refresh()

    def run(self, screen):
        curses.mousemask(curses.ALL_MOUSE_EVENTS)
        curses.mouseinterval(0)
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        actions = {ord("j"): lambda: self.move(1), curses.KEY_DOWN: lambda: self.move(1),
                   ord("k"): lambda: self.move(-1), curses.KEY_UP: lambda: self.move(-1),
                   10: self.open, 13: self.open, curses.KEY_ENTER: self.open,
                   ord("c"): lambda: self.start("claude"), ord("x"): lambda: self.start("codex"),
                   ord("s"): lambda: self.start("spectre"), ord("r"): self.refresh,
                   ord("n"): self.open_picker}
        while True:
            self.draw(screen)
            key = screen.get_wch() if hasattr(screen, "get_wch") else screen.getch()
            code = ord(key) if isinstance(key, str) else key
            if code == curses.KEY_MOUSE:
                # Read the event before picker_key: wheel-up (0x10000) would feed \x10 as filter text.
                try:
                    _, _, row_y, _, state = curses.getmouse()
                except curses.error:
                    continue
                if state & (curses.BUTTON4_PRESSED | curses.BUTTON5_PRESSED):
                    step = curses.KEY_UP if state & curses.BUTTON4_PRESSED else curses.KEY_DOWN
                    if self.agent_choice is not None:
                        self.agent_key(step)
                    elif self.picker is not None:
                        self.picker_key(step)
                    elif self.keys:
                        pass  # The keys panel has no scrollable list.
                    else:
                        self.wheel(-1 if step == curses.KEY_UP else 1)
                elif state & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                    self.keys = False
                    self.click(row_y)
                continue
            if self.agent_choice is not None and self.agent_key(code):
                continue
            if self.picker_key(key):
                continue
            key = code
            if key == ord("q"):
                try:
                    if os.environ.get("TMUX_PANE"):
                        detach_frontend(self.root)
                except ValueError as exc:
                    self.message = str(exc)
                    continue
                return
            if key == ord("?"):
                self.toggle_keys()
            elif key == 27:
                self.keys = False
            elif key in actions:
                self.message = ""
                self.keys = False
                actions[key]()
            elif key == curses.KEY_RESIZE and os.environ.get("TMUX_PANE"):
                sessions.tmux("resize-pane", "-t", os.environ["TMUX_PANE"], "-x", str(WIDTH))


def main():
    root = Path.cwd().resolve()
    pane = os.environ["TMUX_PANE"]
    try:
        with ExitStack() as ownership:  # Held for the frontend lifetime.
            # Creation holds the parent controller lock. Only its new child
            # waits for that handoff; ordinary controller calls fail fast.
            deadline = time.monotonic() + 10
            while True:
                try:
                    ownership.enter_context(sessions.controller(root))
                    break
                except ValueError as exc:
                    if (sys.argv[1:] != ["--startup"] or time.monotonic() >= deadline
                            or str(exc) != "controller: another start or sidebar owns this root"):
                        raise
                    time.sleep(0.02)
            viewer = sessions.tmux("split-window", "-h", "-d", "-t", pane, "-P", "-F",
                                   "#{pane_id}", *PLACEHOLDER, "Select work in the sidebar. Ctrl-b ; returns to it.")
            try:
                sessions.tmux("resize-pane", "-t", pane, "-x", str(WIDTH))
                curses.wrapper(Sidebar(root, viewer).run)
            finally:
                # Quit closes the frontend only: the viewer client, not work sessions.
                subprocess.run(sessions.command("kill-pane", "-t", viewer),
                               capture_output=True, timeout=10)
    except ValueError as exc:
        print(mapping.text(f"gmap: {exc}"), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
