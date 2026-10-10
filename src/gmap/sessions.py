"""Exact tmux ownership, serialized native starts and native attachment."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from urllib.parse import quote
from contextlib import contextmanager
from pathlib import Path

from gmap.mapping import workspace

HARNESSES = ("claude", "codex", "spectre")
SPECTRE_AGENTS = ("miranda", "edi", "liara", "tali")
NOT_STARTED, UNKNOWN = "Not started", "Unknown"


def native_command(harness, record, agent=None):
  """Build the native harness argv for this work record."""
  if agent is not None and (harness != "spectre" or agent not in SPECTRE_AGENTS):
    raise ValueError("launch: agent must be supported and used with Spectre")
  if harness == "spectre":
    agent = "miranda" if agent is None else agent
    return [
      "sr2-spectre",
      "--agent",
      agent,
      "--session-id",
      record["id"],
    ]
  return [harness]


def identity(root, work_id):
  # Keep internal lock/frontend identities stable during a live code upgrade.
  if work_id == "controller" or work_id.startswith("\0"):
    return "gmap-" + hashlib.sha256((str(root) + "\0" + work_id).encode()).hexdigest()
  bead = quote(work_id, safe="-").replace(".", "%2E")
  root_hash = hashlib.sha256(str(root).encode()).hexdigest()[:12]
  return f"gmap-{bead}-{root_hash}"


def command(*args):
  socket = os.environ.get("GMAP_TMUX_SOCKET")
  return ["tmux", *(["-S", socket] if socket else []), *args]


def tmux(*args):
  try:
    return subprocess.run(
      command(*args), capture_output=True, text=True, check=True, timeout=10
    ).stdout.strip()
  except (OSError, subprocess.SubprocessError) as exc:
    raise ValueError(f"tmux: {exc}") from exc


def scope_unit(name):
  return re.sub(r"[^A-Za-z0-9:_.-]", "_", name) + ".scope"


def scope_limits():
  """Return (memory_max, memory_swap_max) from the config file, read fresh."""
  path = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "gmap" / "config.toml"
  try:
    config = tomllib.loads(path.read_text())
  except OSError:
    return "6G", "0"
  except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
    raise ValueError(f"scope config: cannot parse {path}") from exc
  scope = config.get("scope", {})
  values = {}
  for key, default in (("memory_max", "6G"), ("memory_swap_max", "0")):
    value = scope.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (str, int)):
      raise ValueError(f"scope config: invalid {key} in {path}")
    values[key] = str(value)
  return values["memory_max"], values["memory_swap_max"]


def stop_scope(unit):
  """Stop the named user scope; a unit that is not loaded is a no-op."""
  try:
    result = subprocess.run(
      ["systemctl", "--user", "stop", unit],
      capture_output=True, text=True, check=False, timeout=10
    )
  except (OSError, subprocess.SubprocessError) as exc:
    raise ValueError(f"systemctl: {exc}") from exc
  if result.returncode and "not loaded" not in result.stderr:
    raise ValueError(f"systemctl: {result.stderr.strip()}")


@contextmanager
def lock(root, name, busy):
  """Hold a root-scoped transient flock; yield its fd. Busy raises ValueError(busy)."""
  directory = Path(tempfile.gettempdir()) / f"gmap-{os.getuid()}"
  directory.mkdir(mode=0o700, exist_ok=True)
  info = directory.lstat()
  if directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
    raise ValueError("controller: unsafe lock directory")
  fd = os.open(
    directory / identity(root, name), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
  )
  try:
    try:
      fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
      raise ValueError(busy) from exc
    yield fd
  finally:
    os.close(fd)


@contextmanager
def controller(root):
  with lock(root, "controller", "controller: another start or sidebar owns this root"):
    yield


def list_panes():
  """One batched list-panes read over every session: pane ID, session name,
  the ownership tags, pane state and the session's live-pane count, so a
  batched verification needs only this single call (FR 13)."""
  result = subprocess.run(
    command(
      "list-panes",
      "-a",
      "-F",
      ("#{pane_id}\t#{session_name}\t#{@gmap-root}\t#{@gmap-work}\t"
       "#{@gmap-harness}\t#{@gmap-workspace}\t#{@gmap-ready}\t#{pane_dead}\t#{pane_pid}"),
    ),
    capture_output=True,
    text=True,
    check=False,
    timeout=10,
  )
  if result.returncode:
    message = result.stderr.strip()
    if "no server running" in message or "No such file" in message:
      return []
    raise ValueError(f"tmux: cannot verify ownership: {message}")
  return [row.split("\t") for row in result.stdout.splitlines()]

def _state(dead, pid, ready):
  state = UNKNOWN
  if ready == "yes":
    if dead == "1":
      state = "Exited"
    elif dead == "0":
      try:
        os.kill(int(pid), 0)
        state = "Alive"
      except (OSError, ValueError):
        pass
  return state

def _session(pane, name, row, root, work_id):
  """Build the session dict from a verified list-panes row, or raise ValueError."""
  tags = dict(zip(("root", "work", "harness", "workspace", "ready"), row[2:7]))
  if (
    tags["root"] != json.dumps(str(root))
    or (work_id is not None and tags["work"] != json.dumps(work_id))
    or tags["harness"] not in HARNESSES
  ):
    raise ValueError("tmux: foreign or unverifiable session; launch disabled")
  try:
    folder = json.loads(tags["workspace"])
    if not isinstance(folder, str) or not Path(folder).is_absolute():
      raise ValueError()
  except ValueError as exc:
    raise ValueError("tmux: unverifiable workspace tag") from exc
  return dict(
    pane=pane,
    name=name,
    state=_state(row[7], row[8], tags["ready"]),
    pid=row[8],
    workspace=folder,
    harness=tags["harness"],
  )

def _matches(rows, root, work_id):
  """Owned rows for one work ID: the exact session name, or the (root, work) tags."""
  name = identity(root, work_id)
  return [row for row in rows
          if len(row) == 9
          and (row[1] == name or row[2:4] == [json.dumps(str(root)), json.dumps(work_id)])]

def _occupied(rows):
  """Session names whose live panes exceed one, so any pane of such a session
  is unverifiable (foreign panes share the owned session)."""
  live = {}
  for row in rows:
    if row[7] == "0":
      live[row[1]] = live.get(row[1], 0) + 1
  return {name for name, count in live.items() if count > 1}

def _verify_row(root, work_id, row, shared):
  """Verify one candidate row against the ownership rules, returning the
  session dict; raises ValueError for any foreign or unverifiable outcome."""
  pane, name = row[0], row[1]
  if name in shared:
    raise ValueError("tmux: foreign panes share the owned session")
  return _session(pane, name, row, root, work_id)

def inspect(root, work_id):
  rows = list_panes()
  matches = _matches(rows, root, work_id)
  if not matches:
    return None
  if len(matches) != 1:
    raise ValueError("tmux: uncertain ownership; expected one exact pane")
  return _verify_row(root, work_id, matches[0], _occupied(rows))

def status(root, work_id):
  """Return (session, state, reason): session dict or None; state is "Not started", the session's state, or "Unknown"; reason is "" unless unverifiable."""
  try:
    session = inspect(root, work_id)
  except ValueError as exc:
    return None, UNKNOWN, str(exc)
  if session is None:
    return None, NOT_STARTED, ""
  return session, session["state"], ""

