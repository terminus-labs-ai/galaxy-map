"""Append-only gmap error log: full context for tracker-read failures (gmap-151).

The sidebar pane is 58 columns and cuts its error line, so the bd stderr a
failure carries is lost on screen.  Every tracker read or write failure
therefore appends its full context — an ISO timestamp, the resolved tracker
root, the full bd argv and the complete captured stderr — to this log, and
the sidebar line ends pointing here.

The path is $XDG_STATE_HOME/gmap/errors.log, defaulting to
$HOME/.local/state/gmap/errors.log: platform-neutral (pathlib, the XDG
location on Linux and macOS alike) and by construction never inside the
tracker root.  Writing the log never raises into the UI: a log that cannot
be written is swallowed, and the caller's error line is unaffected."""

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
    """Append one failure entry: ISO timestamp, resolved tracker root, the
    full argv and the complete captured stderr.  The argv's own paths are
    already under the tracker root, so the argv line carries them once,
    rather than repeating the root on its own line.  Append-only: the entry
    is added after what is already there.  Never raises — a log that cannot
    be written leaves the caller's on-screen error as the only report."""
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as log:
            log.write("%s tracker root and database:\n"
                      % datetime.now(timezone.utc).isoformat())
            log.write("bd %s\n" % " ".join(argv))
            log.write("stderr:\n%s\n" % (stderr if stderr else ""))
    except (OSError, ValueError):
        pass
