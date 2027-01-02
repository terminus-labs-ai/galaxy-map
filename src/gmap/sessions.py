"""Exact tmux ownership, serialized native starts and native attachment."""

import fcntl
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import yaml
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from gmap import mapping
from gmap.mapping import workspace

NOT_STARTED, UNKNOWN = "Not started", "Unknown"
# FR 9: --agent on a harness without a roster, or an agent its roster does
# not hold.  The "agent must be supported" prefix is kept.
AGENT_MESSAGE = (
  "launch: agent must be supported and used with a harness that has an agent roster"
)
# The squadron roster is data in the sr2-spectre home, not a gmap constant:
# every <agents dir>/*.yaml whose config carries an agent name is an agent.
# base.yaml is the shared squadron config: the one file there with no agent
# name, so it is never an agent.
BASE_AGENT = "base"
# The default agent when discovery finds it; never launched when the
# discovered roster does not hold it (the first sorted agent takes it).  The
# one permitted roster name in src/gmap (AC 5): the bead's design names this
# default, and GMAP_DEFAULT_AGENT overrides it so the suite proves the
# fallback picks a discovered name, never a hardcoded one.
PREFERRED_DEFAULT = "miranda"
# Seconds a swept process gets to exit after SIGTERM, and again after SIGKILL.
SWEEP_GRACE = 2


def preferred_default():
  return os.environ.get("GMAP_DEFAULT_AGENT", PREFERRED_DEFAULT)


def agents_dir():
  """The squadron agents directory, resolved like sr2-spectre's SR2_HOME:
  $SR2_HOME/agents, else ~/.sr2/agents."""
  home = os.environ.get("SR2_HOME")
  root = Path(home).expanduser() if home else Path.home() / ".sr2"
  return root / "agents"


def spectre_agents():
  """The discovered roster: sorted stems of <agents dir>/*.yaml except base,
  the shared squadron config (the only file there with no agent.name).  Read
  fresh per call, so a new agent YAML needs no gmap restart; a missing or
  empty directory discovers no agents."""
  try:
    files = sorted(agents_dir().glob("*.yaml"))
  except OSError:
    return ()
  agents = []
  for file in files:
    if file.stem == BASE_AGENT:
      continue
    try:
      data = yaml.safe_load(file.read_text())
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
      data = None
    if isinstance(data, dict) and (data.get("agent") or {}).get("name"):
      agents.append(file.stem)
  return tuple(agents)


def no_agents_message():
  return f"spectre: no agents in {agents_dir()}"


def default_agent(agents):
  """The agent to launch when none is chosen: the preferred default when
  discovered, else the first agent in sorted order; never a name that does
  not exist."""
  if not agents:
    raise ValueError(no_agents_message())
  preferred = preferred_default()
  return preferred if preferred in agents else agents[0]


def native_command(harness, record, agent=None, brief=None):
  """Build the native harness argv for this work record through the registry
  (FR 9-10): the harness must be configured, and a harness with a roster keeps
  today's discovery, default-agent and rejection rules.  A `brief` is appended
  as the single final argv element (FR 29)."""
  from gmap import harnesses

  _, registry, _ = harnesses.load()
  entry = registry.get(harness)
  if entry is None:
    raise ValueError(f"launch: unknown harness {harness}")
  if entry["agents"] is None:
    if agent is not None:
      raise ValueError(AGENT_MESSAGE)
    words = harnesses.argv(entry, record)
  else:
    agents = spectre_agents()
    if agent is None:
      agent = default_agent(agents)
    elif agent not in agents:
      raise ValueError(AGENT_MESSAGE)
    words = harnesses.argv(entry, record, agent)
  if brief is not None:
    words.append(brief)
  return words


# FR 30, 32: the sidebar sets this for its run, so launch() hands a fresh
# start's briefing warnings back on the session under "warnings" for the
# sidebar status; off (gmap start), they are printed on stderr.
QUIET = False


def briefing(harness, record, warn=None, prompt=None, result=None):
  """FR 28-30, 32: (registry entry, rendered warmup briefing, paste_wait) for
  a fresh start of a harness that injects (`argv` or `paste`), else None.
  Render warnings go to `warn`, by default stderr; any failure building the
  briefing gives None with one warning, so the launch proceeds bare.  Launch
  links FR 10 (gmap-130): a `result` list also takes the no-inject warning,
  the one that rides the launch's result line rather than stderr.

  Launch links FR 10: with a `prompt`, the delivered text is the briefing,
  one blank line, then the prompt; when building the briefing fails (its
  warning stays) it is the prompt alone.  A harness that does not inject
  starts bare with the warning `launch: <harness> has no inject; prompt not
  delivered`."""
  from gmap import harnesses, warmup

  if warn is None:
    def warn(warning):
      print(mapping.text(warning), file=sys.stderr)
  def result_line(warning):  # FR 10, row 240: to `result` when given, else `warn`.
    if result is not None:
      result.append(warning)
    else:
      warn(warning)
  entry, settings = None, {"paste_wait": warmup.PASTE_WAIT}
  try:
    _, registry, _ = harnesses.load()
    entry = registry.get(harness)
    if entry is None or entry["inject"] not in ("argv", "paste"):
      if prompt is not None:
        result_line(f"launch: {harness} has no inject; prompt not delivered")
      return None
    settings, warnings = warmup.load()
    brief, rendered = warmup.render(record, settings)
  except Exception as exc:
    warn(f"warmup: {exc}; launched without briefing")
    if prompt is None or entry is None:
      return None
    return entry, prompt, settings["paste_wait"]
  for warning in warnings + rendered:
    warn(warning)
  if is_draft(record["id"]):
    brief = ""  # No bead to brief on: gmap adopt prints its briefing.
  if prompt is not None:
    brief = f"{brief}\n\n{prompt}" if brief else prompt
  return entry, brief, settings["paste_wait"]


