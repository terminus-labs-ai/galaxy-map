"""Persistent curses sidebar composed beside native tmux work terminals."""

import curses
import os
import re
import shlex
import shutil
import subprocess
import sys
import textwrap
import threading
import time
import tomllib
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path

from gmap import card, harnesses, links, mapping, sessions, tracker, update

WIDTH = 58
GRAY = 8  # Color 8 on 16+ color terminals; A_DIM below that (FR 7).
RECONCILE_SECONDS = 5  # FR 13 default; config [sidebar] reconcile_seconds.
TRACKER_SECONDS = 0  # Off by default (reads stay on r and writes); config [sidebar] tracker_seconds.
UPDATE_CHECK_SECONDS = 900  # FR 10: the origin and index checks' cadence.
RECONCILE_TICK_MS = 1000  # Bounded key-read timeout so an idle loop still ticks.
BUSY_TICK_MS = 100  # FR 23: key-read timeout while background work is pending.
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
TOPIC_CELLS = 10
SESSION_ICONS = {
  "Alive": ("▶", curses.COLOR_GREEN),
  "Exited": ("■", curses.COLOR_YELLOW),
  sessions.NOT_STARTED: ("·", GRAY),
  sessions.UNKNOWN: ("?", curses.COLOR_RED),
}
# FR 30 (Increment 2): the activity sub-states of Alive.  Alive with no
# activity or "running" keeps the existing green ▶.
ACTIVITY_ICONS = {
  "idle": ("□", curses.COLOR_YELLOW),
  "question": ("!", curses.COLOR_RED),
  "waiting": ("⧗", curses.COLOR_CYAN),  # A shell or monitor will wake it; sorts with running.
  "blocked": ("✋", curses.COLOR_RED),  # gmap-80: a dialog waits on Diego; sorts with question.
}
# P0 / P1 beads carry a flag in the row's first cells, carved from the topic column.
PRIORITY_FLAGS = {0: curses.COLOR_RED, 1: curses.COLOR_YELLOW}
FLAG_CELLS = 2
BEAD_ICONS = {
  "open": ("○", None),
  "in_progress": ("◐", curses.COLOR_CYAN),
  "blocked": ("●", curses.COLOR_RED),
  "deferred": ("‖", GRAY),
  "closed": ("✓", GRAY),
  "pinned": ("▪", None),
  "hooked": ("◇", curses.COLOR_CYAN),
}
HELP = ["Enter Select n Open v Details ? Keys q Quit", "c Claude x Codex s Spectre"]
PICKER_HELP = {
  "topic": ["j/k, arrows move  Enter Choose  Esc Cancel  q Quit"],
  "record": [
    "Other text filters ID/title; Backspace edits",
    "j/k, arrows  Enter Choose  + Create  Esc Back  q Quit",
  ],
  "title": [
    "Type printable text (including q); Backspace edits",
    "Enter Create  Esc Back",
  ],
  "harness": ["c Claude  x Codex  s Spectre  v Details  Esc Back  q Quit"],
}
KEYS = [
  "Keys (? or Esc closes)",
  "j/k, arrows, click  select work",
  "Enter               focus its terminal",
  "Ctrl-b ; or click   back to this sidebar",
  "Ctrl-b Ctrl-b       send Ctrl-b to work terminal",
  "Ctrl-b 0            recover sidebar window",
  "c / x / s           start Claude / Codex / Spectre",
  "w                   Warmup: ON",
  "n                   pick topic and work to start",
  "r                   refresh",
  "a                   active / show / open",
  "h                   hide work unless Alive",
  "v                   read the bead; q closes",
  "/                   search id/title; Esc clears",
  "→ / ←               show / hide children",
  "Ctrl-d              close selected session",
  "q                   quit sidebar; work runs",
  "",
  "Icons ▶ Running  □ Idle  ! Question  ✋ Blocked  ■ Exited",
  "       ⧗ Waiting  · Not started  ? Unknown",
  "       ○ open  ◐ in_progress  ● blocked",
  "       ‖ deferred  ✓ closed  ▪ pinned",
  "       ◇ hooked  - any other status",
  "       ⚑ P0 (red)  ⚑ P1 (yellow; ⚐ without color)",
]
AGENT_HELP = ["Up/Down Choose agent  Enter Launch  Esc Back  q Quit"]
PLACEHOLDER = [
  sys.executable,
  "-c",
  "import sys, time; print(*sys.argv[1:], sep='\\n', flush=True); time.sleep(1e9)",
]
NOTES_SUMMARY_CHARS = 300  # The right pane's notes summary is cut to this length.
_status = sessions.status  # Anchor: if gmap.sessions.status is substituted (the
# frozen per-row seam), the agent track follows the substitute row by row
# instead of the batched read.
KEY_COLUMN = 20  # Keys overlay: the label column; each key column pads to it.


# FR 14/22: the strings above are the bare-preset literals.  The sidebar shows
# strings built from the effective action keys and the registry, in registry
# order, rebuilt once per refresh (NFR Cost); with the three bare preset
# tables and no [keys] table each equals its literal.
def warmup_text(warmup):
  """FR 31: the toggle's label in the title line and the Keys overlay."""
  return "Warmup: ON" if warmup else "Warmup: OFF"


def warmup_suffix(keys, warmup):
  return f" · {keys['warmup']} {warmup_text(warmup)}"


def update_suffix(keys):
  """FR 5: the update hint names the action — quit, then run gmap."""
  return f" · Update: {keys['quit']}, gmap"


def help_line(keys, registry, quick=()):
  """The work list's footer lines: one line when every shortcut fits the
  sidebar, otherwise the actions first and the harnesses below (wrapped)."""
  actions = ["Enter Select", f"{keys['new']} Open", f"{keys['view']} Details",
             *[f"{entry['key']} {entry['label']}" for entry in quick],
             f"{keys['help']} Keys", f"{keys['quit']} Quit"]
  starts = [f"{entry['key']} {entry['label']}" for entry in registry.values()]
  if len(" ".join([*actions, *starts])) <= WIDTH - 1:
    return [" ".join([*actions[:-2], *starts, *actions[-2:]])]
  lines = [" ".join(actions), ""]
  for part in starts:
    if lines[-1] and len(lines[-1]) + 1 + len(part) > WIDTH - 1:
      lines.append("")
    lines[-1] = f"{lines[-1]} {part}".strip()
  return [line for line in lines if line]


def picker_help(keys, registry):
  move = f"{keys['down']}/{keys['up']}, arrows"
  quit_ = f"{keys['quit']} Quit"
  choices = [f"{entry['key']} {entry['label']}" for entry in registry.values()]
  return {
    "topic": [f"{move} move  Enter Choose  Esc Cancel  {quit_}"],
    "record": [
      "Other text filters ID/title; Backspace edits",
      f"{move}  Enter Choose  {keys['create']} Create  Esc Back  {quit_}",
    ],
    "title": [
      f"Type printable text (including {keys['quit']}); Backspace edits",
      "Enter Create  Esc Back",
    ],
    "harness": ["  ".join([*choices, f"{keys['view']} Details", "Esc Back", quit_])],
  }


def agent_help(keys):
  return [f"Up/Down Choose agent  Enter Launch  Esc Back  {keys['quit']} Quit"]


def keys_lines(keys, registry, warmup=True, quick=(), version=None):
  """The Keys overlay.  dec-39: one `c / x / s  start Claude / Codex / Spectre`
  line while it fits the sidebar, otherwise one line per harness, each cut to
  the sidebar width; an empty registry has no start line.  FR 31: the warmup
  toggle's line follows the start lines.  FR 11: the first line ends with
  ` · gmap <version>` when the running build has a version."""
  entries = list(registry.values())
  start = []
  if entries:
    joined = (
      f"{' / '.join(e['key'] for e in entries):<{KEY_COLUMN}}"
      f"start {' / '.join(e['label'] for e in entries)}"
    )
    start = (
      [joined]
      if len(joined) <= WIDTH - 1
      else [f"{e['key']:<{KEY_COLUMN}}start {e['label']}"[: WIDTH - 1] for e in entries]
    )
  header = f"Keys ({keys['help']} or Esc closes)"
  if version:
    header = f"{header} · gmap {version}"[: WIDTH - 1]
  return [
    header,
    f"{keys['down']}/{keys['up']}, arrows, click  select work",
    "Enter               focus its terminal",
    "Ctrl-b ; or click   back to this sidebar",
    "Ctrl-b Ctrl-b       send Ctrl-b to work terminal",
    "Ctrl-b 0            recover sidebar window",
    *start,
    f"{keys['warmup']:<{KEY_COLUMN}}{warmup_text(warmup)}",
    f"{keys['new']:<{KEY_COLUMN}}pick topic and work to start",
    f"{keys['refresh']:<{KEY_COLUMN}}refresh",
    f"{keys['active']:<{KEY_COLUMN}}active / show / open",
    f"{keys['hide']:<{KEY_COLUMN}}hide work unless Alive",
    f"{keys['view']:<{KEY_COLUMN}}read the bead; q closes",
    f"{keys['search']:<{KEY_COLUMN}}search id/title; Esc clears",
    "→ / ←               show / hide children",
    *[f"{entry['key']:<{KEY_COLUMN}}{entry['label']} ({entry['topic']})"[: WIDTH - 1] for entry in quick],
    "Ctrl-d              close selected session",
    f"{keys['quit']:<{KEY_COLUMN}}quit sidebar; work runs",
    *KEYS[KEYS.index("") :],
  ]


def no_harnesses():
  """FR 14: the empty-registry text of the placeholder and the harness step."""
  return f"No harnesses configured: add [harness.<name>] to {sessions.config_path()}"


def placeholder_text(registry):
  if not registry:
    return no_harnesses()
  choices = ", ".join(f"{e['key']} {e['label']}" for e in registry.values())
  return f"No managed terminal here. Sidebar: {choices}"


def notes_summary(notes):
  """The latest notes paragraph (bd appends notes), cut to NOTES_SUMMARY_CHARS."""
  paragraphs = [p.strip() for p in re.split(r"\n\s*\n", notes or "") if p.strip()]
  if not paragraphs:
    return "none"
  text = " ".join(paragraphs[-1].split())
  if len(text) > NOTES_SUMMARY_CHARS:
    text = text[: NOTES_SUMMARY_CHARS - 1] + "…"
  return text


def dates_line(record):
  """Opened and Updated, local YYYY-MM-DD HH:MM, when the record carries them."""
  parts = [f"{name}: {card.local(record[key])}" for name, key in (("Opened", "created_at"),
                                                                         ("Updated", "updated_at"))
           if isinstance(record.get(key), str) and record[key]]
  return [" · ".join(parts)] if parts else []


def details_lines(record):
  """The right pane for a selected row without a session, from its in-memory
  record only (no tracker read)."""
  return [
    record["id"],
    record["title"],
    f"Status: {record['status']}",
    *dates_line(record),
    f"Assignee: {record.get('assignee') or 'unassigned'}",
    f"Notes: {notes_summary(record.get('notes'))}",
    "",
  ]


PICKED = object()  # A read opened from the picker's harness step, not from a row.


def esc_quits(pager):
  """less's option binding Esc Esc to quit, when this less knows it
  (--lesskey-content, less 6xx); older ones print "There is no ... option".
  Not a lone Esc: mouse reports start with Esc, so binding it quit the
  reader on the first wheel event."""
  option = "--lesskey-content=\\e\\e quit"
  try:
    probe = subprocess.run([pager, option, "--version"], capture_output=True, text=True, timeout=5)
  except (OSError, subprocess.SubprocessError):
    return []
  return [] if "There is no" in probe.stdout + probe.stderr else [option]


def reader_command(root, record, back, details, hint=""):
  """The right pane's card of one bead (gmap.card: bd show, comments and
  history, rooted and read-only like every tracker read) in less with
  mouse-wheel scrolling; hint is its agent-session line.  On q the pane runs
  `back` (focus returns to the sidebar) and then execs `details`, passed as
  the shell's arguments.  No session, no label, no tracker write."""
  pager = shutil.which("less")
  if pager is None:
    raise ValueError("read: less unavailable")
  bd = ["/usr/bin/env", "-u", "BEADS_DIR", shutil.which("bd") or "bd",
        "--readonly", "--sandbox", "--db", str(tracker.beads_dir(root))]
  # The prompt line says how to leave; the id's prompt metacharacters are escaped.
  prompt = re.sub(r"([?:.%\\])", r"\\\1", record["id"]) + " · q or Esc Esc back · / search · wheel scrolls"
  # --clear-screen paints from the top (a short card sat at the bottom);
  # --tilde leaves the rows past the end blank.
  options = [*esc_quits(pager), "--clear-screen", "--tilde", "-R", "--mouse", "--wheel-lines=3",
             "-Ps" + prompt, "-Pm" + prompt]
  render = shlex.join([sys.executable, "-m", "gmap.card", *(["--hint", hint] if hint else []),
                       *bd, "--", record["id"]])
  # The whole card is read before the pager starts: less fed a slow pipe can
  # open away from the top.
  script = (f"card=$({render} 2>&1); printf '%s\\n' \"$card\""
            f" | {shlex.join([pager, *options])};"
            f' {shlex.join(back)} >/dev/null 2>&1; exec "$@"')
  return ["-c", str(Path(root).resolve()), "sh", "-c", script, "gmap-card", *details]


def wheel_down():
  """The wheel-down event state, read at call time. Mouse version 1 (macOS ncurses 6.0)
  has no BUTTON5_*; its wheel-down arrives as REPORT_MOUSE_POSITION."""
  return getattr(curses, "BUTTON5_PRESSED", curses.REPORT_MOUSE_POSITION)


def reconcile_seconds(field="reconcile_seconds", default=RECONCILE_SECONDS, off=False):
  """FR 13: the user-configured reconciliation cadence, read fresh; with
  `off`, 0 is allowed (the tracker re-read's "never")."""
  path = sessions.config_path()
  try:
    config = tomllib.loads(path.read_text())
  except OSError:
    return default
  except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
    raise ValueError(f"sidebar config: cannot parse {path}") from exc
  value = config.get("sidebar", {}).get(field, default)
  if (isinstance(value, bool) or not isinstance(value, (int, float))
      or value < 0 or (value == 0 and not off)):
    raise ValueError(f"sidebar config: invalid {field} in {path}")
  return value


def frontend_name(root):
  return sessions.identity(root, "\0sidebar")


