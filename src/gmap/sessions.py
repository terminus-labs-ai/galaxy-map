"""Exact tmux ownership, serialized native starts and native attachment."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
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
        return ["sr2-spectre", "--agent", agent, "--interface", "tui",
                "--session-id", record["id"]]
    return [harness]


def identity(root, work_id):
    return "gmap-" + hashlib.sha256((str(root) + "\0" + work_id).encode()).hexdigest()


def command(*args):
    socket = os.environ.get("GMAP_TMUX_SOCKET")
    return ["tmux", *(["-S", socket] if socket else []), *args]


def tmux(*args):
    try:
        return subprocess.run(command(*args), capture_output=True, text=True,
                              check=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"tmux: {exc}") from exc


@contextmanager
def lock(root, name, busy):
    """Hold a root-scoped transient flock; yield its fd. Busy raises ValueError(busy)."""
    directory = Path(tempfile.gettempdir()) / f"gmap-{os.getuid()}"
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if directory.is_symlink() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("controller: unsafe lock directory")
    fd = os.open(directory / identity(root, name),
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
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


def inspect(root, work_id):
    name = identity(root, work_id)
    result = subprocess.run(command("list-panes", "-a", "-F",
                            "#{pane_id}\t#{session_name}\t#{@gmap-root}\t#{@gmap-work}"),
                            capture_output=True, text=True, timeout=10)
    if result.returncode:
        message = result.stderr.strip()
        if "no server running" in message or "No such file" in message:
            return None
        raise ValueError(f"tmux: cannot verify ownership: {message}")
    rows = [row.split("\t") for row in result.stdout.splitlines()]
    matches = [row for row in rows if len(row) == 4 and
               (row[1] == name or row[2:] == [json.dumps(str(root)), json.dumps(work_id)])]
    if not matches:
        return None
    if len(matches) != 1:
        raise ValueError("tmux: uncertain ownership; expected one exact pane")
    pane = matches[0][0]
    name = tmux("display-message", "-p", "-t", pane, "#{session_id}")
    if len(tmux("list-panes", "-s", "-t", name, "-F", "#{pane_id}").splitlines()) != 1:
        raise ValueError("tmux: foreign panes share the owned session")
    tags = {key: tmux("show-options", "-p", "-v", "-t", pane, "@gmap-" + key)
            for key in ("root", "work", "harness", "workspace", "ready")}
    if (tags["root"] != json.dumps(str(root)) or tags["work"] != json.dumps(work_id)
            or tags["harness"] not in HARNESSES):
        raise ValueError("tmux: foreign or unverifiable session; launch disabled")
    try:
        folder = json.loads(tags["workspace"])
        if not isinstance(folder, str) or not Path(folder).is_absolute():
            raise ValueError()
    except ValueError as exc:
        raise ValueError("tmux: unverifiable workspace tag") from exc
    dead, pid = tmux("display-message", "-p", "-t", pane,
                     "#{pane_dead} #{pane_pid}").split()
    state = UNKNOWN
    if tags["ready"] == "yes":
        if dead == "1":
            state = "Exited"
        elif dead == "0":
            try:
                os.kill(int(pid), 0)
                state = "Alive"
            except (OSError, ValueError):
                pass
    return dict(pane=pane, name=name, state=state, pid=pid, workspace=folder,
                harness=tags["harness"])


def status(root, work_id):
    """Return (session, state, reason): session dict or None; state is "Not started", the session's state, or "Unknown"; reason is "" unless unverifiable."""
    try:
        session = inspect(root, work_id)
    except ValueError as exc:
        return None, UNKNOWN, str(exc)
    if session is None:
        return None, NOT_STARTED, ""
    return session, session["state"], ""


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
    name = identity(root, record["id"])
    # Reserve before launching. Failure leaves evidence; never blindly retry.
    pane = tmux("new-session", "-d", "-s", name, "-c", str(cwd),
                "-P", "-F", "#{pane_id}", "sleep", "86400")
    for key, value in dict(root=json.dumps(str(root)), work=json.dumps(record["id"]),
                           harness=harness, workspace=json.dumps(str(cwd)), ready="unknown").items():
        tmux("set-option", "-p", "-t", pane, "@gmap-" + key, value)
    tmux("set-option", "-w", "-t", pane, "remain-on-exit", "on")
    tmux("respawn-pane", "-k", "-t", pane, "-c", str(cwd), "/usr/bin/env", native, *argv[1:])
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