def paste_poll(session, text, harness, paste_wait, deadline, clients=0):
  """One FR 30 poll of the session's pane: when the harness's idle condition
  (FR 17) holds, paste `text` through a tmux buffer and press Enter.  Returns
  None while the pane is not idle and `deadline` (time.monotonic()) has not
  passed, else the warnings: empty on a paste, when more than `clients`
  clients are attached (the user opened the pane: cancelled silently) or when
  the pane is dead (the launch failed); one timeout warning past the
  deadline; one FR 32 warning when a tmux call fails (the session keeps
  running)."""
  try:
    # session_attached counts the clients on the session (tmux 3.6 leaves
    # window_attached empty even with a client attached).
    dead, attached = tmux(
      "display-message", "-p", "-t", session, "#{pane_dead}:#{session_attached}"
    ).split(":")
    if dead == "1" or int(attached or "0") > clients:
      return []
    screen = tmux("capture-pane", "-p", "-t", session)
    # gmap-80: a blocked dialog waits on a human, so the paste guard must not
    # answer it — treat "blocked" like "running" (keep waiting for idle until
    # the deadline) and never paste into it.
    if (
      classify_activity(harness["name"], screen, {harness["name"]: harness})
      not in ("running", "blocked")
    ):
      buffer = "gmap-warmup-" + session
      tmux("load-buffer", "-b", buffer, "-", input=text)
      tmux("paste-buffer", "-p", "-d", "-b", buffer, "-t", session)
      tmux("send-keys", "-t", session, "Enter")
      return []
  except ValueError as exc:
    return [f"warmup: {exc}; launched without briefing"]
  if time.monotonic() >= deadline:
    return [
      f"warmup: {harness['name']} did not reach idle within {paste_wait}s;"
      " briefing not injected"
    ]
  return None


def paste_briefing(session, text, harness, paste_wait):
  """FR 30: poll the session's pane once per second (paste_poll) until it
  pastes, is cancelled or `paste_wait` seconds pass; returns the warnings."""
  deadline = time.monotonic() + paste_wait
  while True:
    warnings = paste_poll(session, text, harness, paste_wait, deadline)
    if warnings is not None:
      return warnings
    time.sleep(1)


def identity(root, work_id):
  # Keep internal lock/frontend identities stable during a live code upgrade.
  if work_id == "controller" or work_id.startswith("\0"):
    return "gmap-" + hashlib.sha256((str(root) + "\0" + work_id).encode()).hexdigest()
  bead = quote(work_id, safe="-").replace(".", "%2E")
  root_hash = hashlib.sha256(str(root).encode()).hexdigest()[:12]
  return f"gmap-{bead}-{root_hash}"


# A session started before its bead exists ([quick.*] create = false) has a draft
# work ID, "~<entry>-<n>"; gmap adopt gives the session its bead's identity.
DRAFT = "~"


def is_draft(work_id):
  return work_id.startswith(DRAFT)


def draft_id(root, name, held=()):
  """A free draft ID for a quick entry.  An adopted session keeps its draft's
  scope, so the ID it started under stays taken while it lives."""
  taken = {json.dumps(work_id) for work_id in held}
  tags = subprocess.run(
    command("list-panes", "-a", "-F", "#{@gmap-root}\t#{@gmap-work}\t#{@gmap-origin}"),
    capture_output=True, text=True, check=False, timeout=10,
  ).stdout
  for line in tags.splitlines():
    owner, *works = line.split("\t")
    if owner == json.dumps(str(root)):
      taken.update(works)
  number = 1
  while json.dumps(f"{DRAFT}{name}-{number}") in taken:
    number += 1
  return f"{DRAFT}{name}-{number}"


def draft_pane(pane):
  """(root, draft ID) of the draft session running in this tmux pane."""
  tags = [tmux("show-options", "-pqv", "-t", pane, "@gmap-" + key)
          for key in ("root", "work")] if pane else ["", ""]
  if not all(tags):
    raise ValueError("adopt: run it inside a gmap session")
  root, work_id = map(json.loads, tags)
  if not is_draft(work_id):
    raise ValueError(f"adopt: this session already belongs to {work_id}")
  return Path(root), work_id


def adopt(root, draft, work_id, pane):
  """Give a draft's session its bead's name and work tag.  One tmux command
  list: a name already taken fails the rename and runs nothing after it."""
  tmux(
    "rename-session", "-t", pane, identity(root, work_id),
    ";", "set-option", "-p", "-t", pane, "@gmap-work", json.dumps(work_id),
    ";", "set-option", "-p", "-t", pane, "@gmap-origin", json.dumps(draft),
  )


def origin(session):
  """The draft ID an adopted session started under; "" for any other session
  and for one that is gone."""
  try:
    tag = tmux("show-options", "-pqv", "-t", session["pane"], "@gmap-origin")
  except ValueError:
    return ""
  return json.loads(tag) if tag else ""


def platform():
  """The platform gmap runs as: GMAP_PLATFORM when set, else sys.platform."""
  return os.environ.get("GMAP_PLATFORM", sys.platform)


def command(*args):
  socket = os.environ.get("GMAP_TMUX_SOCKET")
  return ["tmux", *(["-S", socket] if socket else []), *args]


def tmux(*args, input=None):
  try:
    return subprocess.run(
      command(*args), input=input, capture_output=True, text=True, check=True,
      timeout=10,
    ).stdout.strip()
  except (OSError, subprocess.SubprocessError) as exc:
    # Amendment 4 (gmap-159): str(CalledProcessError) has no stderr, so a
    # non-zero exit reports what tmux said when it said anything.
    if isinstance(exc, subprocess.CalledProcessError) and (exc.stderr or "").strip():
      raise ValueError(f"tmux: {exc.stderr.strip()}") from exc
    raise ValueError(f"tmux: {exc}") from exc


def user_bus_env():
  """The user-manager bus for systemd-run/systemctl --user, spelled out.  A
  gmap started outside a login session (a system service, a web terminal, a
  tmux server first started by one) lacks XDG_RUNTIME_DIR and
  DBUS_SESSION_BUS_ADDRESS, and every --user call then fails with "Failed to
  connect to user scope bus".  The pane also inherits the tmux server's
  environment, not gmap's, so the launch passes these explicitly.  Values
  already set win; the fallback is systemd's standard /run/user/<uid>, which
  exists while the user is logged in or has lingering enabled."""
  runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
  return {
    "XDG_RUNTIME_DIR": runtime,
    "DBUS_SESSION_BUS_ADDRESS": os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    or f"unix:path={runtime}/bus",
  }


def systemctl(*args):
  """Run one user-systemd systemctl call; the shared timeout/ValueError
  wrapping sessions.tmux uses, so a missing or hanging systemctl surfaces
  as ValueError at every caller.  Non-zero returncode never raises here:
  each caller keeps its own returncode rules (the launch leftover probe
  treats any failure as not a leftover)."""
  try:
    return subprocess.run(
      ["systemctl", "--user", *args],
      env={**os.environ, **user_bus_env()},
      capture_output=True,
      text=True,
      check=False,
      timeout=10,
    )
  except (OSError, subprocess.SubprocessError) as exc:
    raise ValueError(f"systemctl: {exc}") from exc


def scope_unit(name):
  return re.sub(r"[^A-Za-z0-9:_.-]", "_", name) + ".scope"


def config_path():
  return (
    Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config")))
    / "gmap"
    / "config.toml"
  )