def open_frontend(root):
  """Reuse a living sidebar or create one without replacing surviving windows."""
  name = frontend_name(root)
  busy = busy_message(name)
  with sessions.lock(root, "\0sidebar", busy) as fd:
    listed = subprocess.run(
      sessions.command("list-sessions", "-F", "#{session_name}\t#{session_attached}"),
      capture_output=True,
      text=True,
      timeout=10,
    )
    if listed.returncode and not any(
      message in listed.stderr for message in ("no server running", "No such file")
    ):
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
        env = [
          item
          # SR2_HOME carries the discovered Spectre roster into the sidebar.
          for key in ("PATH", "PYTHONPATH", "GMAP_TMUX_SOCKET", "SR2_HOME")
          if key in os.environ
          for item in ("-e", key + "=" + os.environ[key])
        ]
        if attached is None:
          sessions.tmux(
            "new-session",
            "-d",
            "-s",
            name,
            "-c",
            str(root),
            "-x",
            str(size.columns),
            "-y",
            str(size.lines),
            *env,
            sys.executable,
            "-m",
            "gmap.sidebar",
            "--startup",
          )
          # Session-scoped options only; user key bindings stay untouched.
          sessions.tmux("set-option", "-t", name, "mouse", "on")
          if os.environ.get("TMUX"):
            sessions.tmux("set-option", "-t", name, "detach-on-destroy", "off")
        else:
          sessions.tmux(
            "new-window",
            "-d",
            "-t",
            "=" + name + ":",
            "-c",
            str(root),
            *env,
            sys.executable,
            "-m",
            "gmap.sidebar",
            "--startup",
          )
      if select_sidebar(name) is None:
        raise ValueError("tmux: cannot verify created sidebar")
    # The exec'd tmux client inherits the lock and holds it while attached.
    os.set_inheritable(fd, True)
    sessions.attach("=" + name)


def busy_message(name):
  """Return the sidebar-busy rejection, naming attached client ttys and the detach command that frees the sidebar."""
  listed = subprocess.run(
    sessions.command("list-clients", "-t", "=" + name, "-F", "#{client_tty}"),
    capture_output=True,
    text=True,
    timeout=10,
  )
  ttys = (
    [tty for tty in listed.stdout.splitlines() if tty] if listed.returncode == 0 else []
  )
  busy = "controller: another gmap sidebar is open for this root"
  if not ttys:
    return busy
  commands = "; ".join(
    shlex.join(sessions.command("detach-client", "-t", tty)) for tty in ttys
  )
  return (
    f"{busy} (client {', '.join(ttys)}); to take over run: {commands}, then rerun gmap"
  )


def select_sidebar(name):
  """Select the unique living sidebar window, returning its ID when present."""
  rows = sessions.tmux(
    "list-panes",
    "-s",
    "-t",
    "=" + name,
    "-F",
    "#{window_id}\t#{pane_dead}\t#{pane_start_command}",
  ).splitlines()
  panes = [row.split("\t", 2) for row in rows]
  if not panes or any(len(row) != 3 or row[1] not in ("0", "1") for row in panes):
    raise ValueError("tmux: cannot verify frontend panes")
  windows = {
    window
    for window, dead, command in panes
    if dead == "0" and "gmap.sidebar" in command
  }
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
  clients = sessions.tmux(
    "list-clients", "-t", "=" + name, "-F", "#{client_tty}"
  ).splitlines()
  if len(clients) > 1:
    raise ValueError("tmux: cannot identify the current frontend client")
  if clients:
    sessions.tmux("detach-client", "-t", clients[0])


def split_viewer(pane, *command):
  """Open the viewer beside the sidebar pane; return its pane ID."""
  return sessions.tmux("split-window", "-h", "-d", "-t", pane, "-P", "-F", "#{pane_id}", *command)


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
    prefix = label[len("project:") :] if label.startswith("project:") else None
  if prefix and work_id.startswith(prefix + "-") and len(work_id) > len(prefix) + 1:
    return work_id[len(prefix) + 1 :]
  return work_id


def turn_ended(row, session, state):
  """A live session left running: its Stop hook (or exit) ended a turn."""
  if row["state"] != "Alive" or (row.get("session") or {}).get("activity") != "running":
    return False
  return state != "Alive" or (session or {}).get("activity") in (
    "idle", "question", "waiting", "blocked"
  )


def tier(row):
  """Priority tier (FR 31): 1 a Question needs Diego now, 7 is closed.  A live
  row with no activity sorts as Running.  gmap-80: a Blocked dialog (a
  question with options) needs Diego now, so it sorts like Question."""
  if row["state"] == "Alive":
    activity = (row.get("session") or {}).get("activity")
    return {"question": 1, "blocked": 1, "idle": 4}.get(activity, 3)
  if row["state"] in (sessions.UNKNOWN, "Exited"):
    return 2
  if row["record"]["status"] in ("in_progress", "hooked"):
    return 5
  if row["record"]["status"] == "closed":
    return 7
  return 6


def work_key(row):
  record = row["record"]
  # Normalize offsets and fractional seconds before descending chronological order.
  updated = record.get("updated_at")
  try:
    instant = datetime.fromisoformat(updated)
    if instant.tzinfo is None:
      instant = instant.replace(tzinfo=timezone.utc)
    timestamp = instant.timestamp()
  except (TypeError, ValueError):
    timestamp = None
  position = tier(row)
  pinned = harnesses.DISPATCH_SLOT_LABEL in record.get("labels", [])
  if pinned and position in (5, 6):
    position = 5
  return (
    position,
    not pinned,
    timestamp is None,
    -timestamp if timestamp is not None else 0,
    record["id"],
  )


def work_rows(root, records, folders, ledger=None, children=None):
  """One flat list of record rows; tiers depend on session state, so rows are
  priority-sorted after the session probe (FR 1, FR 8).  ledger, when read,
  adds the unselected open records as `ledger` rows and marks every first-level
  record `level1` (the open view)."""
  rows = []
  level1 = tracker.first_level(ledger) if ledger is not None else set()
  chosen = {record["id"] for record in records}
  extra = [record for record in ledger or () if record["id"] not in chosen]
  for record in [*records, *extra]:
    folder, reason = mapping.mapped(record, folders)
    rows.append(
      dict(
        record=record,
        folder=folder,
        reason=reason,
        session=None,
        state=sessions.NOT_STARTED,
        ledger=record["id"] not in chosen,
        level1=record["id"] in level1,
        children=sorted((children or {}).get(record["id"], ()), key=child_key),
      )
    )
  return rows


def draft_row(work_id, title, folder):
  """The row of a session without a bead; gmap:show keeps every path that
  would select it in the tracker away from one."""
  return dict(
    record=dict(id=work_id, title=title, status="open", labels=["gmap:show"]),
    folder=folder, reason="no bead yet", session=None, state=sessions.NOT_STARTED,
    ledger=False, level1=False, children=[],
  )


def children_of(root):
  """tracker.children, or none when that read fails: the ▸ markers are an
  aid, and a failed read must not cost the work list."""
  try:
    return tracker.children(root)
  except (OSError, ValueError, subprocess.SubprocessError):
    return {}


def tracker_reads(root, ledger):
  """The refresh's tracker reads, run at once (gmap-164): each bd call has a
  fixed cost over a slow link, so they overlap instead of queueing.  Returns
  (selected, open records or None, children); a failed selected or open read
  raises as before, children_of keeps its own fallback."""
  with ThreadPoolExecutor(3) as pool:
    selected = pool.submit(tracker.selected, root)
    opened = pool.submit(tracker.open_records, root) if ledger else None
    children = pool.submit(children_of, root)
    return selected.result(), opened.result() if opened else None, children.result()


def child_key(record):
  """Children under their parent: status in STATUS_ORDER, then the ID."""
  status = record.get("status")
  return (STATUS_ORDER.index(status) if status in STATUS_ORDER else len(STATUS_ORDER),
          id_parts(record["id"]))


def id_parts(work_id):
  """The ID with its numbers compared as numbers (pau-91 before pau-148)."""
  return [(0, int(part), "") if part.isdigit() else (1, 0, part)
          for part in re.split(r"(\d+)", work_id) if part]


def cells(text):
  """Display cells for printable Unicode text under terminal width rules."""
  return sum(
    0
    if unicodedata.combining(ch)
    else 2
    if unicodedata.east_asian_width(ch) in ("W", "F")
    else 1
    for ch in text
  )


def clipped(text, width):
  result = ""
  for ch in text:
    if cells(result + ch) > width:
      break
    result += ch
  return result


def pick_precheck(record, harness, agent):
  """gmap-50: the one validation both pick paths (FR 20) run before touching
  the row: the harness/agent must form a valid native command for this record.
  Returns whether the gmap:show write is still owed before the launch."""
  sessions.native_command(harness, record, agent)
  return "gmap:show" not in record.get("labels", [])


# The open view's status order inside a topic: work in hand first.
STATUS_ORDER = ("in_progress", "blocked", "open", "deferred", "pinned", "hooked", "closed")


def topic_key(row):
  """Topic (unfiled last), status in STATUS_ORDER, then the ID with its
  numbers compared as numbers (pau-91 before pau-148)."""
  record, folder = row["record"], row["folder"]
  status = record.get("status")
  return (folder is None, folder["name"].lower() if folder else "",
          STATUS_ORDER.index(status) if status in STATUS_ORDER else len(STATUS_ORDER),
          id_parts(record["id"]))


def topic_cell(row, tail=False, expanded=None):
  """The topic, blank when tail; a child row's tree glyph, or a parent's
  ▸ / ▾ (expanded), takes the cell's last column, so no column shifts."""
  if row.get("child"):
    return " " * (TOPIC_CELLS - FLAG_CELLS - 1) + row["child"]
  room = TOPIC_CELLS - FLAG_CELLS - (0 if expanded is None else 2)
  name = "" if tail else mapping.text(row["folder"]["name"] if row["folder"] else "unfiled")
  if cells(name) > room:
    name = clipped(name, room - 1) + "…"
  name += " " * (room - cells(name))  # Grouped: the topic heads its group only.
  return name if expanded is None else name + " " + ("▾" if expanded else "▸")


def footer_segments(text):
  """Color shortcut tokens while preserving labels and spacing."""
  shortcuts = {
    "j/k,",
    "arrows",
    "Enter",
    "Esc",
    "q",
    "n",
    "c",
    "x",
    "s",
    "?",
    "+",
    "Backspace",
    "Up/Down",
  }
  # A one-character token or a `j/k,` pair is a key (a configured harness or
  # a remapped action); labels are words.
  return [
    (
      part,
      "green" if part in shortcuts or len(part) == 1 or re.fullmatch(r"\S/\S,", part) else None,
    )
    for part in re.split(r"(\s+)", text)
    if part
  ]


def keys_segments(line):
  if "  " not in line or not line or line.startswith(("Icons", "       ")):
    return [(line, None)]
  key, gap, label = re.split(r"( {2,})", line, maxsplit=1)
  return [(key, "green"), (gap + label, None)]


class Palette:
  """Curses colors with dim gray when color 8 is unavailable."""

  def __init__(self, screen):
    self.screen = screen
    self.width = max(min(WIDTH, screen.getmaxyx()[1] - 1), 0)
    self.pairs = {}
    self.colors = 0
    try:
      if curses.has_colors():
        curses.start_color()
        curses.use_default_colors()
        self.colors = curses.COLORS
    except curses.error:
      pass

  def color(self, color):
    if color == GRAY and self.colors < 16:
      return curses.A_DIM
    if color is None or not self.colors:
      return 0
    if color not in self.pairs:
      self.pairs[color] = len(self.pairs) + 1
      curses.init_pair(self.pairs[color], color, -1)
    return curses.color_pair(self.pairs[color])

  def draw(self, screen, y, segments, reverse=False):
    x = 0
    if reverse:
      try:
        screen.addnstr(y, 0, " " * self.width, self.width, curses.A_REVERSE)
      except curses.error:
        pass
    for text, style in segments:
      text = clipped(mapping.text(text), self.width - x)
      attr = (
        curses.A_BOLD
        if style == "bold"
        else self.color(curses.COLOR_RED)
        if style == "error"
        else self.color(
          GRAY if style == "gray" else curses.COLOR_GREEN if style == "green" else style
        )
      )
      if reverse:
        attr |= curses.A_REVERSE
      try:
        screen.addnstr(y, x, text, len(text), attr)
      except curses.error:
        pass
      x += cells(text)
      if x >= self.width:
        break


def row_draw(palette, screen, y, row, id_width, limit, selected, tail=False, expanded=None):
  """Draw one work row: gray topic, colored session and bead icons, gray short
  ID, bold title, gray reason. Truncation drops the reason first, then ends
  the title with an ellipsis; the icon and ID columns never shift (FR 1-7)."""
  record = row["record"]
  session_glyph, session_color = SESSION_ICONS.get(
    row["state"], ("?", curses.COLOR_RED)
  )
  activity_icon = (
    ACTIVITY_ICONS.get((row.get("session") or {}).get("activity"))
    if row["state"] == "Alive"
    else None
  )
  if activity_icon:
    session_glyph, session_color = activity_icon
  if row.get("starting"):
    session_glyph, session_color = SESSION_ICONS[sessions.NOT_STARTED]  # FR 20.
  bead_glyph, bead_color = BEAD_ICONS.get(record["status"], ("-", GRAY))
  short = mapping.text(short_id(record["id"], row["folder"]))
  title = mapping.text(record["title"])
  reason = mapping.text(row["reason"]) if row["reason"] else ""
  topic = topic_cell(row, tail, expanded)
  flag_color = PRIORITY_FLAGS.get(record.get("priority"))
  flag = " " if flag_color is None else "⚐" if flag_color == curses.COLOR_YELLOW and not palette.colors else "⚑"
  fixed = TOPIC_CELLS + 6 + id_width
  if cells(title) > limit - fixed:
    title, reason = clipped(title, max(limit - fixed - 1, 0)) + "…", ""
  elif fixed + cells(title) + (3 + cells(reason) if reason else 0) > limit:
    reason = ""
  segments = [
    (flag + " " * (FLAG_CELLS - 1), flag_color),
    (topic, "gray"),
    (" ", None),
    (session_glyph, session_color),
    (" ", None),
    (bead_glyph, bead_color),
    (" ", None),
    (short + " " * (id_width - cells(short)), "gray"),
    (" ", None),
    (title, "gray" if row.get("child") and record["status"] == "closed" else "bold"),
  ]
  if reason:
    segments.append((" ", None))
    segments.append(("(" + reason + ")", "gray"))
  palette.draw(screen, y, segments, reverse=selected)


