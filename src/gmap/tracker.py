"""Explicitly rooted live Beads reads, selections and session creation."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import threading
import tomllib

from gmap import sessions

NONE_SELECTED = "No work selected: label records gmap:show; .gmap.yaml manifests group them (README Setup)"
SHOWN = "open,in_progress,blocked,deferred,pinned,hooked"  # Every non-closed bd status.
OPEN_VIEW = "open,in_progress,blocked,deferred,pinned"  # Open-view/search and picker reads: every non-closed status except hooked (gmap-163).
_reads = set()  # In-flight read children, so stopped_reads can terminate them (FR 24).
_lock = threading.Lock()
_stopped = False


def beads_dir(root):
    """The bd client directory for root: BEADS_DIR when set and non-empty, as
    for bd itself (dec-815), otherwise the root's own .beads."""
    override = os.environ.get("BEADS_DIR")
    return Path(override).absolute() if override else Path(root).resolve() / ".beads"


def invoke(root, *args, readonly=True):
    """Run bd against the selected client directory with every BEADS_*/BD_*
    override stripped, so --db is the only database bd sees."""
    root = Path(root).resolve()
    database = beads_dir(root)
    if database.is_symlink() or not database.is_dir():
        raise ValueError(f"tracker: requires a direct real directory: {database}")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("BEADS_", "BD_"))}
    argv = ["bd", *(["--readonly"] if readonly else []), "--sandbox", "--db",
            str(database), "--json", *args]
    try:
        if readonly:
            return json.loads(_read(argv, root, env))
        result = subprocess.run(argv, cwd=root, env=env,
                                capture_output=True, text=True, check=True, timeout=30)
        return json.loads(result.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        raise ValueError(f"tracker: live {'read' if readonly else 'write'} failed: {detail.strip()}") from exc


def _read(argv, root, env):
    """Run one read child that stopped_reads can terminate; same timeout and
    failure contract as subprocess.run(check=True, timeout=30)."""
    with _lock:
        if _stopped:
            raise OSError("reads stopped")
        child = subprocess.Popen(argv, cwd=root, env=env, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, process_group=0)
        _reads.add(child)
    try:
        stdout, stderr = child.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        _kill(child)
        child.communicate()
        raise
    finally:
        with _lock:
            _reads.discard(child)
    if child.returncode:
        raise subprocess.CalledProcessError(child.returncode, argv, stdout, stderr)
    return stdout


def _kill(child):
    try:
        os.killpg(child.pid, signal.SIGKILL)  # Its own group: bd and any helper it ran.
    except ProcessLookupError:
        pass


@contextmanager
def stopped_reads():
    """FR 24: terminate in-flight bd reads; reads started inside fail at once.
    Writes are never terminated."""
    global _stopped
    with _lock:
        _stopped = True
        for child in _reads:
            _kill(child)
    try:
        yield
    finally:
        with _lock:
            _stopped = False


def verify(root):
    root = Path(root).resolve()
    context = invoke(root, "context")
    if (not isinstance(context, dict) or context.get("beads_dir") != str(beads_dir(root))
            or context.get("is_redirected") is not False):
        raise ValueError("tracker: effective database is not the direct root tracker")


def read(root, *args):
    verify(root)
    return invoke(root, *args)


def validate(records):
    if not isinstance(records, list):
        raise ValueError("tracker: invalid record list")
    for record in records:
        if (not isinstance(record, dict)
                or any(not isinstance(record.get(key), str) or not record[key]
                       for key in ("id", "title", "status"))
                or not isinstance(record.get("labels", []), list)
                or any(not isinstance(label, str) for label in record.get("labels", []))):
            raise ValueError("tracker: malformed record")
    return records


def candidates(root, label):
    """Read active non-decision records of a topic, newest updated first."""
    return validate(read(root, "list", "--flat", "--limit", "0", "--label", label,
                         "--exclude-type", "decision",
                         "--status", OPEN_VIEW, "--sort", "updated"))


def open_records(root):
    """Every active non-decision record of the ledger, selected or not: the
    open view and the / search read them (each record carries its parent)."""
    return validate(read(root, "list", "--flat", "--limit", "0", "--exclude-type", "decision",
                         "--status", OPEN_VIEW, "--sort", "updated"))


def children(root):
    """Parent ID -> its non-closed children's records: the sidebar's expand
    markers and expanded rows (closed children are no longer listed)."""
    by_parent = {}
    for record in validate(read(root, "list", "--flat", "--limit", "0",
                                "--exclude-type", "decision", "--status", SHOWN)):
        if record.get("parent"):
            by_parent.setdefault(record["parent"], []).append(record)
    return by_parent


def first_level(records):
    """IDs of the records one level below a root: children of a record that
    has no parent among them, and lone records (no parent, no children).  The
    roots themselves (area epics) and deeper descendants are left out."""
    parent = {r["id"]: r.get("parent") for r in records}
    parents = set(parent.values())
    return {work for work, up in parent.items()
            if (up in parent and parent[up] not in parent)
            or (up not in parent and work not in parents)}


def select(root, work_id):
    """Add gmap:show without changing any other record fields."""
    verify(root)
    return invoke(root, "update", work_id, "--add-label", "gmap:show", readonly=False)


def hide(root, work_id):
    """Remove gmap:show without changing any other record fields."""
    verify(root)
    return invoke(root, "update", work_id, "--remove-label", "gmap:show", readonly=False)


def create_assignee():
    """[tracker] assignee from the gmap config, read fresh; None when the file,
    table or key is absent.  Raises ValueError naming the file when the file
    cannot be parsed or the value is invalid (FR 35)."""
    path = sessions.config_path()
    try:
        config = tomllib.loads(path.read_text())
    except OSError:
        return None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"tracker config: cannot parse {path}") from exc
    table = config.get("tracker", {})
    if not isinstance(table, dict):
        raise ValueError(f"tracker config: invalid assignee in {path}")
    value = table.get("assignee")
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"tracker config: invalid assignee in {path}")
    return value