def scope_limits():
  """Return (memory_max, memory_swap_max) from the config file, read fresh.
  FR 3/4: a missing file may default; a file that cannot be read or parsed,
  or a non-table [scope], raises ValueError naming the path.  Only
  FileNotFoundError defaults -- IsADirectoryError and PermissionError are
  OSError subclasses that must fail loudly, so their catch comes first."""
  path = config_path()
  try:
    config = tomllib.loads(path.read_text())
  except FileNotFoundError:
    return "6G", "0"
  except OSError as exc:
    raise ValueError(f"scope config: cannot read {path}") from exc
  except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
    raise ValueError(f"scope config: cannot parse {path}") from exc
  scope = config.get("scope", {})
  if not isinstance(scope, dict):
    raise ValueError(f"scope config: invalid [scope] in {path}")
  values = {}
  for key, default in (("memory_max", "6G"), ("memory_swap_max", "0")):
    value = scope.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (str, int)):
      raise ValueError(f"scope config: invalid {key} in {path}")
    values[key] = str(value)
  return values["memory_max"], values["memory_swap_max"]


def stop_scope(unit):
  """Stop the named user scope and reset its failed state; a unit that is
  not loaded is a no-op.  An OOM-killed scope stays loaded+failed after a
  successful stop, which would make the next systemd-run with the same unit
  name die on the name collision; reset-failed unloads it."""
  result = systemctl("stop", unit)
  if result.returncode and "not loaded" not in result.stderr:
    raise ValueError(f"systemctl: {result.stderr.strip()}")
  result = systemctl("reset-failed", unit)
  if result.returncode and "not loaded" not in result.stderr \
      and "not-found" not in result.stderr:
    raise ValueError(f"systemctl: {result.stderr.strip()}")


def snapshot_path():
  """The session snapshot file: $XDG_STATE_HOME/gmap/sessions.json (default
  ~/.local/state), resolved fresh per call like config_path()."""
  return (
    Path(
      os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local" / "state"))
    )
    / "gmap"
    / "sessions.json"
  )


def snapshot_read():
  """The snapshot's session entries.  A missing or corrupt file reads as no
  sessions (AC 8): the sidebar must run without a snapshot.  Any other IO
  failure raises ValueError naming the path, like sessions.tmux."""
  try:
    text = snapshot_path().read_bytes().decode("utf-8")
  except (FileNotFoundError, UnicodeDecodeError):
    return []
  except OSError as exc:
    raise ValueError(f"snapshot: cannot read {snapshot_path()}") from exc
  try:
    data = json.loads(text)
  except (ValueError, UnicodeDecodeError):
    return []
  sessions_list = data.get("sessions") if isinstance(data, dict) else None
  return sessions_list if isinstance(sessions_list, list) else []


def snapshot_write(entries):
  """Write the entries as {"version": 1, "sessions": [...]} to a 0600 file
  atomically: a dot-named temporary (which a concurrent reader never takes
  for the snapshot) renamed into place, the links.py pattern.  A failure
  raises ValueError naming the path and leaves no partial file."""
  path = snapshot_path()
  temporary = path.with_name("." + path.name + ".tmp")
  try:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(
      temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "w", encoding="utf-8") as file:
      json.dump(dict(version=1, sessions=entries), file)
    os.replace(temporary, path)
  except OSError as exc:
    try:
      temporary.unlink()
    except OSError:
      pass
    raise ValueError(f"snapshot: cannot write {path}") from exc


def _entry_key(held):
  """(root, work_id) of a snapshot entry, or None when held is not a dict
  carrying both keys.  The single (root, work_id) match predicate shared by
  snapshot_upsert, snapshot_remove and snapshot_sync: a held entry matches
  only when _entry_key(held) equals the target pair, so non-dict items and
  dicts missing either key never match and are always kept."""
  if not isinstance(held, dict) or "root" not in held or "work_id" not in held:
    return None
  return held["root"], held["work_id"]


def snapshot_upsert(entry):
  """Insert or replace the entry keyed on (root, work_id)."""
  entries = [
    held
    for held in snapshot_read()
    if _entry_key(held) != (entry["root"], entry["work_id"])
  ]
  entries.append(entry)
  snapshot_write(entries)


def snapshot_remove(root, work_id):
  """Drop the (root, work_id) entry; an absent entry is a no-op."""
  root = str(root)
  snapshot_write(
    [
      held
      for held in snapshot_read()
      if _entry_key(held) != (root, work_id)
    ]
  )


def snapshot_sync(root, rows):
  """One snapshot refresh over a batched read_panes row list: every live
  owned pane of this root upserts its entry (root, work ID, harness, agent),
  entries of panes not in the read survive (a directly killed pane's entry
  waits for its own removal), and rows failing the ownership check
  (_session's tag rules) are skipped."""
  from gmap import harnesses

  fresh = {}
  for row in rows:
    if len(row) != 12 or row[2] != json.dumps(str(root)):
      continue
    try:
      work_id = json.loads(row[3])
    except ValueError:
      continue
    if (
      not isinstance(work_id, str)
      or not work_id
      or work_id == "controller"
      or work_id.startswith("\0")
      or is_draft(work_id)  # No bead to restore it on.
      or not harnesses.NAME_RULE.match(row[4])
    ):
      continue
    fresh[(str(root), work_id)] = dict(
      root=str(root), work_id=work_id, harness=row[4], agent=row[11] or None
    )
  kept = [
    held
    for held in snapshot_read()
    if _entry_key(held) not in fresh
  ]
  snapshot_write(kept + list(fresh.values()))


def restore_candidates(root, entries):
  """The snapshot entries this root can restore: an entry is a candidate
  when it belongs to this root and its session has no live owned pane
  (inspect reads as None).  Entries of another root and entries whose
  session is still alive never appear."""
  root = str(root)
  candidates = []
  for entry in entries:
    if not isinstance(entry, dict) or entry.get("root") != root:
      continue
    work_id = entry.get("work_id")
    if not isinstance(work_id, str) or not work_id:
      continue
    try:
      live = inspect(root, work_id)
    except ValueError:
      continue  # An unverifiable pane is not proof of a dead session.
    if live is None:
      candidates.append(entry)
  return candidates


# Snapshot IO failures are kept until the sidebar's next status update.  The
# read helpers cannot return a warning without changing their established
# (rows, error) contract; a failed merge must not become a tmux read failure.
_snapshot_warnings = {}
_snapshot_warned = set()


def report_snapshot_warning(root, exc):
  """Record this root's snapshot IO warning once per failure episode."""
  key = str(root)
  if key not in _snapshot_warned:
    _snapshot_warnings[key] = str(exc)
    _snapshot_warned.add(key)