def status_all(root, work_ids):
  """Batched FR 13: one list-panes read for every work ID; each value has the
  same (session, state, reason) contract as status.  When the batched read
  finds no owned sessions the result is delegated to the per-row probe."""
  results = {}
  rows = list_panes()
  shared = _occupied(rows)
  for work_id in work_ids:
    matches = _matches(rows, root, work_id)
    if not matches:
      results[work_id] = (None, NOT_STARTED, "")
    elif len(matches) != 1:
      results[work_id] = (None, UNKNOWN, "tmux: uncertain ownership; expected one exact pane")
    else:
      try:
        session = _verify_row(root, work_id, matches[0], shared)
        results[work_id] = (session, session["state"], "")
      except ValueError as exc:
        results[work_id] = (None, UNKNOWN, str(exc))
  if not any(r[0] is not None for r in results.values()):
    return {wid: status(root, wid) for wid in work_ids}
  return results


def start(root, record, folder, harness, agent=None):
  with controller(root):
    return launch(root, record, folder, harness, agent)


def launch(root, record, folder, harness, agent=None):
  """Start or reuse the owned terminal; the caller holds controller(root)."""
  argv = native_command(harness, record, agent)
  existing = inspect(root, record["id"])
  if existing:
    if existing["state"] == UNKNOWN:
      raise ValueError("tmux: uncertain launch; inspect owned pane before retry")
    return existing
  if record["status"] == "closed":
    raise ValueError("launch: closed record")
  if folder is None:
    raise ValueError("launch: Unfiled record")
  cwd = workspace(root, folder["path"])
  native = shutil.which(argv[0]) if harness in HARNESSES else None
  if not native:
    raise ValueError("launch: native harness unavailable")
  if shutil.which("systemd-run") is None:
    raise ValueError("launch: systemd-run unavailable")
  memory_max, memory_swap_max = scope_limits()
  name = identity(root, record["id"])
  unit = scope_unit(name)
  # A leftover scope from a harness that exited on its own is stopped before
  # the tmux session is reserved, so a failure leaves no tmux session behind.
  probe = subprocess.run(
    ["systemctl", "--user", "show", "-p", "ActiveState", "--value", unit],
    capture_output=True, text=True, timeout=10
  )
  if not probe.returncode and probe.stdout.strip() == "active":
    stop_scope(unit)
  # Reserve before launching. Failure leaves evidence; never blindly retry.
  pane = tmux(
    "new-session",
    "-d",
    "-s",
    name,
    "-c",
    str(cwd),
    "-P",
    "-F",
    "#{pane_id}",
    "sleep",
    "86400",
  )
  for key, value in dict(
    root=json.dumps(str(root)),
    work=json.dumps(record["id"]),
    harness=harness,
    workspace=json.dumps(str(cwd)),
    ready="unknown",
  ).items():
    tmux("set-option", "-p", "-t", pane, "@gmap-" + key, value)
  tmux("set-option", "-w", "-t", pane, "remain-on-exit", "on")
  tmux(
    "respawn-pane", "-k", "-t", pane, "-c", str(cwd),
    "systemd-run", "--user", "--scope", "--quiet", "--unit=" + unit,
    "-p", "MemoryMax=" + memory_max, "-p", "MemorySwapMax=" + memory_swap_max,
    "--", "/usr/bin/env", "SR2_SCOPE_UNIT=" + unit, native, *argv[1:]
  )
  tmux("set-option", "-p", "-t", pane, "@gmap-ready", "yes")
  return inspect(root, record["id"])


def open_terminal(session):
  if session is None or session["state"] == UNKNOWN:
    raise ValueError("open: missing or unverifiable managed terminal")
  attach(session["name"])


def attach(name):
  if os.environ.get("TMUX"):
    tmux("switch-client", "-t", name)
  else:
    # Inherit the actual terminal. No PTY proxy or automated detach/input.
    os.execvp("tmux", command("attach-session", "-t", name))


def output(session):
  return tmux("capture-pane", "-p", "-S", "-", "-t", session["pane"])
