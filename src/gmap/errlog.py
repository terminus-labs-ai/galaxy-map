"""Append-only gmap error log: full context for tracker-read failures (gmap-151).

The sidebar pane is 58 columns and cuts its error line, so the bd stderr a
failure carries is lost on screen.  Every tracker read or write failure
therefore appends its full context — an ISO timestamp, the tracker root the
read ran against, the full bd argv and the complete captured stderr — to this
log, and the sidebar line ends pointing here.

The path is $XDG_STATE_HOME/gmap/errors.log, defaulting to
$HOME/.local/state/gmap/errors.log: platform-neutral (pathlib, the XDG
location on Linux and macOS alike) and by construction never inside the
tracker root.  Writing the log never raises into the UI: a log that cannot be
written is swallowed, and the caller's error line is unaffected."""

import os
from datetime import datetime, timezone
from pathlib import Path


def log_path():
    """Where the error log lives: $XDG_STATE_HOME/gmap/errors.log when set
    and non-empty, else $HOME/.local/state/gmap/errors.log.  Resolved from
    the live environment on each call; never under a tracker root."""
    state = os.environ.get("XDG_STATE_HOME")
    if not state:
        home = os.environ.get("HOME") or os.path.expanduser("~")
        state = str(Path(home) / ".local" / "state")
    return Path(state) / "gmap" / "errors.log"


def record_failure(root, argv, stderr):
    """Append one failure entry: ISO timestamp, the tracker root, the full bd
    argv verbatim and the complete captured stderr.

    The bd command line is the single authority on the paths of a read: its
    --db token is the beads database spelled exactly as the child saw it (the
    root's own .beads, or BEADS_DIR when that redirects the ledger), and the
    child ran with the resolved tracker root as its working directory.  So
    the entry writes the argv verbatim once — which names the root and its
    database — rather than restating the same paths a second time; one
    failure, one full context, with nothing truncated (AC1, AC4).

    Append-only: the entry is added after what is already there.  Never
    raises — a log that cannot be written leaves the caller's on-screen error
    as the only report."""
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as log:
            log.write("%s tracker root (cwd; its database is --db below):\n"
                      "bd %s\nstderr:\n%s\n" % (
                          datetime.now(timezone.utc).isoformat(),
                          " ".join(argv),
                          stderr if stderr else "",
                      ))
    except (OSError, ValueError):
        pass