def _merge_snapshot(root, rows):
  """Merge one successful read, reporting an IO failure once per failure run."""
  key = str(root)
  try:
    snapshot_sync(root, rows)
  except ValueError as exc:
    report_snapshot_warning(root, exc)
  else:
    # A later failure after a successful retry is a new warning episode.
    _snapshot_warned.discard(key)


def take_snapshot_warning(root):
  """Return and clear this root's pending snapshot IO warning, if any."""
  return _snapshot_warnings.pop(str(root), "")


def ps(*args):
  try:
    return subprocess.run(
      ["ps", *args], capture_output=True, text=True, check=True, timeout=10
    ).stdout
  except (OSError, subprocess.SubprocessError) as exc:
    raise ValueError(f"ps: {exc}") from exc


def descendants(pid):
  """Transitive children of pid from one `ps -axo pid=,ppid=` read."""
  children = {}
  for line in ps("-axo", "pid=,ppid=").splitlines():
    fields = line.split()
    if len(fields) == 2 and all(field.isdigit() for field in fields):
      children.setdefault(int(fields[1]), set()).add(int(fields[0]))
  found, frontier = set(), [pid]
  while frontier:
    for child in children.get(frontier.pop(), ()):
      if child not in found:
        found.add(child)
        frontier.append(child)
  return found


def marked(name):
  """PIDs whose `ps -axE -o pid=,command=` row holds the exact token
  GMAP_SESSION=<name>, from one read, minus the gmap process itself."""
  token = "GMAP_SESSION=" + name
  found = set()
  for line in ps("-axE", "-o", "pid=,command=").splitlines():
    fields = line.split()
    if fields and fields[0].isdigit() and token in fields[1:]:
      found.add(int(fields[0]))
  return found - {os.getpid()}


def owned(name, pane_pid):
  """The sweep's candidate set: the pane's transitive children (when a live
  pane PID is given) plus every process marked for name.  Raises
  ValueError("ps: ...") when a read fails."""
  found = descendants(pane_pid) if pane_pid is not None else set()
  return {pid for pid in found | marked(name) if pid > 1}


def _signal(pids, sig):
  """Send sig to each PID; returns (sent, refused).  A PID that is gone is
  in neither set; EPERM puts it in refused."""
  sent, refused = set(), set()
  for pid in pids:
    try:
      os.kill(pid, sig)
      sent.add(pid)
    except ProcessLookupError:
      pass
    except PermissionError:
      refused.add(pid)
  return sent, refused


def _alive_after_grace(pids):
  """The PIDs still present once they all exit or SWEEP_GRACE passes."""
  deadline = time.monotonic() + SWEEP_GRACE
  while True:
    pids = set().union(*_signal(pids, 0))  # signal 0: sent or EPERM means present
    if not pids or time.monotonic() >= deadline:
      return pids
    time.sleep(0.05)


def sweep(pids):
  """SIGTERM every candidate, SIGKILL those alive after the grace, then
  wait again; returns (killed, survivors).  Only pids is ever signalled."""
  sent, survivors = _signal(pids, signal.SIGTERM)
  sent, refused = _signal(_alive_after_grace(sent), signal.SIGKILL)
  survivors |= refused | _alive_after_grace(sent)
  return set(pids) - survivors, survivors


def _pids(pids):
  return ", ".join(str(pid) for pid in sorted(pids))


def cleanup(root, work_id, session, kill):
  """Close the work's session through kill() (called exactly once; its
  ValueError propagates) and return the status-line suffix, never raising
  after a successful kill.  Linux stops the work's scope after the kill;
  darwin reads its candidates while the pane is alive, kills, then sweeps.
  The work's snapshot entry is dropped once the kill succeeded."""
  system = platform()
  # An adopted session's scope and environment keep its draft's identity.
  name = identity(root, origin(session) or work_id)
  if system == "darwin":
    pane_pid = int(session["pid"]) if session["state"] == "Alive" else None
    try:
      candidates = owned(name, pane_pid)
    except ValueError as exc:
      candidates = exc
  kill()
  try:
    snapshot_remove(root, work_id)
  except ValueError as exc:
    suffix = f"; {exc}"
  else:
    suffix = ""
  if system == "linux":
    try:
      stop_scope(scope_unit(name))
    except ValueError as exc:
      return suffix + f"; scope stop failed: {exc}"
  elif system == "darwin":
    if isinstance(candidates, ValueError):
      return suffix + f"; sweep failed: {candidates}"
    killed, survivors = sweep(candidates)
    if survivors:
      return suffix + f"; {len(survivors)} owned processes still running: {_pids(survivors)}"
    if killed:
      return suffix + f"; swept {len(killed)} processes"
  return suffix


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


class ReportedFailure(ValueError):
  """A failed batched list-panes read.  Owned by the read itself: it carries
  the operator-facing message; the status surface reports it (nonzero exit,
  no traceback) instead of folding it into a row (FR 13)."""

  pass


def _read_failure(message):
  """The reported failure of a failed batched list-panes read (FR 13): an
  unreachable server propagates with its own message; any other failure gets
  the ownership prefix."""
  if "no server running" in message:
    return ReportedFailure(message)
  return ReportedFailure(f"tmux: cannot verify ownership: {message}")


def _read_panes(root):
  """Read panes and merge a successful result for this root (FR 3).  The raw
  read keeps its established signature and (rows, error) contract."""
  rows, error = read_panes()
  if not error:
    _merge_snapshot(root, rows)
  return rows, error


def list_panes(root=None):
  """The read's rows under the base folding rules: a failed read contributes
  no rows, exactly as inspect has always seen it.  A root enables the
  refresh merge without changing the raw read's public signature."""
  rows, error = _read_panes(root) if root is not None else read_panes()
  return [] if error else rows


def read_panes():
  """One batched list-panes read over every session: pane ID, session name,
  the ownership tags, pane state, the session's live-pane count and the
  hook-reported activity, so a batched verification needs only this single
  call (FR 13; hook activity FR 6).  A failure returns (rows, error)
  instead of dying mid-report: an unreachable server
  ("no server running") carries its message up as the distinct failure the
  callers report once per read, a missing socket directory is the plain
  empty read, and any other failure carries its raw message for the caller
  to report."""
  result = subprocess.run(
    command(
      "list-panes",
      "-a",
      "-F",
      (
        "#{pane_id}\t#{session_name}\t#{@gmap-root}\t#{@gmap-work}\t"
        "#{@gmap-harness}\t#{@gmap-workspace}\t#{@gmap-ready}\t#{pane_dead}\t#{pane_pid}\t#{session_id}\t"
        "#{@gmap-activity}\t#{@gmap-agent}"
      ),
    ),
    capture_output=True,
    text=True,
    check=False,
    timeout=10,
  )
  if result.returncode:
    message = result.stderr.strip()
    if "no server running" in message:
      return [], message
    if "No such file" in message:
      return [], ""
    return [], message
  return [row.split("\t") for row in result.stdout.splitlines()], ""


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