def create_labels(label, extra=()):
    """The full label set a picker create gives its record (gmap-50: the one
    definition; sidebar builds its pending records with it too).  The topic's
    scope label — during the tracker migration also carrying the matching
    project: compatibility label (gmap-27) — then the sidebar visibility and
    session pair, then the caller's labels."""
    scope = [label]
    rest = label[len("topic:"):]
    if label.startswith("topic:") and rest.strip():
        compat = "project:" + rest
        if compat not in extra:
            scope.append(compat)
    return [*scope, "gmap:show", "gmap:session", *extra]


def next_id(root, prefix):
    """The next free <prefix>-<N> for the topic (BEADS-CONVENTIONS Rule 1b):
    the highest N of every <prefix>-<digits> record the tracker can see plus
    one, closed records included, so an explicit ID never collides.  Raises
    ValueError naming the cause when it cannot be determined; the caller must
    never fall back to an auto-generated ID."""
    prefix = str(prefix).strip()
    if not prefix:
        raise ValueError("tracker: no manifest id_prefix for the topic")
    pattern = re.compile(re.escape(prefix) + r"-(\d+)$")
    numbers = [int(match.group(1)) for record in validate(invoke(root, "list", "--all", "--flat",
                                                                 "--limit", "0"))
               for match in [pattern.fullmatch(record["id"])] if match]
    return f"{prefix}-{max(numbers, default=0) + 1}"


def create(root, title, label, kind="task", labels=(), assignee=None, id_prefix=None):
    """Create a durable record (a task unless kind says) for the topic,
    selected for a native session, assigned to assignee, else per [tracker]
    assignee (FR 34), else unassigned.  labels are added to the topic's.
    During the tracker migration a topic: scope label also carries the
    matching project: compatibility label (gmap-27).  id_prefix (Rule 1b):
    when given, the record takes the next free <prefix>-<N> explicitly, so it
    never carries an auto-generated ID; the gmap creation paths always pass
    the topic's manifest prefix and fail when it cannot be determined."""
    verify(root)
    assignee = assignee or create_assignee()
    args = ["create", title]
    if id_prefix is not None:
        args += ["--id", next_id(root, id_prefix)]
    args += ["-t", kind, "-l", ",".join(create_labels(label, labels))]
    if assignee is not None:
        args += ["-a", assignee]
    result = invoke(root, *args, readonly=False)
    records = validate([result] if isinstance(result, dict) else result)
    if len(records) != 1:
        raise ValueError("tracker: expected one created record")
    return records[0]


def selected(root, live=None):
    if live is None:
        live = sessions.work_ids(root)
    # Every bd call has a fixed cost over a slow link, so the wisp read and
    # the closed live-session read overlap the list read instead of queueing
    # behind it; covering every live ID keeps it independent of that read
    # (dedupe-by-id already handles overlap) (gmap-164).
    with ThreadPoolExecutor(2) as pool:
        wisps_read = pool.submit(read, root, "mol", "wisp", "list", "--all")
        extra_read = (pool.submit(read, root, "list", "--all", "--flat", "--limit", "0",
                                  "--id", ",".join(sorted(live)), "--label", "gmap:show",
                                  "--exclude-type", "decision")
                      if live else None)
        records = read(root, "list", "--flat", "--limit", "0", "--label", "gmap:show",
                       "--exclude-type", "decision", "--status", SHOWN)
        wisps = wisps_read.result()
        extra = extra_read.result() if extra_read else []
    if not isinstance(records, list) or not isinstance(extra, list):
        raise ValueError("tracker: invalid record list")
    records += extra
    if not isinstance(wisps, dict) or not isinstance(wisps.get("wisps"), list):
        raise ValueError("tracker: invalid live wisp response")
    for wisp in wisps["wisps"]:
        if not isinstance(wisp, dict) or not isinstance(wisp.get("id"), str):
            raise ValueError("tracker: invalid wisp identity")
        detail = read(root, "show", "--", wisp["id"])
        if (not isinstance(detail, list) or len(detail) != 1
                or not isinstance(detail[0], dict) or detail[0].get("id") != wisp["id"]):
            raise ValueError("tracker: invalid live wisp detail")
        records.extend(detail)
    result = {}
    for record in validate(records):
        if "gmap:show" in record.get("labels", []):
            result[record["id"]] = record
    return list(result.values())
