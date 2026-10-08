"""Persistent curses sidebar composed beside native tmux work terminals."""
import curses
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import textwrap
from gmap import mapping, sessions, tracker

WIDTH = 58
HELP = "Enter open c Claude x Codex s Spectre ? Keys q Quit"
KEYS = ["Keys (? or Esc closes)",
        "j/k, arrows, click  select work",
        "Enter               focus its terminal",
        "Ctrl-b ; or click   back to this sidebar",
        "Ctrl-b Ctrl-b       prefix in work terminal",
        "Ctrl-b 0            recover sidebar window",
        "c / x / s           start Claude / Codex / Spectre",
        "r                   refresh",
        "q                   quit sidebar; work runs"]
PLACEHOLDER = [sys.executable, "-c",
               "import sys, time; print(sys.argv[1], flush=True); time.sleep(1e9)"]


def frontend_name(root):
    return sessions.identity(root, "\0sidebar")


def open_frontend(root):
    """Attach the root's single sidebar session, creating it when absent."""
    name = frontend_name(root)
    busy = busy_message(name)
    with sessions.lock(root, "\0sidebar", busy) as fd:
        listed = subprocess.run(sessions.command("list-sessions", "-F",
                                                 "#{session_name}\t#{session_attached}"),
                                capture_output=True, text=True, timeout=10).stdout
        attached = dict(row.split("\t") for row in listed.splitlines() if "\t" in row).get(name)
        if attached not in (None, "0"):
            raise ValueError(busy)
        if attached is None:
            with sessions.controller(root):
                pass  # Reject while a start or sidebar holds the root controller.
            size = shutil.get_terminal_size()
            env = ["-e", "PATH=" + os.environ.get("PATH", "")]
            if os.environ.get("GMAP_TMUX_SOCKET"):
                env += ["-e", "GMAP_TMUX_SOCKET=" + os.environ["GMAP_TMUX_SOCKET"]]
            sessions.tmux("new-session", "-d", "-s", name, "-c", str(root), "-x", str(size.columns),
                          "-y", str(size.lines), *env, sys.executable, "-m", "gmap.sidebar")
            # Session-scoped options only; user key bindings stay untouched.
            sessions.tmux("set-option", "-t", name, "mouse", "on")
            if os.environ.get("TMUX"):
                sessions.tmux("set-option", "-t", name, "detach-on-destroy", "off")
        select_sidebar(name)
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
    """Make current the frontend window whose pane runs gmap.sidebar; leave the session unchanged when no single window does."""
    rows = sessions.tmux("list-panes", "-s", "-t", "=" + name, "-F",
                         "#{window_id}\t#{pane_start_command}").splitlines()
    windows = {row.split("\t")[0] for row in rows if "gmap.sidebar" in row}
    if len(windows) == 1:
        sessions.tmux("select-window", "-t", windows.pop())


def nested(*args):
    """A native tmux client for the viewer pane, on the sidebar's own server."""
    socket = os.environ.get("TMUX", "").split(",")[0]
    base = ["tmux", "-S", socket] if socket else sessions.command()
    return ["/usr/bin/env", "-u", "TMUX", *base, *args]


def tree(root, records, folders):
    placed = [(record, *mapping.mapped(record, folders)) for record in records]
    groups = [(f["name"], max(len(f["path"].relative_to(root).parts) - 1, 0), f)
              for f in sorted(folders, key=lambda f: f["path"])] + [("Unfiled", 0, None)]
    rows = []
    for name, depth, folder in groups:
        members = [dict(record=r, folder=f, reason=reason, depth=depth + 1,
                        session=None, state=sessions.NOT_STARTED)
                   for r, f, reason in placed if f is folder]
        if folder is not None or members:
            rows += [dict(text="  " * depth + name + "/", record=None)] + members
    return rows


def label(row):
    if row["record"] is None:
        return row["text"]
    record = row["record"]
    text = f"{record['id']} {record['title']} [{record['status']}] {row['state']}"
    return "  " * row["depth"] + text + (f" ({row['reason']})" if row["reason"] else "")


class Sidebar:
    def __init__(self, root, viewer):
        self.root, self.viewer = root, viewer
        self.rows, self.index, self.shown, self.top = [], None, None, 0
        self.error = self.message = ""
        self.keys = False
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
        self.rows = tree(self.root, records, folders)
        for row in self.rows:
            if row["record"]:
                self.inspect(row)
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

    def start(self, harness):
        row = self.selected()
        if row is None:
            return
        if self.error:
            self.message = "Start disabled until Refresh succeeds"
            return
        try:
            row["session"] = sessions.launch(self.root, row["record"], row["folder"], harness)
            row["state"] = row["session"]["state"]
            self.show()
        except ValueError as exc:
            self.message = str(exc)

    def toggle_keys(self):
        """Show or hide the keys panel in place of the rows."""
        self.keys = not self.keys

    def click(self, y):
        if y >= 1:
            self.select(self.top + y - 1)

    def draw(self, screen):
        screen.erase()
        height, width = screen.getmaxyx()
        body = max(height - 4, 1)
        self.top = max(0, (self.index or 0) - body + 1)

        def put(y, text, attr=0):
            try:
                screen.addnstr(y, 0, mapping.text(text), max(width - 1, 1), attr)
            except curses.error:
                pass
        put(0, "Galaxy Map", curses.A_BOLD)
        if self.keys:
            for y, line in enumerate(KEYS[:body], 1):
                put(y, line)
        drawn = [] if self.keys else self.rows[self.top:self.top + body]
        for y, row in enumerate(drawn, 1):
            put(y, label(row), curses.A_REVERSE if self.top + y - 1 == self.index else 0)
        if not self.keys and not self.error and not any(row["record"] for row in self.rows):
            for y, line in enumerate(textwrap.wrap(tracker.NONE_SELECTED, max(width - 1, 1)), len(drawn) + 1):
                if y >= height - 3:
                    break
                put(y, line)
        put(height - 3, self.message)
        if self.error:
            put(height - 2, f"Refresh failed: {self.error}; starts disabled", curses.A_BOLD)
        put(height - 1, HELP)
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
                   ord("s"): lambda: self.start("spectre"), ord("r"): self.refresh}
        while True:
            self.draw(screen)
            key = screen.getch()
            if key == ord("q"):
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
            elif key == curses.KEY_MOUSE:
                try:
                    _, _, y, _, state = curses.getmouse()
                except curses.error:
                    continue
                if state & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
                    self.keys = False
                    self.click(y)


def main():
    root = Path.cwd().resolve()
    pane = os.environ["TMUX_PANE"]
    try:
        with sessions.controller(root):  # Held for the frontend lifetime.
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