def _session(pane, row, root, work_id):
  """Build the session dict from a verified list-panes row, or raise ValueError.
  FR 12: any harness tag that matches the name rule verifies, in the registry
  or not, so a session whose harness was removed from the config stays owned."""
  from gmap import harnesses

  tags = dict(zip(("root", "work", "harness", "workspace", "ready"), row[2:7]))
  if (
    tags["root"] != json.dumps(str(root))
    or (work_id is not None and tags["work"] != json.dumps(work_id))
    or not harnesses.NAME_RULE.match(tags["harness"])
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
    name=row[9],
    state=_state(row[7], row[8], tags["ready"]),
    pid=row[8],
    workspace=folder,
    harness=tags["harness"],
    hook=row[10],
    agent=row[11] or None,
  )


def work_ids(root):
  """The work IDs with an owned pane in this root, from the batched
  list-panes read (a failed read reads as no sessions); internal identities
  and drafts, which no tracker knows, are left out."""
  return {work for work in _works(list_panes(root), root) if not is_draft(work)}


def _works(rows, root):
  works = set()
  for row in rows:
    # The tag indices (0..10) are stable; a row from a read that pre-dates
    # the agent field (11 fields) still names its root and work.
    if len(row) >= 11 and row[2] == json.dumps(str(root)):
      try:
        work = json.loads(row[3])
      except ValueError:
        continue
      if isinstance(work, str) and work and work != "controller" and not work.startswith("\0"):
        works.add(work)
  return works


def _matches(rows, root, work_id):
  """Owned rows for one work ID: the exact session name, or the (root, work) tags."""
  name = identity(root, work_id)
  return [
    row
    for row in rows
    if len(row) == 12
    and (row[1] == name or row[2:4] == [json.dumps(str(root)), json.dumps(work_id)])
  ]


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
  return _session(pane, row, root, work_id)


def inspect(root, work_id):
  """The owned session for one work ID (base folding rules: an unverifiable
  match raises, a failed read reads as no session); open and launch build on
  this."""
  rows = list_panes(root)
  matches = _matches(rows, root, work_id)
  if not matches:
    return None
  if len(matches) != 1:
    raise ValueError("tmux: uncertain ownership; expected one exact pane")
  return _verify_row(root, work_id, matches[0], _occupied(rows))


def _row_view(rows, root, work_id, shared):
  """One work ID's (session, state, reason) from read rows, under the same
  ownership and uncertainty rules as the per-row probe."""
  matches = _matches(rows, root, work_id)
  if not matches:
    return None, NOT_STARTED, ""
  if len(matches) != 1:
    return None, UNKNOWN, "tmux: uncertain ownership; expected one exact pane"
  try:
    session = _verify_row(root, work_id, matches[0], shared)
  except ValueError as exc:
    return None, UNKNOWN, str(exc)
  return session, session["state"], ""


# Busy markers shown while a Claude or Codex turn runs: the live spinner
# ("Generating… (16m 2s · …)"), a running tool ("Running… (2m 23s · …)") or
# "esc to interrupt".  Both harnesses keep their input prompt drawn while
# working, so a visible busy marker vetoes Idle: a false Idle is worse than a
# missed one.
_BUSY = re.compile("… ?\\(|esc to interrupt")
_FOOTER = re.compile("  \\S")  # An indented status line drawn under the prompt.


def _footer_only(lines):
  """True when the lines below a prompt are at most three indented status lines."""
  return len(lines) <= 3 and all(_FOOTER.match(line_text) for line_text in lines)


def _claude_waiting(text):
  """Claude Code's waiting-for-input signature over the bottom lines.

  Current layout (live panes 2026-10-19): the "❯" input row sits between
  two "───" rules (the upper one may carry a session label)
  with only the indented model/mode footer below.  The boxed layout instead
  ends the screen at the box's bottom border.  Either is Idle only when no
  busy marker is on screen."""
  lines = [line_text.rstrip() for line_text in text.splitlines() if line_text.strip()]
  if not lines or _BUSY.search(text):
    return False
  if re.fullmatch("╰─+╯", lines[-1].strip()):
    return True
  for index in range(len(lines) - 2, 0, -1):
    if (
      lines[index].startswith("❯")
      and lines[index - 1].lstrip().startswith("─" * 3)
      and re.fullmatch("─+", lines[index + 1].strip())
    ):
      return _footer_only(lines[index + 2 :])
  return False


def _codex_waiting(text):
  """Codex's waiting-for-input signature: the empty composer's
  "› Ask Codex to do anything" placeholder (live panes 2026-10-18/19)
  with only the indented model/shortcuts footer below, and no busy marker."""
  lines = [line_text.rstrip() for line_text in text.splitlines() if line_text.strip()]
  if _BUSY.search(text):
    return False
  for index in range(len(lines) - 1, -1, -1):
    if lines[index].startswith("› Ask Codex to do anything"):
      return _footer_only(lines[index + 1 :])
  return False


# gmap-80: a dialog that waits on Diego classifies as "blocked".  Like the
# "prompt" entries, each "blocked" entry is a compiled pattern (or callable)
# matched over the WHOLE captured screen — gmap has no screen regions.  Every
# rule is a compound gate (two or more independent dialog invariants from the
# herdr detection manifests, claude.toml/codex.toml v2026.10.11.1), so prose
# that merely quotes a phrase never classifies blocked: positive evidence only.
# gmap-80: compound-gate dialogs that wait on Diego, distilled from the herdr
# detection manifests (claude.toml / codex.toml, v2026.10.11.1).  Each check
# requires two or more independent dialog invariants — a question/footer
# phrase AND the option/navigation structure — so prose that merely quotes a
# phrase never classifies blocked (positive evidence only).  Matched over the
# whole captured screen (gmap has no screen regions), case-insensitive.
_CLAUDE_BLOCKED_OPTION = re.compile(
  r"(?im)^\s*❯?\s*\d?\.\s*(yes|no)\b"
)
_CLAUDE_BLOCKED_APPROVAL = re.compile(
  r"(?is)do\s+you\s+want\s+to\s+proceed\?"
)
_CLAUDE_BLOCKED_BASH = re.compile(
  r"(?is)bash\s+command|bash\(|contains expansion|tab to amend|ctrl\+e to explain"
)
_CLAUDE_BLOCKED_ESC = re.compile(
  r"(?is)esc to cancel"
)
_CLAUDE_BLOCKED_CONFIRM = re.compile(
  r"(?is)enter to (confirm|select)[\s\S]{0,400}?esc to cancel"
)
_CLAUDE_BLOCKED_MCP = re.compile(
  r"(?is)mcp server\s+[\"“][^\"”]+[\"”]\s+requests your input"
)
_CLAUDE_BLOCKED_ACCEPT = re.compile(
  r"(?im)^\s*❯?\s*(accept|decline)\b"
)
_CLAUDE_BLOCKED_WORKFLOW = re.compile(
  r"(?is)run a dynamic workflow\?"
)