class Sidebar:
  @property
  def message(self):
    return self._message

  @message.setter
  def message(self, value):
    # The message line shows a failure in red only while its text is the
    # failure's; any later non-failure message clears the red (gmap-44).
    self._message = value
    self.failed = False

  def __init__(self, root, viewer, runner=None):
    """runner: an Executor for background reads (FR 16); None reads synchronously."""
    self.root, self.viewer, self.runner = root, viewer, runner
    self._read = None  # The in-flight tracker+discovery read (a Future).
    self._again = False  # One follow-up tracker read was requested (FR 17).
    self._tmux = None  # The in-flight tmux-state read (a Future).
    self._tmux_again = False  # One follow-up tmux-state read was requested.
    self._tmux_next = None  # Fresh tracker rows the follow-up must read.
    self._done = []  # Completed reads not yet applied (held behind a modal).
    self._synced = 0  # Synchronous refreshes; older background rows are stale.
    self._writes = []  # Queued tracker writes, oldest first; only the head runs.
    self._epoch = 0  # Settled writes; a read requested before the latest is stale.
    self._hidden = {}  # Hidden row IDs -> whether their hide write completed.
    self._launches = []  # Write-dependent launches in flight: (job, starting row).
    self._launched = 0  # Completed launches; tags which tmux reads follow them.
    self._tags = {}  # tmux-state read job -> _launched when it was requested.
    self._failed = ""  # A write failure held while a modal is open (FR 22).
    self._message = ""  # The message line's content; failures set it red-flagged.
    self.saving = False  # q waits here for queued writes (FR 24).
    self.rows, self.index, self.shown, self.top = [], None, None, 0
    self.follow = True
    self.active = True
    self.all_rows = []
    self.error = ""
    self.keys = False
    self.picker = None
    self.agent_choice = None
    self.confirm = None
    self.query, self.searching = "", False  # The / search over the work list.
    self.ledger = False  # a's third state: first-level open records of the ledger.
    self.pane_width = WIDTH  # Sidebar pane width; the user's divider drag updates it.
    self._window_cols = None  # Last seen window width, to tell a drag from a window resize.
    self.warmup = True  # FR 31: per sidebar run, kept across refreshes.
    self._pastes = []  # FR 30: pending pastes of this run's starts, polled by run().
    self._tokens = set()  # FR 26: unknown-token warnings already shown this run.
    self._results = {}  # Launch links FR 8: result file name -> when first seen.
    self.reconcile_seconds = reconcile_seconds()
    # Beads change outside the sidebar (agents, intake, a shell): re-read the
    # tracker on this cadence, and when a session's turn ends (apply_read).
    self.tracker_seconds = reconcile_seconds("tracker_seconds", TRACKER_SECONDS, off=True)
    self._tracker_due = time.monotonic() + (self.tracker_seconds or 0)
    # FR 10: the origin and index checks' cadence, read once at startup like
    # tracker_seconds; 0 turns both network checks off (the installed check
    # keeps running).
    self.update_check_seconds = reconcile_seconds(
        "update_check_seconds", UPDATE_CHECK_SECONDS, off=True)
    self._reconcile = time.monotonic() + self.reconcile_seconds
    self._held_rows = (
      None  # None = no held read; dict = held states; False = held read failed
    )
    # Update notice (FR 1-10): the running build, read once; the result
    # flags of the installed, origin and index checks.
    self.update_start = update.running()
    self.update_installed = False
    self.update_origin = False
    self.update_index = False
    self._origin_due = time.monotonic() + (self.update_check_seconds or 0)
    self._origin_thread = None  # At most one network check in flight (FR 8).
    self._quit = False  # A result landing after quit is discarded.
    # gmap-186 (session restore slice 2): the snapshot candidates for this
    # root, computed once at start after the first pane read, and the restore
    # modal state (None when closed).
    self.restore_entries = []
    self.restore = None
    self.refresh()
    self.load_restore_candidates()

  def load_restore_candidates(self):
    """gmap-186 FR 5: read the snapshot and compute this root's candidates
    (entries whose session has no live owned pane).  A snapshot IO failure
    warns once in the status line and leaves no offer; a corrupt file reads
    as empty (inherited from snapshot_read)."""
    try:
      entries = sessions.snapshot_read()
      self.restore_entries = sessions.restore_candidates(self.root, entries)
    except ValueError as exc:
      self.restore_entries = []
      self.message = str(exc)

  def refresh(self):
    try:
      self.load_harnesses()  # FR 1: the registry and key map, once per refresh.
    except ValueError as exc:
      self.error = str(exc)  # An unparseable config: keep the last rows and maps.
      return
    if getattr(self, "runner", None) is not None:
      self.request_read()
      return
    self.refresh_now()

  def load_harnesses(self):
    """FR 14-16, 19-22: read the registry and the effective action keys and
    rebuild every string and key map built from them (NFR Cost: never per
    keypress).  Their warnings are the status message until a refresh
    produces none."""
    self.key_map, self.registry, self.harness_warnings = harnesses.load()
    self.quick, quick_warnings = harnesses.load_quick(self.key_map, self.registry)
    self.harness_warnings = [*self.harness_warnings, *quick_warnings]
    keys = self.key_map
    self.help = help_line(keys, self.registry, getattr(self, "quick", {}).values())
    self.picker_help = picker_help(keys, self.registry)
    self.agent_help = agent_help(keys)
    self.key_lines = keys_lines(keys, self.registry, getattr(self, "warmup", True),
                                getattr(self, "quick", {}).values(),
                                (getattr(self, "update_start", None) or {}).get("version"))
    self.placeholder = placeholder_text(self.registry)
    self.harness_keys = {ord(e["key"]): name for name, e in self.registry.items()}
    self.actions = {
      ord(keys["down"]): lambda: self.move(1),
      curses.KEY_DOWN: lambda: self.move(1),
      ord(keys["up"]): lambda: self.move(-1),
      curses.KEY_UP: lambda: self.move(-1),
      curses.KEY_RIGHT: lambda: self.expand(True),
      curses.KEY_LEFT: lambda: self.expand(False),
      10: self.open,
      13: self.open,
      curses.KEY_ENTER: self.open,
      ord(keys["refresh"]): self.refresh,
      ord(keys["new"]): self.open_picker,
      ord(keys["active"]): self.toggle_active,
      ord(keys["hide"]): self.hide,
      ord(keys["warmup"]): self.toggle_warmup,
      ord(keys["view"]): self.read,
      ord(keys["search"]): self.search,
      4: self.ask_close,
    }
    for code, name in self.harness_keys.items():
      self.actions[code] = lambda name=name: self.start(name)
    for name, entry in getattr(self, "quick", {}).items():
      self.actions[ord(entry["key"])] = lambda name=name: self.quick_start(name)
    self.message = "; ".join(self.harness_warnings)

  def refresh_now(self):
    try:
      records, ledger, children = tracker_reads(self.root, self.wants_ledger())
      folders, warnings = mapping.discover(self.root)
    except (OSError, ValueError) as exc:
      self.error = str(exc)  # Keep the last rows; existing terminals continue.
      return
    selected = self.selected()
    warnings = [*getattr(self, "harness_warnings", ()), *warnings]
    self.error, self.message = "", "; ".join(warnings)
    self.all_rows = self.unhidden(work_rows(self.root, records, folders, ledger, children))
    self._synced = getattr(self, "_synced", 0) + 1
    self.reconcile_sessions(selected)
    self.snapshot_warning()

  def request_read(self):
    """FR 17: the tracker+discovery read (startup, r, post-write); at most
    one at a time, and a request while one runs schedules exactly one
    follow-up.  Its rows then get their own tmux-state read (collect)."""
    self._tracker_due = time.monotonic() + (getattr(self, "tracker_seconds", 0) or 0)
    if self._read is None:
      self._read = self.runner.submit(self.fetch, (self._synced, self._epoch))
    else:
      self._again = True

  def request_states(self, fresh=None):
    """FR 13/17: the tmux-state read, its own kind, so reconciliation and
    the post-launch read start no bd process and never wait behind a
    tracker read.  fresh is a tracker read's (rows, warnings, synced); None
    reads the rows held now.  One at a time with exactly one follow-up,
    which keeps queued fresh rows over a plain re-read."""
    if self._tmux is None:
      read = fresh or (list(self.all_rows), None, None)  # Snapshot on the loop.
      self._tmux = self.runner.submit(self.fetch_states, *read)
      self._tags[self._tmux] = self._launched  # FR 20: launches it follows.
      return
    self._tmux_again = True
    if fresh is not None:
      self._tmux_next = fresh

  def fetch(self, synced):
    """Background read: tracker and manifests (no tmux read)."""
    records, ledger, children = tracker_reads(self.root, self.wants_ledger())
    folders, warnings = mapping.discover(self.root)
    return work_rows(self.root, records, folders, ledger, children), warnings, synced

  def wants_ledger(self):
    """The open view and a search cover unselected records too."""
    return getattr(self, "ledger", False) or bool(getattr(self, "query", ""))

  def load_ledger(self):
    """Read the whole ledger now (entering the open view or a search) unless
    the held rows already have it; later refreshes keep reading it."""
    if any(row.get("level1") or row.get("ledger") for row in self.all_rows):
      return
    try:
      ledger = tracker.open_records(self.root)
      folders, _ = mapping.discover(self.root)
      children = children_of(self.root)
    except (OSError, ValueError) as exc:
      self.message = str(exc)
      return
    held = {row["record"]["id"]: row for row in self.all_rows}
    level1 = tracker.first_level(ledger)
    for row in held.values():
      row["level1"] = row["record"]["id"] in level1
    self.all_rows += self.unhidden([
      row for row in work_rows(self.root, [], folders, ledger, children)
      if row["record"]["id"] not in held
    ])

  def fetch_states(self, rows, warnings, synced):
    """Background read: one batched tmux read; the states apply on the loop."""
    read = self._reconcile_rows(rows)
    states = [(item[0]["record"]["id"],) + item[1:] for item in read]
    rows = [item[0] for item in read]
    return rows, warnings, synced, states

  def collect(self):
    """FR 16/15: take finished reads without waiting and start follow-ups (a
    tracker read's rows get their own tmux-state read), then apply completed
    reads in order unless a modal is open (then they are held)."""
    self.collect_candidates()
    self.collect_writes()
    self.collect_launches()
    if getattr(self, "_failed", "") and not self.modal():
      # FR 22: shown once no modal is open; the red flag rides with this
      # assignment and clears on the next ordinary message (gmap-44).
      self._message = self._failed
      self.failed = True
      self._failed = ""
    job = getattr(self, "_tmux", None)
    if job is not None and job.done():
      self._tmux = None
      self._done.append(job)
      if self._tmux_again:
        fresh, self._tmux_again, self._tmux_next = self._tmux_next, False, None
        self.request_states(fresh)
    job = getattr(self, "_read", None)
    if job is not None and job.done():
      self._read = None
      if self._again:
        self._again = False
        self.request_read()
      if job.exception() is None:
        self.request_states(job.result())
      else:
        self._done.append(job)  # The failure is reported when applied.
    if not getattr(self, "_done", None) or self.modal():
      return
    done, self._done = self._done, []
    for job in done:
      self.apply_read(job)

  def collect_candidates(self):
    """FR 18: apply the picker's finished candidate read.  Only the read of
    the topic whose record step is showing is tracked; an abandoned read is
    dropped on Esc, so its result is never shown.  A failed read returns to
    the topic list with its error, as the synchronous read does."""
    picker = getattr(self, "picker", None)
    job = picker.get("loading") if picker else None
    if job is None or not job.done():
      return
    picker["loading"] = None
    exc = job.exception()
    if exc is None:
      picker["records"] = job.result()
    elif isinstance(exc, (OSError, ValueError)):
      if picker["step"] == "record":
        picker.update(step="topic", index=picker["topics"].index(picker["topic"]))
      else:
        # gmap-43: '+' advanced off the record step while the read ran; keep
        # the failure for the Esc back to that step, which would clear it.
        picker["failed"] = str(exc)
      self.message = str(exc)
    else:
      raise exc

  def queue_write(self, settle, fn, *args):
    """FR 21: queue a tracker write behind earlier ones.  Writes run one at
    a time in issue order and are never cancelled; settle(exc) runs on the
    loop when the write completes (exc is None on success)."""
    self._writes.append(dict(job=None, work=(fn, args), settle=settle))
    if len(self._writes) == 1:
      self.start_write()

  def start_write(self):
    if self._writes:
      fn, args = self._writes[0]["work"]
      self._writes[0]["job"] = self.runner.submit(fn, *args)

  def collect_writes(self):
    """FR 21/22: settle the finished head write, then start the next one; a
    failure undoes only its own change and later writes still run."""
    writes = getattr(self, "_writes", None)
    if not writes or not writes[0]["job"].done():
      return
    write = writes.pop(0)
    self._epoch += 1  # Reads requested before now are stale.
    exc = write["job"].exception()
    if exc is not None and not isinstance(exc, (OSError, ValueError)):
      raise exc
    write["settle"](exc)
    self.start_write()

  def settle_hide(self, row, exc):
    """FR 19/22: a done hide stays hidden until a later read applies; a
    failed one returns its row without moving the selection, in red."""
    work_id = row["record"]["id"]
    if exc is None:
      self._hidden[work_id] = True
      if not self.saving:
        self.request_read()  # FR 10/17: the post-write refresh.
      return
    del self._hidden[work_id]
    self.all_rows.append(row)
    self.filter_rows(self.selected())
    self._failed = str(exc)

  def settle_select(self, row, exc):
    """FR 20-22, 24: the add-label write behind a starting row finished."""
    if exc is None:
      row["record"].setdefault("labels", []).append("gmap:show")
    self.settle_start(row, exc)

  def settle_create(self, pending, created, topic, exc):
    """FR 20-22: the create finished.  The pending record becomes the created
    one in place; a starting row waiting on it launches, else nothing does."""
    row = next((r for r in self.all_rows if r["record"] is pending), None)
    picker = self.picker
    if exc is None:
      pending.update(created[0])
      if picker and picker.get("topic") is topic:
        picker["records"].insert(0, pending)
    elif picker and picker.get("record") is pending and picker["step"] == "harness":
      picker["step"] = "record"  # Undo: the record to launch does not exist.
    if row is not None:
      self.settle_start(row, exc)
    elif exc is None:
      if not self.saving:
        self.request_read()
    else:
      self._failed = str(exc)

  def settle_start(self, row, exc):
    """FR 22/24: launch after a successful write unless q is saving; a failed
    write removes the starting row and shows its error in red."""
    if exc is None and not self.saving:
      self.request_read()  # FR 17: the post-write refresh.
      self.launch_start(row)
      return
    self.drop_start(row)
    if exc is not None:
      self._failed = str(exc)
      self.report(row["starting"].get("request"), False, str(exc))

  def launch_start(self, row):
    """FR 20: the launch by the record's full ID runs in the background.
    Launch links: a handed-off start is gmap start's, warmup on plus the
    link's prompt (Goals, FR 9-10), whatever this run's toggle."""
    harness, agent = row["starting"]["launch"]
    start = row["starting"]
    # A handed-off request and a quick start carry a prompt: warmup on plus it.
    job = self.runner.submit(
      sessions.launch, self.root, dict(row["record"]), row["folder"], harness, agent,
      **(dict(prompt=start["prompt"]) if "prompt" in start else self.warmup_off(start["warmup"])),
    )
    self._launches.append((job, row))

  def report(self, path, ok, line):
    """Launch links FR 8: the result of a handed-off request (path None: a
    sidebar start, which has none) for its CLI."""
    if path is None:
      return
    try:
      links.report(path, ok, line)
    except OSError as exc:
      self.message = f"launch: cannot write the result of {path.name}: {exc}"
      return
    self._results[path.with_suffix(".result").name] = time.monotonic()

  def poll_launches(self):
    """Launch links FR 8, NFR: list the root's launch directory; claim each
    request in file-name order and take it, and remove a result still there
    one reconcile_seconds after it was written (its CLI is gone).  An empty
    or missing directory costs this one listing: no runner job, tracker read
    or tmux read.  Not while q waits for writes: the CLI falls back."""
    if getattr(self, "runner", None) is None or getattr(self, "saving", False):
      return
    directory = links.launch_dir(self.root)
    try:
      names = sorted(os.listdir(directory))
    except OSError:
      return
    if not names:
      return
    now, wait = time.monotonic(), getattr(self, "reconcile_seconds", RECONCILE_SECONDS)
    self._results = {k: v for k, v in getattr(self, "_results", {}).items() if k in names}
    for name in names:
      path = directory / name
      if name.endswith(".result") and now >= self._results.setdefault(name, now) + wait:
        links.remove(path.with_suffix(".json"))
        del self._results[name]
      elif name.endswith(".json") and not name.startswith("."):
        claimed = links.claim(path)
        if claimed is not None:
          self.take_request(path, claimed)

  def take_request(self, path, claimed):
    """Launch links FR 8, 11, NFR: run a claimed request through the
    picker's start path (pick_harness_background): a starting row, selected,
    then the gmap:show write when the bead lacks it, then the launch.  A
    malformed request is removed and named in the status line; a starting
    row or an owned session fails it at once, nothing changed."""
    try:
      request = links.read_request(claimed)
    except ValueError:
      claimed.unlink(missing_ok=True)
      self.message = f"launch: removed malformed request {path.name}"
      return
    bead, harness, agent = request["bead"], request["harness"], request["agent"]
    held = next((r for r in self.all_rows if r["record"]["id"] == bead), None)
    try:
      if held is not None and held.get("starting"):
        raise ValueError(f"{bead} is already starting")
      links.check_session(self.root, bead)  # FR 11: again, fresh.
      sessions.native_command(harness, {"id": bead}, agent)
    except ValueError as exc:
      self.report(path, False, str(exc))
      return
    # An unselected bead's row shows at once; its record arrives with the write.
    record, folder, reason = ((held["record"], held["folder"], held["reason"]) if held
                              else (dict(id=bead, title=bead, status="open", labels=[]), None, ""))
    row = dict(
      record=record, folder=folder, session=None, state="Alive", reason="starting…",
      starting=dict(launch=(harness, agent), reason=reason, launched=None, request=path,
                    prompt=request["prompt"]),
    )
    self.all_rows = [r for r in self.all_rows if r is not held] + [row]
    self.filter_rows(row)
    if held is not None and "gmap:show" in record.get("labels", []):
      self.launch_start(row)
      return
    fetched = []
    self.queue_write(lambda exc: self.settle_request(row, fetched, exc),
                     lambda: fetched.append(self.fetch_record(bead)))

  def fetch_record(self, bead):
    """Background: the record's read and gmap:show write (links.label), and
    its folder."""
    record = links.label(self.root, bead)
    return (record, *mapping.mapped(record, mapping.discover(self.root)[0]))

  def settle_request(self, row, fetched, exc):
    """The write behind a handed-off start finished: the row takes the read
    record and its folder, then launches as settle_start does."""
    if exc is None:
      record, row["folder"], row["starting"]["reason"] = fetched[0]
      row["record"].update(record)
    self.settle_start(row, exc)

  def warmup_off(self, enabled=None):
    """FR 31: launch()'s keyword for a start while the toggle is OFF; ON
    passes nothing, so the call is today's."""
    if enabled is None:
      enabled = getattr(self, "warmup", True)
    return {} if enabled else {"warmup": False}

  def collect_launches(self):
    """FR 20/22: a launched starting row waits for a tmux read requested after
    it; a failed launch removes it, reports as launches do and re-reads, so
    the record, which keeps gmap:show, returns as an ordinary row."""
    for job, row in [item for item in getattr(self, "_launches", []) if item[0].done()]:
      self._launches = [item for item in self._launches if item[0] is not job]
      exc = job.exception()
      # gmap-187: a restore launch settles its modal row and, on success,
      # drops the snapshot entry; a failure keeps the entry (FR 8).
      restore = row["starting"].get("restore") if row.get("starting") else None
      if exc is None:
        self._launched += 1
        session = job.result()
        # FR 10 (gmap-130): a no-inject launch's warning rides the result
        # line, not the status; pop it before briefed() drains "warnings".
        # A real launch session is a dict; anything but a non-empty string
        # is no warning.
        launch_warning = session.pop("launch_warning", None) if isinstance(session, dict) else None
        if not isinstance(launch_warning, str) or not launch_warning:
          launch_warning = None
        row["session"], row["starting"]["launched"] = self.briefed(session), self._launched
        self.request_states()  # FR 13/17, B12: post-launch tmux-state read.
        self.focus_started(row)
        self.report(row["starting"].get("request"), True,
                    f"started {row['record']['id']} ({row['starting']['launch'][0]})"
                    + (f"; {launch_warning}" if launch_warning else ""))
        if restore is not None:
          self.restore_settled(restore, None)
      elif isinstance(exc, (OSError, ValueError, subprocess.SubprocessError)):
        self.drop_start(row)
        self.message = str(exc)
        self.request_read()
        self.report(row["starting"].get("request"), False, str(exc))
        if restore is not None:
          self.restore_settled(restore, exc)
      else:
        raise exc

  def briefed(self, session):
    """FR 30-32: a sidebar start's session.  Its briefing warnings become the
    status, and a fresh paste start's pending paste joins the polls run()
    makes; the session is returned without either."""
    paste = session.pop("paste", None) if session else None
    if paste:
      self._pastes.append(
        dict(paste, session=session["name"], deadline=time.monotonic() + paste["paste_wait"], due=0)
      )
    self.warn(session.pop("warnings", []) if session else [])
    return session

  def warn(self, warnings):
    """Show warmup warnings in the status after what it already holds; FR 26:
    an unknown-token warning shows once per sidebar run."""
    if not warnings:
      return
    shown = [w for w in warnings if w not in self._tokens]
    self._tokens.update(w for w in warnings if w.startswith("warmup: unknown token "))
    if shown:
      self.message = "; ".join(filter(None, [self.message, *shown]))

  def poll_pastes(self):
    """FR 30: the loop owns its starts' pastes, polling each pane once per
    second until it pastes, is cancelled or times out.  The viewer showing
    the pane is this sidebar's own client, so one attached client is allowed;
    open() cancels the paste of the pane it focuses."""
    now = time.monotonic()
    for paste in [p for p in getattr(self, "_pastes", ()) if p["due"] <= now]:
      warnings = sessions.paste_poll(
        paste["session"], paste["text"], paste["harness"], paste["paste_wait"],
        paste["deadline"], clients=1,
      )
      if warnings is None:
        paste["due"] = now + 1
        continue
      self._pastes.remove(paste)
      self.warn(warnings)

  def drop_start(self, row):
    self.all_rows = [r for r in self.all_rows if r is not row]
    self.filter_rows(self.selected())

  def unhidden(self, rows):
    """FR 21: drop hidden rows from fresh tracker rows.  Hides whose write
    completed before this read was requested are in the read: release them."""
    hidden = getattr(self, "_hidden", {})
    rows = [row for row in rows if row["record"]["id"] not in hidden]
    for work_id in [key for key, done in hidden.items() if done]:
      del hidden[work_id]
    return rows

  def apply_read(self, job):
    """FR 15: apply one completed read.  Fresh tracker rows replace the held
    rows and clear the error; a plain tmux re-read, or tracker rows read
    before a later synchronous refresh, updates states in place.  A failed
    read keeps the last rows and reports the error."""
    tag = self._tags.pop(job, None)  # The launches this tmux read follows.
    try:
      rows, warnings, synced, states = job.result()
    except (OSError, ValueError) as exc:
      self.error = str(exc)  # Keep the last rows; existing terminals continue.
      return
    self.snapshot_warning()
    if warnings is not None and synced[1] != self._epoch:
      # FR 21: requested before the latest write completed; discard it.
      if self._read is None:
        self.request_read()
      return
    selected = self.selected()
    drafts = [row for row in self.all_rows
              if sessions.is_draft(row["record"]["id"]) and not row.get("starting")]
    if warnings is not None and synced[0] == self._synced:
      self.error = ""
      warnings = [*getattr(self, "harness_warnings", ()), *warnings]
      if warnings:
        self.message = "; ".join(warnings)
      # FR 20/21: starting rows outlive every tracker read.
      starts = [row for row in self.all_rows if row.get("starting")]
      ids = {row["record"]["id"] for row in starts}
      self.all_rows = [
        row for row in self.unhidden(rows) if row["record"]["id"] not in ids
      ] + starts
    held = {row["record"]["id"]: row for row in self.all_rows}
    ended = False
    for work_id, session, state, reason in states:
      row = held.get(work_id)
      if warnings is None and row is not None and turn_ended(row, session, state):
        ended = True
      start = row and row.get("starting")
      if start:
        if start["launched"] is None or tag is None or tag < start["launched"]:
          continue  # FR 20: read before the launch completed; keep starting.
        row["reason"] = start["reason"]
        del row["starting"]
      if (row is not None and row in drafts and state == sessions.NOT_STARTED
          and row["session"] and sessions.origin(row["session"])):
        ended = True  # Adopted: the tracker read brings its bead's row.
        continue
      if row is not None:
        row["session"], row["state"] = session, state
        if reason:
          row["reason"] = reason
    names = {(row["session"] or {}).get("name") for row in self.all_rows}
    for row in drafts:
      name = (row["session"] or {}).get("name")
      if (name and name not in names and row["record"]["id"] not in held
          and not row.get("gone") and sessions.origin(row["session"])):
        # Adopted after the tracker read, before the tmux one: its bead comes
        # with the next read, and the selection must not move meanwhile.
        row["gone"] = ended = True
        self.all_rows.append(row)
    self.filter_rows(selected)
    if ended:  # The agent may have changed its bead: read the tracker.
      self.request_read()

  def reading(self):
    """A background read of either kind, a queued write, a write-dependent
    launch or the picker's candidate read is in flight (FR 23)."""
    picker = getattr(self, "picker", None)
    return bool(getattr(self, "_writes", None) or getattr(self, "_launches", None)) or any(
      getattr(self, name, None) is not None for name in ("_read", "_tmux")
    ) or bool(picker and picker.get("loading") is not None)

  def modal(self):
    """The picker, agent chooser, keys panel or close prompt is open (getattr
    keeps hand-built sidebars working)."""
    return (
      getattr(self, "picker", None) is not None
      or getattr(self, "agent_choice", None) is not None
      or getattr(self, "restore", None) is not None
      or getattr(self, "keys", False)
      or getattr(self, "confirm", None) is not None
    )

  def _reconcile_rows(self, rows):
    """One batched tmux read for the given rows, in their display (sorted)
    order; returns each row's (session, state, reason).  When the per-row
    probe gmap.sessions.status is substituted (the frozen test seam), the
    reads are routed through it row by row."""
    if sessions.status is _status:
      results = sessions.status_all(self.root, [row["record"]["id"] for row in rows])
      rows = [*rows, *self.draft_rows(results, rows)]
      values = [results[row["record"]["id"]] for row in rows]
    else:
      values = [sessions.status(self.root, row["record"]["id"]) for row in rows]
    return [(row,) + value for row, value in zip(rows, values)]

  def draft_rows(self, results, rows):
    """Rows for the read's draft sessions that no given row covers: the
    tracker knows none of them, so the session is their only source."""
    held = {row["record"]["id"] for row in rows}
    drafts = [work_id for work_id in results if sessions.is_draft(work_id) and work_id not in held]
    folders = mapping.discover(self.root)[0] if drafts else []
    out = []
    for work_id in drafts:
      entry = getattr(self, "quick", {}).get(work_id[1:].rpartition("-")[0], {})
      cwd = (results[work_id][0] or {}).get("workspace")
      folder = next((f for f in folders if str(Path(f["path"]).resolve()) == cwd), None)
      out.append(draft_row(work_id, entry.get("title", "No bead yet"), folder))
    return out

  def snapshot_warning(self):
    """A snapshot IO warning from the latest pane read, shown once."""
    warning = sessions.take_snapshot_warning(self.root)
    if warning:
      self.message = warning
    return warning

  def reconcile_sessions(self, selected, apply=True):
    """FR 13/FR 15: one batched tmux read over the full selected dataset,
    applied on r, after a launch and on each reconciliation.  A failed
    read never leaves rows half-updated: the previous rows survive and the
    error is reported, as a failed Refresh does (apply=False is the read
    only: it still reports and touches nothing — the holding path).
    The dataset is the bead track itself (work_rows over tracker.selected),
    so records selected outside gmap reach reconciliation and the read
    covers every selected record, not only the rows on display.  In-place
    sync keeps the list the sidebar holds (and the frozen tests capture)
    authoritative across the reconciliation: surviving rows keep their
    identity, new rows are appended, dropped rows vanish."""
    try:
      # The full selected dataset from the bead track (work_rows over
      # tracker.selected): records selected outside gmap reach
      # reconciliation, not only the rows on display.  A held read
      # (the modal is open) reuses the rows already held so the
      # scheduled read costs exactly one list-panes call.
      # The full selected dataset from the bead track: the batched read
      # covers every selected record (records selected outside gmap reach
      # reconciliation).  A held read (the modal is open) reuses the rows
      # already held so the scheduled read costs exactly one list-panes
      # call.  When the per-row seam is substituted, the reads follow the
      # row display order (the order of self.all_rows after filter_rows).
      if sessions.status is not _status or not apply:
        rows = list(self.all_rows)
      else:
        rows = self.unhidden(work_rows(
          self.root, tracker.selected(self.root), mapping.discover(self.root)[0]
        ))
      read = self._reconcile_rows(rows)
      rows = [item[0] for item in read]
    except (OSError, ValueError) as exc:
      self.error = str(exc)  # Keep the last rows; existing terminals continue.
      return False
    self.snapshot_warning()
    if apply:
      for item in read:
        row, (session, state, reason) = item[0], item[1:]
        row["session"], row["state"] = session, state
        if reason:
          row["reason"] = reason
      # In-place sync by record identity: the bead track may reorder
      # records between reconciliations, so the read rows arrive in a
      # different order than the held rows.  Surviving rows keep their
      # identity (the list the tests hold stays authoritative).  New
      # records selected outside gmap are appended; dropped records
      # vanish.
      held = {r["record"]["id"]: r for r in self.all_rows}
      seen = set()
      for row in rows:
        rid = row["record"]["id"]
        old = held.get(rid)
        if old is None:
          held[rid] = row
        else:
          old["session"] = row["session"]
          old["state"] = row["state"]
          if row["reason"]:
            old["reason"] = row["reason"]
        seen.add(rid)
      for rid in [r for r in held if r not in seen]:
        del held[rid]
      kept_order = [
        r["record"]["id"] for r in self.all_rows if r["record"]["id"] in seen
      ]
      new_order = [
        r["record"]["id"] for r in rows if r["record"]["id"] not in set(kept_order)
      ]
      self.all_rows[:] = [held[rid] for rid in kept_order + new_order]
      self.filter_rows(selected)
      return True
    # Held read (apply=False): store the read states for application on
    # close.  Do NOT update the rows (they keep their previous state).
    return {item[0]["record"]["id"]: item[1:] for item in read}

  def reconcile_due(self):
    """FR 13/FR 15: on the configured cadence the batched agent-track read runs, even
    while the picker, agent chooser, keys panel or close prompt is open;
    its results are then HELD — the rows carry the new states but the
    display (filtering and sort) is not refreshed — and are applied exactly
    once when the modal closes: a filter-only refresh, no second read.  A
    failed read keeps the previous rows and its reported error.  When this
    sidebar has no agent-track schedule (a hand-built sidebar; the frozen
    fixture contract) there is nothing to reconcile, and the modal flags
    fall back through getattr for the same reason."""
    modal = self.modal()
    # A hand-built sidebar (the frozen fixture contract) has no agent-track
    # schedule and no held read: the whole method is a no-op for it, so
    # both reads fall back through getattr.
    deadline = getattr(self, "_reconcile", None)
    if deadline is None:
      return
    self.update_due()
    if getattr(self, "runner", None) is not None:
      # Background reads are held behind a modal by collect().
      if time.monotonic() >= deadline:
        self._reconcile = time.monotonic() + self.reconcile_seconds
        self.request_states()  # B12: tmux state only, no bd process.
      if getattr(self, "tracker_seconds", 0) and time.monotonic() >= self._tracker_due:
        self.request_read()
      return
    held = getattr(self, "_held_rows", None)
    if modal:
      if time.monotonic() >= deadline:
        # The read genuinely runs on schedule behind the modal; only
        # its application is held until the modal closes.
        self._reconcile = time.monotonic() + self.reconcile_seconds
        # apply=False: the read runs but does NOT update the rows.
        # The states are stored in _held_rows for application on close.
        self._held_rows = self.reconcile_sessions(None, apply=False)
      return
    if held is not None:
      self._held_rows = None
      self._reconcile = time.monotonic() + self.reconcile_seconds
      if held:
        # The held read succeeded while the modal was open.  Apply the
        # stored states to the rows (no second tmux read), then refresh
        # the display (filter, sort, selection).
        for row in self.all_rows:
          rid = row["record"]["id"]
          if rid in held:
            session, state, reason = held[rid]
            row["session"], row["state"] = session, state
            if reason:
              row["reason"] = reason
        self.filter_rows(self.selected())
      # A failed held read (held is False) keeps the previous rows and
      # its reported error; closing the modal applies nothing and does
      # not clear the error.
    elif time.monotonic() >= self._reconcile:
      self._reconcile = time.monotonic() + self.reconcile_seconds
      self.reconcile_sessions(self.selected())

  def update_due(self):
    """FR 3-10, NFR Cost/Timeout: on each reconcile tick the installed check
    compares the PATH gmap's build with the recorded running one, and every
    update_check_seconds a network check runs on its own daemon thread — a
    git install's remote answers ls-remote (FR 4), an index install the
    newest PyPI release (FR 9) — never the tracker runner, at most one at a
    time.  All are silent: none ever writes a status message.  A missing
    gmap or an unreadable installed record clears the installed flag; a
    failed origin or index check leaves the previous result unchanged."""
    start = getattr(self, "update_start", None)
    if not update.tracking(start):
      return
    now = time.monotonic()
    if now >= getattr(self, "_reconcile", float("inf")):
      self.update_installed = update.installed_update(start, update.installed())
    if not getattr(self, "update_check_seconds", 0):
      return  # FR 10: 0 turns both network checks off; the installed check
      # above keeps running.
    target = update.origin(start)
    index_version = None if target is not None else update.index(start)
    if target is None and index_version is not None:
      # FR 9: an index install asks PyPI; a git install asks its origin (FR 4).
      check, args = self._index_check, (index_version,)
    elif target is not None:
      check, args = self._origin_check, target
    else:
      return  # Neither kind: nothing to ask.
    thread = getattr(self, "_origin_thread", None)
    if (now < getattr(self, "_origin_due", float("inf"))
        or (thread is not None and thread.is_alive())):
      return
    self._origin_due = now + self.update_check_seconds
    self._origin_thread = threading.Thread(target=check, args=args, daemon=True)
    self._origin_thread.start()

  def _origin_check(self, url, revision, commit):
    head = update.origin_head(url, revision)
    # FR 7-8: a failed check keeps the previous result; a late one is dropped.
    if head is not None and not getattr(self, "_quit", False):
      self.update_origin = head != commit

  def _index_check(self, version):
    newest = update.index_version()
    # FR 7-9: a failed check keeps the previous result; a late one is dropped.
    if newest is not None and not getattr(self, "_quit", False):
      self.update_index = newest != version

  def filter_rows(self, selected):
    if self.wants_ledger():
      self.load_ledger()  # A tracker read begun before the ledger was wanted lacks it.
    self.all_rows.sort(key=work_key)
    query = getattr(self, "query", "").lower()
    live = ("Alive", "Exited", sessions.UNKNOWN)
    if query:  # A search covers every held row, the ledger's included.
      self.rows = [row for row in self.all_rows
                   if query in f"{row['record']['id']} {row['record'].get('title', '')}".lower()]
    elif getattr(self, "ledger", False):  # Open view: first-level open records,
      # grouped by topic, then by status, then by ID.
      self.rows = sorted((row for row in self.all_rows if row["state"] in live
                          or (row.get("level1") and row["record"]["status"] != "closed")),
                         key=topic_key)
    else:
      self.rows = [
        row
        for row in self.all_rows
        if not row.get("ledger") and (row["state"] in live
        or not (self.active or row["record"]["status"] == "closed"))
      ]
    self.rows = self.with_children(self.rows)
    # The open view names each topic once, on its group's first row.
    self._tails = {index for index in range(1, len(self.rows))
                   if getattr(self, "ledger", False) and not query
                   and self.rows[index]["folder"] == self.rows[index - 1]["folder"]}
    choices = [i for i, row in enumerate(self.rows) if row["record"]]
    kept = [
      i
      for i in choices
      if selected and self.rows[i]["record"]["id"] == selected["record"]["id"]
    ]
    if not kept and selected and sessions.is_draft(selected["record"]["id"]) and selected["session"]:
      # An adopted draft: the selection follows its session to the bead's row.
      kept = [i for i in choices
              if (self.rows[i]["session"] or {}).get("name") == selected["session"]["name"]]
    self.index = None
    follow = getattr(self, "follow", True)
    if choices:
      self.select((kept or choices)[0])
      if kept:  # A refresh that keeps the selection keeps a wheel-scrolled view.
        self.follow = follow

  def with_children(self, rows):
    """Each expanded row is followed by its children, one level: the held
    row of a child that has one (its session state), else a fresh row."""
    expanded = getattr(self, "expanded", set())
    if not expanded:
      return rows
    held = {row["record"]["id"]: row for row in self.all_rows}
    out = []
    for row in rows:
      out.append(row)
      kids = row["children"] if row["record"]["id"] in expanded and not row.get("child") else ()
      for n, record in enumerate(kids):
        base = held.get(record["id"]) or dict(
          record=record, folder=row["folder"], reason="", session=None,
          state=sessions.NOT_STARTED, ledger=False, level1=False, children=[])
        out.append(dict(base, child="└" if n == len(kids) - 1 else "├",
                        parent=row["record"]["id"]))
    return out

  def expand(self, opened):
    """→ opens the selected row's children, ← closes them (from a child too:
    the selection returns to its parent)."""
    row = self.selected()
    if row is None:
      return
    parent = row.get("parent") if row.get("child") else row["record"]["id"]
    if row.get("child") and opened:
      return
    if not row.get("child") and not row.get("children"):
      return
    self.expanded = getattr(self, "expanded", set())
    (self.expanded.add if opened else self.expanded.discard)(parent)
    target = next((r for r in self.rows if r["record"]["id"] == parent and not r.get("child")), row)
    self.filter_rows(target)

  def search(self):
    """/: type to filter the list by id or title; Enter keeps the filter,
    Esc clears it."""
    self.searching, self.query = True, getattr(self, "query", "")

  def search_key(self, key, character):
    """A key while typing a search; False when not searching."""
    if not getattr(self, "searching", False):
      return False
    selected = self.selected()
    if key == 27:
      self.searching, self.query = False, ""
    elif key in (10, 13, curses.KEY_ENTER):
      self.searching = False
    elif key in (curses.KEY_BACKSPACE, 127, 8):
      self.query = self.query[:-1]
    elif key in (curses.KEY_DOWN, curses.KEY_UP):
      self.move(1 if key == curses.KEY_DOWN else -1)
      return True
    elif character.isprintable() and character:
      self.query += character
      self.load_ledger()
    else:
      return True
    self.filter_rows(selected)
    return True

  def toggle_active(self):
    selected = self.selected()
    # a cycles active -> all (selected) -> open (first-level ledger records).
    if self.active:
      self.active = False
    elif not getattr(self, "ledger", False):
      self.ledger = True
      self.load_ledger()
    else:
      self.active, self.ledger = True, False
    self.filter_rows(selected)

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
    view = getattr(self, "_bead_view", None)
    if view is not None:
      # A read stays while the selection it was opened on stays (refreshes
      # re-select the same row); another selection replaces it.
      # A read from the picker stays while the picker still offers that bead.
      picker = getattr(self, "picker", None) or {}
      offered = picker.get("step") == "harness" and (picker.get("record") or {}).get("id")
      if view[0] == (PICKED if offered == view[1] else row and row["record"]["id"]):
        return
      self._bead_view = None
    session = row and row["session"]
    if session and row["state"] != sessions.UNKNOWN:
      try:  # The wheel belongs to the agent pane, not to the viewer's copy-mode.
        # Window targets ("name:") work across tmux builds; bare "=name" does not.
        sessions.tmux("set-option", "-t", "=" + session["name"] + ":", "mouse", "on")
      except ValueError as exc:
        self.message = str(exc)
      key, command = session["name"], nested("attach-session", "-t", session["name"])
    else:
      # A row without a session shows its bead details; the start hint
      # stays the final line (and final argument).
      details = details_lines(row["record"]) if row else []
      key, command = None, [*PLACEHOLDER, *details, self.placeholder]
      if row and row["record"].get("id") and not sessions.is_draft(row["record"]["id"]):
        # The bead's card (gmap.card) in the pane, unfocused; v focuses it.
        pane = os.environ.get("TMUX_PANE")
        back = nested("select-pane", "-t", pane) if pane else ["true"]
        try:
          command = reader_command(self.root, row["record"], back, command, self.no_session_hint())
        except ValueError:
          pass  # No less: the plain details.
    viewing = command if row and not key else None
    if key != self.shown or viewing != getattr(self, "_viewing", None):
      try:
        self.respawn_viewer(*command)
      except ValueError as exc:
        self.shown = self._viewing = None  # Unknown viewer content: the next show retries.
        self.message = str(exc)
        return
      self.shown, self._viewing = key, viewing

  def respawn_viewer(self, *command):
    """Run command in the viewer; a viewer pane that is gone is recreated
    beside the sidebar rather than ending the sidebar."""
    try:
      sessions.tmux("respawn-pane", "-k", "-t", self.viewer, *command)
      return
    except ValueError:
      pane = os.environ.get("TMUX_PANE")
      if not pane or self.viewer in sessions.tmux("list-panes", "-t", pane, "-F", "#{pane_id}").split():
        raise
    self.viewer = split_viewer(pane, *command)
    sessions.tmux("resize-pane", "-t", pane, "-x", str(self.pane_width))

  def read(self, record=None):
    """v: the whole bead (description, notes, comments) in the right pane,
    focused for scrolling; q there returns to the sidebar."""
    row = self.selected()
    record = record or (row and row["record"])
    if not record or not record.get("id"):
      return
    if sessions.is_draft(record["id"]):
      self.message = "No bead yet; nothing to read"
      return
    pane = os.environ.get("TMUX_PANE")
    back = nested("select-pane", "-t", pane) if pane else ["true"]
    details = [*PLACEHOLDER, *details_lines(record), self.placeholder]
    hint = self.no_session_hint()
    session = row and record is row["record"] and row["session"]
    if session and row["state"] != sessions.UNKNOWN:
      # A row with a session: q puts its terminal back in the pane.
      entry = self.registry.get(session.get("harness"), {})
      agent = entry.get("label") or session.get("harness") or "agent"
      details, hint = nested("attach-session", "-t", session["name"]), (
        f"{agent} session: {row['state']} · q returns to it · Enter focuses it")
    try:
      self.respawn_viewer(*reader_command(self.root, record, back, details, hint))
      sessions.tmux("select-pane", "-t", self.viewer)
    except (OSError, ValueError) as exc:
      self.message = str(exc)
      return
    picker = getattr(self, "picker", None) or {}
    picked = picker.get("step") == "harness" and picker.get("record") is record
    self._bead_view = (PICKED if picked else row and row["record"]["id"], record["id"])
    # The pane shows neither a session nor details: the next show respawns it.
    self.shown, self._viewing = None, "read"
    self.message = ""

  def no_session_hint(self):
    """The card's line for a bead without an agent session."""
    choices = " · ".join(f"{e['key']} {e['label']}" for e in self.registry.values())
    return "No agent session" + (f" · start one: {choices}" if choices else "")

  def open(self):
    if getattr(self, "_bead_view", None) is not None:
      sessions.tmux("select-pane", "-t", self.viewer)
      return
    self.show()
    if self.shown:
      sessions.tmux("select-pane", "-t", self.viewer)
      # FR 30: opening the pane before its paste cancels the paste silently.
      self._pastes = [p for p in getattr(self, "_pastes", ()) if p["session"] != self.shown]
    else:
      self.message = "No managed terminal to open"

  def focus_started(self, row):
    """A new session takes the focus, so its input is ready to type in;
    not while its briefing paste is pending: focusing cancels it (FR 30)."""
    name = (row.get("session") or {}).get("name")
    if name and self.selected() is row and not any(
        p["session"] == name for p in getattr(self, "_pastes", ())):
      self.open()

  def start(self, harness, agent=None, row=None):
    self._bead_view = None  # A launched session takes the pane back.
    row = self.selected() if row is None else row
    if row is None:
      return
    if self.error:
      self.message = "Start disabled until Refresh succeeds"
      return
    if row.get("starting"):
      self.message = "Starting; wait for its launch"  # FR 20: no launch before its write.
      return
    if agent is None and self.registry.get(harness, {}).get("agents"):
      self.choose_agent(row["record"], "work", harness, row=row)
      return
    try:
      if "gmap:show" not in row["record"].get("labels", []):
        # A ledger row (open view or search) is selected as the picker does.
        tracker.select(self.root, row["record"]["id"])
        row["record"].setdefault("labels", []).append("gmap:show")
        row["ledger"] = False
      row["session"] = self.briefed(sessions.launch(
        self.root, row["record"], row["folder"], harness, agent, **self.warmup_off()
      ))
      row["state"] = row["session"]["state"]
      self.filter_rows(row)
      if self.runner is not None:
        self.request_states()  # FR 13/17, B12: post-launch tmux-state read.
      self.focus_started(row)
    except ValueError as exc:
      self.message = str(exc)

  def hide(self):
    row = self.selected()
    if row is None:
      return
    if row["state"] == "Alive":
      self.message = "Cannot hide Alive work; wait for it to exit"
      return
    if sessions.is_draft(row["record"]["id"]):
      self.message = "No bead yet; Ctrl-d closes the session"
      return
    if getattr(self, "runner", None) is not None:
      # FR 19: the row leaves the next frame; the write is queued.
      work_id = row["record"]["id"]
      self._hidden[work_id] = False
      self.all_rows.remove(row)
      self.filter_rows(None)
      self.queue_write(
        lambda exc: self.settle_hide(row, exc), tracker.hide, self.root, work_id
      )
      return
    try:
      tracker.hide(self.root, row["record"]["id"])
    except (OSError, ValueError) as exc:
      self.message = str(exc)
      return
    self.refresh()

  def ask_close(self):
    """Ctrl-d: ask before closing the selected row's tmux session."""
    row = self.selected()
    if row and row["session"]:
      self.confirm = row

  def settle_close(self, work_id, result, exc):
    """gmap-150: the background close finished; report it and re-read."""
    if exc is None:
      self.message = f"Closed session for {work_id}" + result.get("suffix", "")
      self.restore_viewer()
    else:
      self.message = f"Close failed for {work_id}: {exc}"
    if not self.saving:
      self.request_read()

  def restore_viewer(self):
    """gmap-196: the killed session's client can take the viewer pane down
    with it; a missing pane is recreated beside the sidebar (re-pinning its
    width) instead of leaving the sidebar expanded over the whole window."""
    pane = os.environ.get("TMUX_PANE")
    if not pane:
      return
    try:
      panes = sessions.tmux("list-panes", "-t", pane, "-F", "#{pane_id}").split()
    except ValueError:
      return
    if self.viewer in panes:
      return
    self.respawn_viewer(*PLACEHOLDER, "Session closed. Select work in the sidebar.")
    self.shown = self._viewing = None

  def close(self):
    """Kill the confirmed row's session only if ownership re-verifies now."""
    row, self.confirm = self.confirm, None
    work_id = row["record"]["id"]
    try:
      session = sessions.inspect(self.root, work_id)
    except ValueError as exc:
      message = f"Not closed: {work_id} session not owned ({exc})"
    else:
      if session is None:
        message = f"Not closed: {work_id} session not found"
      else:
        try:
          shown = self.shown == session["name"] or (
            # gmap-196: a bead card view of this record hands the pane back to
            # the session's own client on its q without updating shown, so a
            # close must release the viewer even though shown is stale-None.
            getattr(self, "_viewing", None) == "read"
            and getattr(self, "_bead_view", None) and self._bead_view[1] == work_id)
          if shown:
            # Release the viewer first: its nested client exiting would destroy the pane.
            self.respawn_viewer(*PLACEHOLDER, "Session closed. Select work in the sidebar.")
            self.shown = None
          kill = lambda: sessions.tmux("kill-session", "-t", session["name"])
          if getattr(self, "runner", None) is not None:
            # gmap-150: the Linux scope stop blocks until the scope's
            # processes exit; run the cleanup off the UI loop.
            result = {}

            def run():
              result["suffix"] = sessions.cleanup(self.root, work_id, session, kill)

            self.queue_write(lambda exc: self.settle_close(work_id, result, exc), run)
            message = f"Closing session for {work_id}"
          else:
            message = f"Closed session for {work_id}"
            message += sessions.cleanup(self.root, work_id, session, kill)
            self.restore_viewer()
        except ValueError as exc:
          message = f"Close failed for {work_id}: {exc}"
    self.refresh()
    self.message = "; ".join(filter(None, [message, self.message]))

  def open_picker(self):
    try:
      topics, warnings = mapping.discover(self.root)
      self.picker = dict(
        step="topic",
        topics=sorted(topics, key=lambda f: f["path"]),
        topic=None,
        records=[],
        filter="",
        index=0,
        record=None,
        failed="",  # gmap-43: a candidate-read failure kept for the Esc back to the record step.
      )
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
    if agent is None and self.registry.get(harness, {}).get("agents"):
      self.choose_agent(record, "harness", harness)
      return
    if getattr(self, "runner", None) is not None:
      self.pick_harness_background(record, harness, agent)
      return
    try:
      show_owed = pick_precheck(record, harness, agent)
      if show_owed:
        tracker.select(self.root, record["id"])
        record.setdefault("labels", []).append("gmap:show")
      self.picker = None
      self.refresh_now()  # The dependent launch needs the row now (FR 20 is slice 3c-3).
      if self.error:
        self.message = "Start disabled until Refresh succeeds"
        return
      # Launch by full identity even when the active view hides this row.
      for row in self.all_rows:
        if row["record"]["id"] == record["id"]:
          if row in self.rows:
            self.select(self.rows.index(row))
          self.start(harness, agent, row)
          return
      self.message = self.error or "selection: chosen record is absent after Refresh"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
      self.message = str(exc)

  def pick_harness_background(self, record, harness, agent):
    """FR 20: the record's row shows at once in a starting state, sorted and
    filtered as Alive and selected; the needed write is queued and the launch
    follows it.  A create still running (no ID yet) launches when it settles."""
    try:
      show_owed = pick_precheck(record, harness, agent)
    except ValueError as exc:
      self.message = str(exc)
      return
    record.setdefault("labels", [])
    row = work_rows(self.root, [record], self.picker["topics"])[0]
    row.update(
      state="Alive",
      reason="starting…",
      starting=dict(
        launch=(harness, agent),
        reason=row["reason"],
        launched=None,
        warmup=getattr(self, "warmup", True),
      ),
    )
    self.picker = None
    self.all_rows = [r for r in self.all_rows if r["record"]["id"] != record["id"]]
    self.all_rows.append(row)
    self.filter_rows(row)
    if not record["id"]:
      return
    if show_owed:
      self.queue_write(
        lambda exc: self.settle_select(row, exc), tracker.select, self.root, record["id"]
      )
    else:
      self.launch_start(row)

  def quick_start(self, name):
    """[quick.<name>]: create a record in the entry's topic (its label,
    gmap:show, gmap:session, the entry's labels and assignee) and start the
    entry's harness on it with warmup and the entry's prompt.  The row shows
    at once, selected and starting; the session takes the focus.  With
    create = false no record is created: the session starts as a draft."""
    entry = self.quick[name]
    if self.error:
      self.message = "Start disabled until Refresh succeeds"
      return
    if getattr(self, "runner", None) is None:
      self.message = f"{entry['label']}: needs the background runner"
      return
    try:
      folders, _ = mapping.discover(self.root)
    except (OSError, ValueError) as exc:
      self.message = str(exc)
      return
    where = (Path(self.root) / entry["topic"]).resolve()
    topic = next((f for f in folders if Path(f["path"]).resolve() == where), None)
    if topic is None:
      self.message = f"{entry['label']}: no topic folder {entry['topic']}"
      return
    if not entry["create"]:
      held = [row["record"]["id"] for row in self.all_rows]
      row = draft_row(sessions.draft_id(self.root, name, held), entry["title"], topic)
      row.update(state="Alive", reason="starting…", starting=dict(
        launch=(entry["harness"], None), reason=row["reason"], launched=None,
        warmup=True, prompt=entry["prompt"]))
      self._bead_view = None
      self.all_rows.append(row)
      self.filter_rows(row)
      self.message = ""
      self.launch_start(row)
      return
    pending = dict(id="", title=entry["title"], status="open", issue_type=entry["type"],
                   labels=tracker.create_labels(topic["label"], entry["labels"]))
    row = work_rows(self.root, [pending], folders)[0]
    row.update(state="Alive", reason="starting…", starting=dict(
      launch=(entry["harness"], None), reason=row["reason"], launched=None,
      warmup=True, prompt=entry["prompt"]))
    self._bead_view = None
    self.all_rows.append(row)
    self.filter_rows(row)
    created = []
    self.queue_write(
      lambda exc: self.settle_create(pending, created, topic, exc),
      lambda: created.append(tracker.create(
        self.root, entry["title"], topic["label"], kind=entry["type"],
        labels=entry["labels"], assignee=entry["assignee"])),
    )
    self.message = ""

  def choose_agent(self, record, origin, harness, row=None, restore_item=None):
    # The chooser opens on the default agent: the preferred default when
    # discovered, else the first agent in sorted order; an empty roster
    # selects nothing.  FR 15: it launches the registry entry that opened it.
    # The row (start) or modal item (restore_submit) rides along so Enter
    # relaunches that target, not self.selected() (gmap-202).
    agents = sessions.spectre_agents()
    index = agents.index(sessions.default_agent(agents)) if agents else 0
    self.agent_choice = dict(
      record=record, origin=origin, index=index, harness=self.registry[harness],
      row=row, restore_item=restore_item,
    )
    self.message = ""

  def agent_label(self, stem):
    """Display label from the file stem, no name literals: a stem of three
    characters or fewer renders uppercase, a longer stem title-case."""
    return stem.upper() if len(stem) <= 3 else stem.title()

  def agent_key(self, key):
    if self.agent_choice is None or key == ord(self.key_map["quit"]):
      return False
    choice = self.agent_choice
    if key == 27:
      self.agent_choice = None
      self.message = ""
    elif key == ord(self.key_map["warmup"]):
      self.toggle_warmup()
    elif key in (curses.KEY_DOWN, curses.KEY_UP):
      agents = sessions.spectre_agents()
      if not agents:
        return True
      delta = 1 if key == curses.KEY_DOWN else -1
      choice["index"] = min(
        max(choice["index"] + delta, 0), len(agents) - 1
      )
    elif key in (10, 13, curses.KEY_ENTER):
      agents = sessions.spectre_agents()
      if not agents:
        # No roster: Enter neither launches nor writes a selection label.
        self.message = sessions.no_agents_message()
        return True
      agent = agents[choice["index"]]
      self.agent_choice = None
      if choice["origin"] == "harness":
        self.pick_harness(choice["harness"]["name"], agent)
      elif choice.get("restore_item") is not None:
        # gmap-202: the picked agent completes the interrupted restore
        # submission; the launch re-enters the normal restore activation
        # path (refresh, guards and snapshot handling all still apply)
        # instead of start() falling back to self.selected() — None under
        # the modal, which silently no-op'd the launch.
        choice["restore_item"]["entry"]["agent"] = agent
        self.restore_activate()
      else:
        self.start(choice["harness"]["name"], agent, choice.get("row"))
    return True

  def picker_key(self, key):
    character = key if isinstance(key, str) else chr(key) if 0 <= key <= 255 else ""
    key = ord(key) if isinstance(key, str) else key
    keys = self.key_map
    if self.picker is None or (key == ord(keys["quit"]) and self.picker["step"] != "title"):
      return False
    picker = self.picker
    if key == 27:
      kept = picker.get("failed")  # gmap-43: a candidate read that failed off the record step.
      if picker["step"] == "topic":
        self.picker = None
        self.show()
      elif picker["step"] in ("harness", "title"):
        picker["step"] = "record"
        self.show()  # A read opened from this step goes with it.
      else:
        if picker.get("loading") is not None:
          picker["loading"].cancel()  # FR 18: Esc while loading abandons the read.
        picker.update(step="topic", index=0, loading=None)
      self.message = kept if kept and picker["step"] == "record" else ""
    elif picker["step"] == "title":
      if key in (10, 13, curses.KEY_ENTER):
        title = picker["title"].strip()
        if not title:
          picker["step"] = "record"
        elif getattr(self, "runner", None) is not None:
          # FR 20: the harness step shows the title at once while the create runs.
          topic, created = picker["topic"], []
          pending = dict(
            id="", title=title, status="open",
            labels=tracker.create_labels(topic["label"]),
          )
          self.queue_write(
            lambda exc: self.settle_create(pending, created, topic, exc),
            lambda: created.append(tracker.create(self.root, title, topic["label"])),
          )
          self.pick_record(pending)
          self.message = ""
        else:
          try:
            record = tracker.create(self.root, title, picker["topic"]["label"])
            picker["records"].insert(0, record)
            self.pick_record(record)
            self.message = ""
          except (OSError, ValueError) as exc:
            picker["failed"] = ""  # gmap-43: a create failure clears the kept read failure.
            self.message = str(exc)
      elif key in (curses.KEY_BACKSPACE, 127, 8):
        picker["title"] = picker["title"][:-1]
      elif character.isprintable():
        picker["title"] += character
    elif picker["step"] == "record" and key == ord(keys["create"]):
      picker.update(step="title", title="", failed="")  # Leaving the record step: the read is over.
      self.message = ""
    elif picker["step"] == "harness":
      if key == ord(keys["warmup"]):
        self.toggle_warmup()
      elif key == ord(keys["view"]):
        self.read(picker["record"])  # Read before choosing: no label write, no launch.
      else:
        harness = self.harness_keys.get(key)
        if harness:
          self.message = ""
          self.pick_harness(harness)
    elif key in (ord(keys["down"]), curses.KEY_DOWN, ord(keys["up"]), curses.KEY_UP):
      delta = 1 if key in (ord(keys["down"]), curses.KEY_DOWN) else -1
      picker["index"] = min(
        max(picker["index"] + delta, 0), max(len(self.picker_choices()) - 1, 0)
      )
    elif key in (10, 13, curses.KEY_ENTER):
      choices = self.picker_choices()
      if choices:
        choice = choices[picker["index"]]
        if picker["step"] == "topic" and getattr(self, "runner", None) is not None:
          # FR 18: the record step shows loading… until the read completes.
          job = self.runner.submit(tracker.candidates, self.root, choice["label"])
          picker.update(
            step="record", topic=choice, records=[], filter="", index=0, loading=job, failed=""
          )
          self.message = ""
        elif picker["step"] == "topic":
          try:
            records = tracker.candidates(self.root, choice["label"])
            picker.update(
              step="record", topic=choice, records=records, filter="", index=0, failed=""
            )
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

  # gmap-186/187: the restore list modal (FR 5-10).  Rows show bead id,
  # harness and agent (or `(no agent)`); a record that no longer resolves
  # (deleted) or is closed renders as skipped with that reason and can never
  # be launched.  Enter activates the selected row, space toggles rows and
  # `a` restores all; every relaunch goes through the background start path
  # with the recorded harness and agent.  Esc/q dismisses and removes every
  # listed entry from the snapshot permanently.
  RESTORE_HELP = [
    "j/k, arrows move  space Toggle  Enter Restore  a All  Esc/q Dismiss"
  ]

  def open_restore(self):
    """The restore key: open the restore list over the candidates computed at start.  Each
    candidate's record is re-resolved from the tracker so a deleted or closed
    record renders as skipped with its reason."""
    if not getattr(self, "restore_entries", None):
      return
    ids = [entry["work_id"] for entry in self.restore_entries]
    try:
      records = tracker.read(
        self.root, "list", "--all", "--flat", "--limit", "0",
        "--id", ",".join(ids), "--exclude-type", "decision",
      )
      records = tracker.validate(records)
    except (OSError, ValueError) as exc:
      self.message = str(exc)
      return
    by_id = {record["id"]: record for record in records}
    rows = []
    for entry in self.restore_entries:
      record = by_id.get(entry["work_id"])
      if record is None:
        rows.append(dict(entry=entry, record=None, skip="missing"))
      elif record["status"] == "closed":
        rows.append(dict(entry=entry, record=record, skip="closed"))
      else:
        rows.append(dict(entry=entry, record=record, skip=""))
    self.restore = dict(index=0, rows=rows)
    self.message = ""

  def restore_key(self, key):
    """Keys while the restore list is open; True when the key was consumed."""
    if getattr(self, "restore", None) is None:
      return False
    keys = self.key_map
    if key == 27 or key == ord(keys["quit"]):
      self.restore_dismiss()
      return True
    if key in (ord(keys["down"]), curses.KEY_DOWN, ord(keys["up"]), curses.KEY_UP):
      delta = 1 if key in (ord(keys["down"]), curses.KEY_DOWN) else -1
      self.restore["index"] = min(
        max(self.restore["index"] + delta, 0), max(len(self.restore["rows"]) - 1, 0)
      )
      return True
    if key in (10, 13, curses.KEY_ENTER):
      self.restore_activate()
      return True
    if key == ord(" "):
      # Space toggles the current row; Enter then restores the toggled set.
      rows = self.restore["rows"]
      if rows:
        row = rows[self.restore["index"]]
        row["marked"] = not row.get("marked")
      return True
    if key == ord(keys["active"]):
      self.restore_all()  # a: restore every listed row.
      return True
    return True  # Every other key is consumed while the modal is open.

  def restore_dismiss(self):
    """Esc/q: remove every listed entry from the snapshot permanently (FR 9)
    and close the list; the next start offers nothing for them.  A write
    failure stops at the first error: the list closes anyway (an open list
    would swallow every key), the entries not yet removed stay for a retry
    through u, and the failure reports through the once-per-root snapshot
    warning path instead of the status message."""
    restore, self.restore = getattr(self, "restore", None), None
    if restore is None:
      return
    rows = restore["rows"]
    for index, row in enumerate(rows):
      entry = row["entry"]
      try:
        sessions.snapshot_remove(self.root, entry["work_id"])
      except ValueError as exc:
        sessions.report_snapshot_warning(self.root, exc)
        removed = [row["entry"] for row in rows[:index]]
        self.restore_entries = [
          e for e in self.restore_entries if e not in removed
        ]
        self.snapshot_warning()
        return
    removed = [row["entry"] for row in rows]
    self.restore_entries = [
      entry for entry in self.restore_entries if entry not in removed
    ]
    self.message = ""

  def restore_activate(self):
    """Enter: restore the toggled rows, else the selected row.  A skipped row
    (closed/missing record) drops its entry and can never launch; a normal
    row relaunches with its recorded harness and agent (gmap-187 FR 7)."""
    restore = getattr(self, "restore", None)
    if restore is None:
      return
    rows = restore["rows"]
    if not rows:
      return
    marked = [row for row in rows if row.get("marked")]
    self.restore_run(marked or [rows[restore["index"]]])

  def restore_all(self):
    """a: restore every listed row, each on its own (FR 8: one failure never
    aborts the batch)."""
    restore = getattr(self, "restore", None)
    if restore is None:
      return
    self.restore_run(list(restore["rows"]))

  def restore_run(self, items):
    """Activate the given modal rows.  Without a background runner there is
    no submission shape: activation keeps slice 2's synchronous Sidebar.start
    path.  With a runner, each normal row's launch is submitted in the
    background; the modal stays open while a launch is in flight so a second
    activation hits the per-row starting guard (FR 10) instead of duplicating
    the session."""
    if self.runner is None:
      for item in items:
        self.restore_start_sync(item)
      return
    restore = self.restore
    normal = []
    for item in items:
      if item["skip"]:
        # A record that no longer resolves (deleted) or is closed drops its
        # entry: those never recover (FR 8).  A failed drop keeps the row and
        # its entry in the open list for a retry, and reports through the
        # once-per-root snapshot warning path (gmap-189 pattern).
        try:
          sessions.snapshot_remove(self.root, item["entry"]["work_id"])
        except ValueError as exc:
          sessions.report_snapshot_warning(self.root, exc)
          self.snapshot_warning()
          continue
        restore["rows"] = [r for r in restore["rows"] if r is not item]
        self.restore_entries = [
          e for e in self.restore_entries if e is not item["entry"]
        ]
      else:
        normal.append(item)
    restore["index"] = min(restore["index"], max(len(restore["rows"]) - 1, 0))
    if not normal:
      if not restore["rows"]:
        self.restore = None
      return
    try:
      for item in normal:
        record = item["record"]
        if "gmap:show" not in record.get("labels", []):
          tracker.select(self.root, record["id"])
          record.setdefault("labels", []).append("gmap:show")
      # FR 20/21: starting rows outlive the refresh, as apply_read keeps them
      # across a tracker read; otherwise a second activation would not find
      # the guard and would submit a duplicate launch.
      starts = [row for row in self.all_rows if row.get("starting")]
      self.refresh_now()  # The launches need their rows in all_rows now.
      if starts:
        ids = {row["record"]["id"] for row in starts}
        self.all_rows = [
          row for row in self.all_rows if row["record"]["id"] not in ids
        ] + starts
        self.filter_rows(self.selected())
      if self.error:
        self.message = "Start disabled until Refresh succeeds"
        return
      held = {row["record"]["id"]: row for row in self.all_rows}
      for item in normal:
        try:
          self.restore_submit(item, held)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
          # FR 8: a row's failure is reported and the batch goes on.
          self.message = str(exc)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
      self.message = str(exc)

  def restore_submit(self, item, held):
    """Submit one row's relaunch through the background start path (FR 7):
    runner.submit of sessions.launch with the recorded harness and agent and
    the warmup keyword of the current toggle.  The row takes the usual
    starting state, so collect_launches/apply_read settle it exactly like any
    other background start and a second activation is refused by the guard."""
    entry, record = item["entry"], item["record"]
    row = held.get(record["id"])
    if row is None:
      self.message = self.error or "selection: chosen record is absent after Refresh"
      return
    if row.get("starting"):
      self.message = "Starting; wait for its launch"  # FR 10: no duplicate.
      return
    harness, agent = entry["harness"], entry.get("agent")
    if agent is None and self.registry.get(harness, {}).get("agents"):
      self.choose_agent(record, "work", harness, restore_item=item)  # As Sidebar.start does.
      return
    if row in self.rows:
      self.select(self.rows.index(row))
    reason = row["reason"]
    row.update(state="Alive", reason="starting…")
    row["starting"] = dict(
      launch=(harness, agent), reason=reason, launched=None,
      warmup=getattr(self, "warmup", True), restore=item,
    )
    item["starting"] = True  # The modal row shows its launch is in flight.
    # FR 8: a submitted launch leaves the snapshot and the pending set at
    # once; a launch that fails puts its entry back (restore_settled), so the
    # next start re-offers it.  Removing it now also keeps the refresh's
    # pane-read merge from resurrecting an entry whose pane is coming up.
    try:
      sessions.snapshot_remove(self.root, entry["work_id"])
    except ValueError as exc:
      # gmap-189 pattern: a failed remove reports through the once-per-root
      # snapshot warning path instead of the status message; the launch
      # proceeds and restore_settled re-offers the entry on failure.
      sessions.report_snapshot_warning(self.root, exc)
      self.snapshot_warning()
    self.restore_entries = [
      e for e in self.restore_entries if e is not entry
    ]
    job = self.runner.submit(
      sessions.launch, str(self.root), dict(row["record"]), row["folder"],
      harness, agent, **self.warmup_off(),
    )
    self._launches.append((job, row))

  def restore_start_sync(self, item):
    """Slice 2's synchronous activation, for a sidebar without a runner."""
    restore = self.restore
    rows = restore["rows"]
    row = item
    entry = row["entry"]
    if row["skip"]:
      # A failed drop keeps the row and its entry in the open list for a
      # retry, and reports through the once-per-root snapshot warning path
      # (gmap-189 pattern).
      try:
        sessions.snapshot_remove(self.root, entry["work_id"])
      except ValueError as exc:
        sessions.report_snapshot_warning(self.root, exc)
        self.snapshot_warning()
        return
      restore["rows"] = [r for r in rows if r is not row]
      self.restore_entries = [
        e for e in self.restore_entries if e is not entry
      ]
      restore["index"] = min(restore["index"], max(len(restore["rows"]) - 1, 0))
      if not restore["rows"]:
        self.restore = None
      self.message = ""
      return
    record = row["record"]
    harness, agent = entry["harness"], entry.get("agent")
    self.restore = None
    try:
      if "gmap:show" not in record.get("labels", []):
        tracker.select(self.root, record["id"])
        record.setdefault("labels", []).append("gmap:show")
      self.refresh_now()  # The launch needs the row in all_rows now.
      if self.error:
        self.message = "Start disabled until Refresh succeeds"
        return
      for held in self.all_rows:
        if held["record"]["id"] == record["id"]:
          if held in self.rows:
            self.select(self.rows.index(held))
          self.start(harness, agent, held)
          return
      self.message = self.error or "selection: chosen record is absent after Refresh"
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
      self.message = str(exc)

  def restore_settled(self, item, exc):
    """gmap-187 FR 8: a restore launch settled.  A success already left the
    snapshot entry when it was submitted; a failure puts the entry back, so
    the next start re-offers it.  Either way the row leaves the modal list,
    which closes when it empties."""
    entry = item["entry"]
    if exc is not None:
      try:
        sessions.snapshot_upsert(entry)
      except ValueError as error:
        sessions.report_snapshot_warning(self.root, error)
        self.snapshot_warning()
      if entry not in self.restore_entries:
        self.restore_entries.append(entry)
    restore = getattr(self, "restore", None)
    if restore is not None:
      restore["rows"] = [r for r in restore["rows"] if r is not item]
      restore["index"] = min(restore["index"], max(len(restore["rows"]) - 1, 0))
      if not restore["rows"]:
        self.restore = None

  def toggle_keys(self):
    """Show or hide the keys panel in place of the rows."""
    self.keys = not self.keys

  def toggle_warmup(self):
    """FR 31: flip this run's warmup; the title line and Keys overlay follow."""
    self.warmup = not self.warmup
    self.key_lines = keys_lines(self.key_map, self.registry, self.warmup,
                                version=(getattr(self, "update_start", None) or {}).get("version"))

  def wheel_card(self):
    """gmap-32: the wheel on the selected row cycles the bead card: fallback
    details -> card -> fallback (the viewer's own q closes a card too).  True
    when it toggled, False when the row shows a live session (then the wheel
    stays the list scroll).  Reuses read and show: no new tracker or tmux read."""
    row = self.selected()
    if row is None or not row["record"].get("id"):
      return False
    if row["session"] and row["state"] != sessions.UNKNOWN:
      return False  # A live session keeps the pane and the wheel.
    if getattr(self, "_bead_view", None) is not None:
      self._bead_view = None  # The card shows: show() puts the fallback details back.
      self.show()
    else:
      self.read()
    return True

  def mouse(self, row_y, state, x=0):
    """One mouse event: the wheel scrolls, a left press or click selects."""
    if state & (curses.BUTTON4_PRESSED | wheel_down()):
      step = curses.KEY_UP if state & curses.BUTTON4_PRESSED else curses.KEY_DOWN
      if self.agent_choice is not None:
        self.agent_key(step)
      elif self.picker is not None:
        self.picker_key(step)
      elif self.keys:
        pass  # The keys panel has no scrollable list.
      elif row_y >= 1 and self.top + row_y - 1 == self.index and self.wheel_card():
        pass  # gmap-32: the wheel on the selected session-less row cycles its card.
      else:
        self.wheel(-1 if step == curses.KEY_UP else 1)
    elif state & (curses.BUTTON1_PRESSED | curses.BUTTON1_CLICKED):
      self.keys = False
      if self.agent_choice is not None:
        self.agent_click(row_y)
      elif self.picker is not None:
        self.picker_click(row_y)
      else:
        self.click(row_y, x)

  def click(self, y, x=0):
    if y >= 1:
      self.select(self.top + y - 1)
      if x == TOPIC_CELLS - 1 and self.index == self.top + y - 1:  # The ▸ / ▾.
        row = self.selected()
        if row.get("children") and not row.get("child"):
          self.expand(row["record"]["id"] not in getattr(self, "expanded", ()))

  def picker_click(self, y):
    """Select and confirm the picker choice at screen row y."""
    if self.picker is None or y < 1:
      return
    picker = self.picker
    if picker["step"] not in ("topic", "record"):
      return
    if picker.get("loading") is not None:
      return
    height = getattr(self, "_screen", None)
    if height is None:
      return
    height = height.getmaxyx()[0]
    body = max(height - len(self.picker_help[picker["step"]]) - 3, 0)
    top = max(0, picker["index"] - body + 1)
    index = top + y - 1
    choices = self.picker_choices()
    if 0 <= index < len(choices):
      picker["index"] = index
      self.picker_key(10)

  def agent_click(self, y):
    """Select and confirm the agent at screen row y (row 0 title, row 1 record, row 2+ agents)."""
    if self.agent_choice is None or y < 2:
      return
    agents = sessions.spectre_agents()
    index = y - 2
    if 0 <= index < len(agents):
      self.agent_choice["index"] = index
      self.agent_key(10)

  def wheel(self, delta):
    """Scroll the visible rows without moving the selection or the viewer."""
    self.follow = False
    self.top += delta

  def draw(self, screen):
    screen.erase()
    height, width = screen.getmaxyx()
    palette = Palette(screen)
    footer = (
      ["saving…"]  # FR 24: q waits for queued writes.
      if getattr(self, "saving", False)
      else self.close_prompt(palette.width)
      if self.confirm
      else self.agent_help
      if self.agent_choice
      else self.picker_help[self.picker["step"]]
      if self.picker
      else self.RESTORE_HELP
      if getattr(self, "restore", None)
      else [f"{getattr(self, 'key_map', harnesses.ACTIONS)['search']}{self.query}▏ Enter keep  Esc clear"]
      if getattr(self, "searching", False)
      else self.help + (
        [f"{getattr(self, 'key_map', harnesses.ACTIONS)['restore']}: "
         f"restore {len(self.restore_entries)} sessions"]
        if getattr(self, "restore_entries", None) and not (
          self.agent_choice or self.picker or self.keys or self.confirm or self.searching
          or getattr(self, "restore", None)
        )
        else []
      )
    )
    # Reserve the title, message/error lines and every footer line.
    body = max(height - len(footer) - 3, 0)
    if self.follow:  # Scroll only as far as the selection needs to be seen.
      index = self.index or 0
      self.top = min(max(self.top, index - body + 1), index)
    self.top = min(max(self.top, 0), max(0, len(self.rows) - body))
    # Row 0 is the title; record rows start immediately below it.
    first = 1

    def put(y, text, attr=0):
      try:
        screen.addnstr(y, 0, mapping.text(text), max(width - 1, 1), attr)
      except curses.error:
        pass

    if not (self.agent_choice or self.picker or getattr(self, "restore", None)):
      # FR 31: the title ends with the warmup toggle's effective key and state.
      keys = getattr(self, "key_map", harnesses.ACTIONS)
      view = "active" if self.active else "open" if getattr(self, "ledger", False) else "show"
      title = ("Galaxy Map: " + view
               + warmup_suffix(keys, getattr(self, "warmup", True)))
      if getattr(self, "query", "") and not getattr(self, "searching", False):
        title += f" · {keys['search']}{self.query}"
      # FR 5: the update hint follows the warmup segment on the main title.
      if (getattr(self, "update_installed", False)
          or getattr(self, "update_origin", False)
          or getattr(self, "update_index", False)):
        title += update_suffix(keys)
      put(0, title, curses.A_BOLD)
    if self.agent_choice:
      choice = self.agent_choice
      put(0, f"{choice['harness']['label']}: Choose agent"
          + warmup_suffix(self.key_map, self.warmup), curses.A_BOLD)
      record = choice["record"]
      put(1, f"{record['id']} {record['title']}")
      agents = sessions.spectre_agents()
      if not agents:
        put(2, sessions.no_agents_message())
      else:
        for i, stem in enumerate(agents):
          put(
            i + 2,
            self.agent_label(stem),
            curses.A_REVERSE if i == choice["index"] else 0,
          )
    elif self.picker:
      picker = self.picker
      put(0, f"New: {picker['step']} {picker['filter']}"
          + warmup_suffix(self.key_map, self.warmup), curses.A_BOLD)
      if picker["step"] == "title":
        put(1, "Title: " + picker["title"])
      elif picker["step"] == "harness":
        put(1, f"{picker['record']['id']} {picker['record']['title']}")
        if not self.registry:  # FR 14: the placeholder text names the fix.
          for y, line in enumerate(textwrap.wrap(self.placeholder, max(width - 1, 1)), 2):
            put(y, line)
      elif picker.get("loading") is not None:
        put(1, "loading…")
      else:
        choices = self.picker_choices()
        top = max(0, picker["index"] - body + 1)
        for y, choice in enumerate(choices[top : top + body], 1):
          text = (
            str(choice["path"].relative_to(self.root)) + "/"
            if picker["step"] == "topic"
            else (
              ("* " if "gmap:show" in choice.get("labels", []) else "  ")
              + f"{choice['id']} {choice['title']} [{choice['status']}]"
            )
          )
          put(y, text, curses.A_REVERSE if top + y - 1 == picker["index"] else 0)
        if not choices:
          put(
            1,
            "No mapped topics" if picker["step"] == "topic" else "No matching records",
          )
    elif getattr(self, "restore", None):
      restore = self.restore
      put(0, "Restore sessions" + warmup_suffix(self.key_map, self.warmup), curses.A_BOLD)
      rows = restore["rows"]
      top = max(0, restore["index"] - body + 1)
      for y, item in enumerate(rows[top : top + body], 1):
        entry = item["entry"]
        agent = entry.get("agent") or "(no agent)"
        if item["skip"]:
          text = f"{entry['work_id']} {entry['harness']} {agent} ({item['skip']})"
        else:
          text = f"{entry['work_id']} {entry['harness']} {agent}"
        if item.get("marked"):
          text = "* " + text  # Toggled for the next Enter (space toggles).
        if item.get("starting"):
          text += " (starting…)"
        put(y, text, curses.A_REVERSE if top + y - 1 == restore["index"] else 0)
      if not rows:
        put(1, "Nothing to restore")
    elif self.keys:
      for y, line in enumerate(self.key_lines[:body], first):
        palette.draw(screen, y, keys_segments(line))
    drawn = (
      []
      if self.keys or self.picker or self.agent_choice or getattr(self, "restore", None)
      else self.rows[self.top : self.top + body]
    )
    if drawn:
      id_width = max(
        cells(mapping.text(short_id(row["record"]["id"], row["folder"])))
        for row in drawn
      )
      for y, row in enumerate(drawn, first):
        row_draw(
          palette,
          screen,
          y,
          row,
          id_width,
          width - 1,
          self.top + y - first == self.index,
          self.top + y - first in getattr(self, "_tails", ()),
          None if row.get("child") or not row.get("children")
          else row["record"]["id"] in getattr(self, "expanded", ()),
        )
    if not (self.keys or self.picker or self.agent_choice or getattr(self, "restore", None) or self.error) and not any(
      row["record"] for row in self.rows
    ):
      empty = ("No active work. a: show / open" if self.active else tracker.NONE_SELECTED)
      if getattr(self, "query", ""):
        empty = f'No match for "{self.query}". Esc clears' + (", a: show / open" if self.active else "")
      for y, line in enumerate(textwrap.wrap(empty, max(width - 1, 1)), len(drawn) + 1):
        if y >= height - 2:
          break
        put(y, line)
    if self.reading():  # FR 23: busy spinner at the header's right end.
      try:
        screen.addnstr(
          0, palette.width - 1, SPINNER[int(time.monotonic() * 10) % len(SPINNER)], 1
        )
      except curses.error:
        pass
    if self.message and getattr(self, "failed", False):
      palette.draw(screen, height - len(footer) - 2, [(self.message, "error")])
    else:
      put(height - len(footer) - 2, self.message)
    if self.error:
      palette.draw(
        screen,
        height - len(footer) - 1,
        [(f"Refresh failed: {self.error}; starts disabled", "error")],
      )
    for y, line in enumerate(footer, height - len(footer)):
      palette.draw(screen, y, [(line, None)] if self.confirm else footer_segments(line))
    screen.refresh()

  def quit(self):
    """Detach the frontend and abandon reads; False keeps the sidebar open."""
    self.saving = False
    try:
      if os.environ.get("TMUX_PANE"):
        detach_frontend(self.root)
    except ValueError as exc:
      self.message = str(exc)
      return False
    for job in (getattr(self, "_read", None), getattr(self, "_tmux", None)):
      if job is not None:
        job.cancel()  # Quit never waits on a read (FR 24).
    self._quit = True  # FR 8: a pending origin check's result is discarded.
    return True

  def close_prompt(self, width):
    """Two lines: the target, its title ending in … when it would not fit,
    then the confirm key, so [y] is always visible."""
    record = self.confirm["record"]
    head, title = f'Close session for {record["id"]} · "', mapping.text(record["title"])
    if cells(head + title + '"?') > width:
      title = clipped(title, max(width - cells(head) - 3, 0)) + "…"
    return [head + title + '"?', "[y] close / other cancels"]

  def run(self, screen):
    """FR 30, 32: while the sidebar runs, its starts hand their briefing
    warnings back for the status (sessions.QUIET), never to its terminal."""
    quiet, sessions.QUIET = sessions.QUIET, True
    try:
      self.loop(screen)
    finally:
      sessions.QUIET = quiet

  def loop(self, screen):
    self._screen = screen
    # Mouse v1 getmouse() fails on wheel-down unless REPORT_MOUSE_POSITION is in the mask.
    curses.mousemask(curses.ALL_MOUSE_EVENTS if hasattr(curses, "BUTTON5_PRESSED")
                     else curses.ALL_MOUSE_EVENTS | curses.REPORT_MOUSE_POSITION)
    curses.mouseinterval(0)
    try:
      curses.curs_set(0)
    except curses.error:
      pass
    while True:
      self.collect()
      if getattr(self, "saving", False) and not self._writes and self.quit():
        return
      self.reconcile_due()
      self.poll_pastes()
      self.poll_launches()
      # FR 15: every loop iteration draws the full frame; the terminal's
      # own cell diffing keeps unchanged content visually stable.
      self.draw(screen)
      tick = getattr(screen, "timeout", None)
      if tick is not None:
        tick(
          BUSY_TICK_MS if self.reading() else RECONCILE_TICK_MS
        )
      try:
        key = screen.get_wch() if hasattr(screen, "get_wch") else screen.getch()
      except curses.error:
        continue
      code = ord(key) if isinstance(key, str) else key
      if code == curses.ERR or getattr(self, "saving", False):
        # Timeout tick, or keys ignored while saving (FR 24): re-run the loop.
        continue
      # FR 19: the maps the last refresh built (getattr keeps hand-built
      # sidebars working).
      keys = getattr(self, "key_map", harnesses.ACTIONS)
      actions = getattr(self, "actions", {})
      if self.confirm is not None and code != curses.KEY_RESIZE:
        # Any key other than y, including q, Esc and mouse, only cancels;
        # a resize keeps the prompt and falls through to resize handling.
        if code == ord(keys["confirm"]):
          self.close()
        else:
          self.confirm = None
        continue
      if code == curses.KEY_MOUSE:
        # Read the event before picker_key: wheel-up (0x10000) would feed \x10 as filter text.
        # One KEY_MOUSE can stand for several queued events (a click's press and
        # release arrive in one read): take them all, or the rest wait for the
        # next input and a click acts one click late.
        events = []
        for _ in range(16):  # ncurses queues at most 16 (EV_MAX).
          try:
            events.append(curses.getmouse())
          except curses.error:
            break
        for _, x, row_y, _, state in events:
          self.mouse(row_y, state, x)
        continue
      if self.agent_choice is not None and self.agent_key(code):
        continue
      if self.picker_key(key):
        continue
      if getattr(self, "restore", None) is not None and self.restore_key(code):
        continue
      if self.search_key(code, key if isinstance(key, str) else chr(key) if 32 <= key < 127 else ""):
        continue
      key = code
      if key == ord(keys['restore']) and not (self.picker or self.agent_choice or self.keys or self.confirm or getattr(self, "restore", None)):
        self.open_restore()
        continue
      if key == ord(keys["quit"]):
        if getattr(self, "_writes", None):
          self.saving = True  # FR 24: exit once queued writes complete.
        elif self.quit():
          return
        continue
      if key == ord(keys["help"]):
        self.toggle_keys()
      elif key == 27:
        self.keys = False
        if getattr(self, "query", ""):  # Esc also drops a kept search.
          self.query = ""
          self.filter_rows(self.selected())
      elif key in actions:
        # FR 16/21: registry and key warnings stay until a refresh has none.
        self.message = "; ".join(getattr(self, "harness_warnings", ()))
        self.keys = False
        actions[key]()
      elif key == curses.KEY_RESIZE and os.environ.get("TMUX_PANE"):
        pane = os.environ["TMUX_PANE"]
        try:  # gmap-47: a failed resize keeps the loop; the next resize retries.
          try:
            # A divider drag redistributes width between the panes without
            # changing the window width; adopt the new pane width so the drag
            # sticks. A terminal/window resize changes the window width: keep the
            # user's pane_width across it instead. window_width (unlike
            # client_width) is always set, even with no client attached.
            win, width, panes = map(int, sessions.tmux(
              "display-message", "-p", "-t", pane,
              "#{window_width} #{pane_width} #{window_panes}"
            ).split())
            # gmap-196: a divider drag keeps both panes; a re-flow after a
            # pane died also holds the window width while the sidebar grows,
            # and adopting that would pin the blown-up layout.
            if win == self._window_cols and width != self.pane_width and panes == 2:
              self.pane_width = width
            self._window_cols = win
          except ValueError:
            pass  # No readable size: fall back to re-pinning the known width.
          sessions.tmux("resize-pane", "-t", pane, "-x", str(self.pane_width))
        except ValueError as exc:
          self.message = str(exc)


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
          if (
            sys.argv[1:] != ["--startup"]
            or time.monotonic() >= deadline
            or str(exc) != "controller: another start or sidebar owns this root"
          ):
            raise
          time.sleep(0.02)
      viewer = split_viewer(
        pane, *PLACEHOLDER, "Select work in the sidebar. Ctrl-b ; returns to it."
      )
      bar = None
      try:
        sessions.tmux("resize-pane", "-t", pane, "-x", str(WIDTH))
        runner = ThreadPoolExecutor(max_workers=1)
        bar = Sidebar(root, viewer, runner)
        try:
          curses.wrapper(bar.run)
        finally:
          # FR 24: terminate in-flight bd reads, then the worker ends at once.
          with tracker.stopped_reads():
            runner.shutdown(cancel_futures=True)
      finally:
        # Quit closes the frontend only: the viewer client, not work sessions.
        try:  # gmap-47: a slow or failed kill-pane must not end main() loudly.
          subprocess.run(
            sessions.command("kill-pane", "-t", bar.viewer if bar else viewer),
            capture_output=True,
            timeout=10,
          )
        except (OSError, subprocess.SubprocessError):
          print(
            "gmap: viewer cleanup failed; the viewer pane may remain",
            file=sys.stderr,
          )
  except ValueError as exc:
    print(mapping.text(f"gmap: {exc}"), file=sys.stderr)
    return 1
  return 0


if __name__ == "__main__":
  sys.exit(main())