def _claude_blocked(text):
  """gmap-80: True when the captured screen shows a Claude dialog that waits
  on Diego.  Every branch requires two independent invariants."""
  if _CLAUDE_BLOCKED_CONFIRM.search(text):
    return True
  if _CLAUDE_BLOCKED_MCP.search(text) and _CLAUDE_BLOCKED_ACCEPT.search(text):
    return True
  if _CLAUDE_BLOCKED_WORKFLOW.search(text) and _CLAUDE_BLOCKED_ACCEPT.search(text):
    return True
  if not _CLAUDE_BLOCKED_APPROVAL.search(text):
    return False
  return bool(_CLAUDE_BLOCKED_BASH.search(text)) or (
    bool(_CLAUDE_BLOCKED_ESC.search(text)) and bool(_CLAUDE_BLOCKED_OPTION.search(text))
  )


_CODEX_BLOCKED_TRUST = re.compile(
  r"(?is)do\s+you\s+trust\s+the\s+contents\s+of\s+this\s+directory\?"
)
_CODEX_BLOCKED_TRUST_OPT = re.compile(
  r"(?im)^\s*❯?\s*(trust|continue)"
)
_CODEX_BLOCKED_CONTEXT = re.compile(
  r"(?is)> you are in|folder access"
)
_CODEX_BLOCKED_TRUST_CONTINUE = re.compile(
  r"(?is)trust and continue"
)
_CODEX_BLOCKED_ALLOW = re.compile(
  r"(?is)allow command\?"
)
_CODEX_BLOCKED_YN = re.compile(
  r"(?im)^\s*(yes \(y\)|no \(n\)|\[y/n\])"
)
_CODEX_BLOCKED_FOOTER = re.compile(
  r"(?is)press enter to confirm or esc to cancel|enter to submit (answer|all)"
)
_CODEX_BLOCKED_DIR = re.compile(
  r"(?is)in this directory"
)


def _codex_blocked(text):
  """gmap-80: True when the captured screen shows a Codex dialog that waits
  on Diego.  Every branch requires two independent invariants."""
  if _CODEX_BLOCKED_TRUST.search(text):
    return bool(_CODEX_BLOCKED_CONTEXT.search(text)) or bool(_CODEX_BLOCKED_TRUST_OPT.search(text))
  if _CODEX_BLOCKED_CONTEXT.search(text) and _CODEX_BLOCKED_TRUST_CONTINUE.search(text):
    return True
  if _CODEX_BLOCKED_ALLOW.search(text) and _CODEX_BLOCKED_YN.search(text):
    return True
  if _CODEX_BLOCKED_FOOTER.search(text):
    return bool(_CODEX_BLOCKED_ALLOW.search(text)) or bool(_CODEX_BLOCKED_YN.search(text)) or bool(_CODEX_BLOCKED_DIR.search(text))
  return False


# FR 27 (Increment 2): per-harness signatures, tuned against live panes.  Data,
# not control flow.  "prompt" is the waiting-for-input signature: a compiled
# pattern is searched over the whole screen and its bottom non-blank line; a
# callable gets the whole screen and inspects its bottom lines (Claude and
# Codex draw a footer under their prompt).  "question" (FR 29) matches the
# input-prompt line; the last output block above it decides Question.
# "blocked" (gmap-80) matches the whole screen for a dialog that waits on
# Diego; it outranks prompt/busy/question classification.
ACTIVITY_SIGNATURES = {
  "claude": {
    "prompt": _claude_waiting,
    "question": re.compile("^(❯|│ >)"),
    "blocked": _claude_blocked,
  },
  "codex": {
    "prompt": _codex_waiting,
    "question": re.compile("^› Ask Codex to do anything"),
    "blocked": _codex_blocked,
  },
  # Spectre waits at a bare ">" prompt ending the screen (live panes
  # 2026-10-18/19); \Z keeps a prompt scrolled above output from matching.
  "spectre": {
    "prompt": re.compile(r"(?m)^[ \t]*>\s*\Z"),
    "question": re.compile(r"^[ \t]*>\s*$"),
  },
}
# FR 29 precision-first: a Question block is at most this many lines and
# characters, holds no code and ends in "?".  Anything else stays Idle.
QUESTION_MAX_LINES = 3
QUESTION_MAX_CHARS = 240
_RULE = re.compile(r"^\s*[─╭]")  # A rule or box border drawn above the prompt.
_CODE = re.compile(r"```|^(?:\t| {4})")


def _bottom_line(screen_text):
  """The captured screen's bottom non-blank line, or "" for a blank capture."""
  for line_text in reversed((screen_text or "").splitlines()):
    if line_text.strip():
      return line_text
  return ""


# The @gmap-activity values a hook may set; "waiting": the turn ended with only
# shells or monitors in the background, so the session wakes by itself.
HOOK_VALUES = ("running", "idle", "question", "waiting")
# gmap-147: the hook values a Blocked dialog on the screen outranks.  A hook
# never reports "blocked" — hook events miss an MCP elicitation or form
# entirely — so one capture of a pane whose turn is in flight or awaiting an
# answer checks for the dialog the hook could not name.  "idle" and "waiting"
# keep the no-capture rule (FR 6): Claude draws no dialog while idle.
HOOK_BLOCKED_CHECK = ("question", "running")


def matches_blocked(harness, screen_text):
  """gmap-80/gmap-147: whether the captured screen shows the harness's blocked
  dialog.  A compiled pattern is searched, a callable is called; a harness
  with no blocked signature, a blank capture and a signature that crashes on
  this text are all the no-match default."""
  blocked = ACTIVITY_SIGNATURES.get(harness, {}).get("blocked")
  if blocked is None or not (screen_text or "").strip():
    return False
  try:
    if callable(blocked):
      return bool(blocked(screen_text))
    return bool(blocked.search(screen_text))
  except Exception:
    return False  # A signature that crashes on this text is the no-match default.


def classify_activity(harness, screen_text, registry=None):
  """FR 28-29/17-18: pure over the captured screen — "idle" when its bottom
  non-blank line matches the harness's waiting-for-input signature, "question"
  when that stopped screen's last output block is a short question, else
  "running".  A blank capture, an unmatched screen and an unknown harness all
  stay "running": detection only adds an Idle glyph on positive evidence.

  gmap-80: a "blocked" match — an approval or choice dialog sitting over the
  prompt box — is checked first and outranks busy text, Idle and Question: a
  dialog over output still waits on Diego.  Without a blocked signature for
  the harness, or on a blank capture, nothing changes.

  When `registry` (from `harnesses.load()`) is provided, the harness entry's
  `idle`, `busy` and `question` fields drive detection (FR 17-18).  The `busy`
  regex vetoes Idle when it matches anywhere on screen.  With no `idle`, the
  harness stays Running.  Without a registry, the built-in ACTIVITY_SIGNATURES
  are used (backward-compatible for direct callers and tests)."""
  if registry is not None:
    entry = registry.get(harness)
    if entry is None:
      return "running"
    signature = entry.get("idle")
    busy = entry.get("busy")
    question_pat = entry.get("question")
  else:
    signature = ACTIVITY_SIGNATURES.get(harness, {}).get("prompt")
    busy = None
    question_pat = None
  if matches_blocked(harness, screen_text):
    return "blocked"
  if not signature or not (screen_text or "").strip():
    return "running"
  if busy is not None:
    try:
      if busy.search(screen_text):
        return "running"
    except Exception:
      pass
  try:
    if callable(signature):
      matched = bool(signature(screen_text))
    else:
      matched = bool(signature.search(screen_text)) or bool(
        signature.search(_bottom_line(screen_text))
      )
  except Exception:
    matched = False  # A signature that crashes on this text is the no-match default.
  if not matched:
    return "running"
  return "question" if _asks_question(harness, screen_text, question_pat) else "idle"


def _asks_question(harness, screen_text, question_pattern=None):
  """FR 29: the last output block above the input prompt is short, holds no
  code and ends in "?".  A missing prompt line or a block running off the top
  of the screen (length unknown) is not a question.  When `question_pattern`
  is provided (from the registry), it replaces the built-in signature."""
  prompt = question_pattern if question_pattern is not None else ACTIVITY_SIGNATURES.get(harness, {}).get("question")
  lines = screen_text.splitlines()
  start = next(
    (i for i in range(len(lines) - 1, -1, -1) if prompt and prompt.search(lines[i])),
    None,
  )
  if start is None:
    return False
  index = start - 1
  while index >= 0 and (not lines[index].strip() or _RULE.match(lines[index])):
    index -= 1
  block = []
  while index >= 0 and lines[index].strip():
    block.insert(0, lines[index].rstrip())
    index -= 1
  return index >= 0 and question_block(block)


def question_block(block):
  """FR 29's precision-first test on one output block (its lines): at most
  QUESTION_MAX_LINES lines and QUESTION_MAX_CHARS characters, no code, and the
  last line ends in "?".  Shared by screen detection and the Stop hook."""
  return (
    0 < len(block) <= QUESTION_MAX_LINES
    and sum(len(line_text) for line_text in block) <= QUESTION_MAX_CHARS
    and not any(_CODE.search(line_text) for line_text in block)
    and block[-1].endswith("?")
  )


def _enrich(session, registry=None):
  """FR 26: an Alive session dict gains session["activity"] from exactly one
  visible-screen capture.  The capture goes through the module namespace, so
  a substituted gmap.sessions.visible_output seam (the frozen test seam) is
  the seam the status surfaces follow."""
  try:
    screen = visible_output(session)
  except Exception:
    # FR 28: any capture failure classifies as Running, never Idle.
    session["activity"] = "running"
  else:
    session["activity"] = classify_activity(session["harness"], screen, registry)
  return session


def _hook_activity(session):
  """gmap-147: the activity of a pane whose hook value is HOOK_BLOCKED_CHECK.
  A hook never displays a session as less urgent than a Blocked dialog already
  on its screen, so the reported value gets exactly one visible-screen capture
  checked against the harness's blocked signature: a match shows "blocked",
  anything else — no match, no signature for the harness, a failed capture —
  keeps the reported value verbatim (never a guessed state; deliberately not
  _enrich's capture-failure-to-Running default, which belongs to the unhooked
  path).  The capture goes through the module namespace, so the substituted
  gmap.sessions.visible_output seam holds here too."""
  try:
    screen = visible_output(session)
  except Exception:
    return session["hook"]
  return "blocked" if matches_blocked(session["harness"], screen) else session["hook"]


def _load_registry():
  """Load the harness registry for activity classification.  Returns the
  registry dict or None when the config cannot be read (activity detection
  falls back to the built-in ACTIVITY_SIGNATURES).  Called once per refresh
  by status/status_all (NFR Cost: at most one file read per refresh cycle)."""
  from gmap import harnesses
  try:
    _, registry, _ = harnesses.load()
  except (ValueError, OSError):
    return None
  return registry


def status(root, work_id):
  """Return (session, state, reason): session dict or None; state is "Not started", the session's state, or "Unknown"; reason is "" unless unverifiable.  Ownership uncertainty folds into Unknown as always (the per-row probe keeps its inspect seam); a failed batched read is reported instead of folded, so the operator paths exit nonzero with a message and no traceback (FR 13 failure outcomes)."""
  rows, error = _read_panes(root)
  if error:
    raise _read_failure(error)
  try:
    session = inspect(root, work_id)
  except ValueError as exc:
    return None, UNKNOWN, str(exc)
  if session is None:
    return None, NOT_STARTED, ""
  if session["state"] == "Alive":
    # FR 5 (gmap-147): a valid hook value wins, except that a Blocked dialog on
    # the screen outranks the "question"/"running" it reports; "idle" and
    # "waiting" panes stay uncaptured.
    if session["hook"] in HOOK_VALUES:
      session["activity"] = (
        _hook_activity(session)
        if session["hook"] in HOOK_BLOCKED_CHECK
        else session["hook"]
      )
    else:
      _enrich(session, _load_registry())
  return session, session["state"], ""


def status_all(root, work_ids):
  """Batched FR 13: one list-panes read for every work ID; each value has the
  same (session, state, reason) contract as status.  The read is authoritative
  for all work IDs at once: a work ID with no matching pane is "Not started"
  exactly as the per-row probe reports it; no per-row re-probe follows.  An
  unreachable tmux server raises ValueError once per batched read, the same
  outcome the per-row probe reports.  The root's drafts are added to the
  results: their sessions are the only place they exist."""
  results = {}
  rows, error = _read_panes(root)
  if error:
    # Same distinct outcome as the per-row probe's read failure: reported
    # once per batched read.
    raise _read_failure(error)
  shared = _occupied(rows)
  drafts = sorted(filter(is_draft, _works(rows, root)))
  for work_id in dict.fromkeys([*work_ids, *drafts]):
    results[work_id] = _row_view(rows, root, work_id, shared)
  # FR 26: activity comes after the ownership pass, one visible-screen
  # capture per distinct Alive owned pane per run (a pane matched by several
  # work IDs is captured once and its verdict shared); non-Alive and
  # foreign panes are never captured.  FR 5 (gmap-147): a valid hook value
  # replaces the classification for its pane, except that a Blocked dialog on
  # the screen outranks a "question"/"running" hook value — that one pane gets
  # exactly one capture for the check, and idle/waiting panes stay uncaptured.
  registry = _load_registry()
  verdicts = {}
  for view in results.values():
    if view[1] == "Alive":
      pane = view[0]["pane"]
      if pane in verdicts:
        continue
      hook = view[0]["hook"]
      if hook in HOOK_VALUES:
        verdicts[pane] = view[0]["activity"] = (
          _hook_activity(view[0]) if hook in HOOK_BLOCKED_CHECK else hook
        )
      else:
        verdicts[pane] = _enrich(view[0], registry)["activity"]
  for view in results.values():
    if view[1] == "Alive" and "activity" not in view[0]:
      view[0]["activity"] = verdicts[view[0]["pane"]]
  return results


UNCERTAIN_LAUNCH = "tmux: uncertain launch; inspect owned pane before retry"


def start(root, record, folder, harness, agent=None, warmup=True, prompt=None,
          fresh_only=False):
  with controller(root):
    return launch(root, record, folder, harness, agent, warmup, prompt,
                  fresh_only=fresh_only)


def launch(root, record, folder, harness, agent=None, warmup=True, prompt=None,
           fresh_only=False):
  """Start or reuse the owned terminal; the caller holds controller(root).
  Only a fresh start with `warmup` on carries the briefing (FR 28), followed
  by a launch link's `prompt` when one is given (launch links FR 10,
  briefing()); a reused session is returned untouched.  For `inject =
  "paste"` the returned session holds the pending paste under "paste":
  paste_briefing's keyword arguments (FR 30), which the caller runs once the
  controller lock is released.  With QUIET set, the briefing warnings ride
  under "warnings" (FR 30, 32).  A prompt launch of a harness that does not
  inject carries the no-inject warning under "launch_warning" (FR 10).

  When *fresh_only* is True (the detached-launch path), an existing session
  raises the FR 11 refusal instead of returning it, so a session that appeared
  between the CLI's pre-lock check and the lock acquisition still fails."""
  argv = native_command(harness, record, agent)
  existing = inspect(root, record["id"])
  if existing:
    if existing["state"] == UNKNOWN:
      raise ValueError(UNCERTAIN_LAUNCH)
    if fresh_only:
      raise ValueError(
          f"{record['id']} already has a session ({existing['state']},"
          f" {existing['harness']}); open with: gmap open {record['id']}"
      )
    return existing
  if record["status"] == "closed":
    raise ValueError("launch: closed record")
  if folder is None:
    raise ValueError("launch: Unfiled record")
  system = platform()
  if system not in ("linux", "darwin"):
    raise ValueError(f"launch: unsupported platform {system}")
  cwd = workspace(root, folder["path"])
  native = shutil.which(argv[0])  # FR 8: PATH is checked only at launch.
  if not native:
    raise ValueError("launch: native harness unavailable")
  warnings = []
  launch_warnings = []  # FR 10 (gmap-130): the no-inject warning for "launch_warning".
  pending = briefing(harness, record, warnings.append if QUIET else None,
                     prompt, launch_warnings) if warmup else None
  if pending and pending[1] and pending[0]["inject"] == "argv":
    argv = native_command(harness, record, agent, pending[1])
  name = identity(root, record["id"])
  if system == "darwin":
    # Processes still marked for this identity are swept before the tmux
    # session is reserved, so a survivor leaves no tmux session behind.
    survivors = sweep(owned(name, None))[1]
    if survivors:
      raise ValueError(f"launch: owned processes still running: {_pids(survivors)}")
    wrapper = ["/usr/bin/env", "GMAP_SESSION=" + name]
  else:
    if shutil.which("systemd-run") is None:
      raise ValueError("launch: systemd-run unavailable")
    memory_max, memory_swap_max = scope_limits()
    unit = scope_unit(name)
    # A leftover scope from a harness that exited on its own is stopped before
    # the tmux session is reserved, so a failure leaves no tmux session behind.
    probe = systemctl(
      "show", "-p", "ActiveState", "--value", unit
    )
    if not probe.returncode and probe.stdout.strip() in ("active", "failed"):
      stop_scope(unit)
    wrapper = [
      "/usr/bin/env",
      *(f"{key}={value}" for key, value in user_bus_env().items()),
      "systemd-run",
      "--user",
      "--scope",
      "--quiet",
      "--unit=" + unit,
      "-p",
      "MemoryMax=" + memory_max,
      "-p",
      "MemorySwapMax=" + memory_swap_max,
      "--",
      "/usr/bin/env",
      "SR2_SCOPE_UNIT=" + unit,
    ]
  # Reserve before launching. Failure leaves evidence; never blindly retry.
  # The session and its ownership tags go in one tmux invocation: a
  # concurrent unlocked reader (inspect) can run between calls, and a
  # session it sees without the tags reads as foreign (gmap-153).
  reserved = "=" + name + ":"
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
    *wrapper,
    native,
    *argv[1:],
    *[
      part
      for key, value in dict(
        root=json.dumps(str(root)),
        work=json.dumps(record["id"]),
        harness=harness,
        workspace=json.dumps(str(cwd)),
        ready="unknown",
        # An agent-less launch leaves @gmap-agent unset (an unset option
        # must stay unset, not be written empty).
        **({"agent": agent} if agent is not None else {}),
      ).items()
      for part in (";", "set-option", "-p", "-t", reserved, "@gmap-" + key, value)
    ],
    ";",
    "set-option",
    "-w",
    "-t",
    reserved,
    "remain-on-exit",
    "on",
  )
  tmux("set-option", "-p", "-t", pane, "@gmap-ready", "yes")
  session = inspect(root, record["id"])
  if session and pending and pending[1] and pending[0]["inject"] == "paste":
    session["paste"] = dict(text=pending[1], harness=pending[0], paste_wait=pending[2])
  if session and warnings:
    session["warnings"] = warnings
  if session and launch_warnings:
    # FR 10 (gmap-130): the no-inject warning of a prompt-carrying launch,
    # for the result line (never for the sidebar's briefing-warning status).
    session["launch_warning"] = launch_warnings[0]
  return session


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


def visible_output(session):
  """FR 26: one bounded capture of the pane's visible screen only (no -S
  scrollback); raises ValueError on failure like tmux(...)."""
  return tmux("capture-pane", "-p", "-t", session["pane"])
