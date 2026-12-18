"""Update notice (spec: update-notice.md FR 1-11): the running build, the
gmap installed on PATH, the origin head of a git install and the newest
index (PyPI) release of an index install."""
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

INDEX_URL = "https://pypi.org/pypi/galaxy-map/json"


def _parse(text):
  """The parsed direct_url.json, or None when it is not a JSON object."""
  try:
    record = json.loads(text)
  except ValueError:
    return None
  return record if isinstance(record, dict) else None


def _mapping(value):
  return value if isinstance(value, dict) else {}


def running():
  """FR 1 (Amendment 1): {"prefix": str, "record": dict | None, "version":
  str | None} for this process: the real path of sys.prefix, galaxy-map's
  parsed direct_url.json (None when absent: an index install) and the
  distribution's version, read as one distribution.  An unreadable
  direct_url.json or no galaxy-map distribution gives record None and
  version None."""
  record = None
  version = None
  try:
    dist = importlib.metadata.distribution("galaxy-map")
  except importlib.metadata.PackageNotFoundError:
    dist = None
  if dist is not None:
    # The version is read on its own path, so a readable one (an index
    # install) survives an absent direct_url.json.
    version = dist.version or None
    try:
      text = dist.read_text("direct_url.json")
    except (OSError, ValueError):
      text = None
    if text is not None:
      parsed = _parse(text)
      record = parsed
      if parsed is None:
        # An unreadable record makes the build unidentifiable: version None
        # with it (FR 6).
        version = None
  return {"prefix": os.path.realpath(sys.prefix), "record": record,
          "version": version}


def installed():
  """FR 2 (Amendment 1): the same shape for the gmap on PATH (record None
  when its environment's dist-info has no direct_url.json), or None when
  there is no gmap on PATH, no galaxy-map dist-info, or an unreadable
  direct_url.json."""
  gmap = shutil.which("gmap")
  if gmap is None:
    return None
  env = Path(os.path.realpath(gmap)).parent.parent
  for site in sorted(env.glob("lib/python*/site-packages")):
    for dist_info in sorted(site.glob("galaxy_map-*.dist-info")):
      record = None
      try:
        text = (dist_info / "direct_url.json").read_text()
      except FileNotFoundError:
        text = None
      except (OSError, ValueError):
        return None  # An unreadable installed record: FR 7.
      if text is not None:
        record = _parse(text)
        if record is None:
          return None
      try:  # The dist-info's METADATA Version, not its directory name.
        version = importlib.metadata.PathDistribution(dist_info).version or None
      except Exception:  # A malformed METADATA reads as no version.
        version = None
      return {"prefix": str(env), "record": record, "version": version}
  return None


def tracking(start):
  """FR 6 (Amendment 1): True when start's record is a non-editable dict, or
  its record is None and its version is set (an index install)."""
  start = start or {}
  record = start.get("record")
  if record is None:
    return bool(start.get("version"))
  return (isinstance(record, dict)
          and not _mapping(record.get("dir_info")).get("editable", False))


def installed_update(start, now):
  """FR 3 (Amendment 1): True when now is not None and its prefix, record or
  version differs from start's."""
  return (now is not None
          and (now["prefix"] != start["prefix"]
               or now["record"] != start["record"]
               or now.get("version") != start.get("version")))


def index(start):
  """FR 9: the running version for an index install, else None."""
  if _mapping((start or {}).get("record")):
    return None  # A git, file:// or editable record: never the index check.
  return (start or {}).get("version") or None


def index_version():
  """FR 9, NFR Timeout: info.version from INDEX_URL, or None on any
  failure, timeout or malformed answer.  The fetch resolves
  `urllib.request.urlopen` as an attribute, so the hermetic-tests fixture
  that patches it substitutes this call; the catch is then a plain
  Exception, because a patched urlopen can raise any class and the spec's
  failure set is every raise this fetch can produce."""
  try:
    with urllib.request.urlopen(INDEX_URL, timeout=10) as response:
      # _parse guards the shape, so a JSON array, a bare scalar or a
      # non-object answer reads as no answer (malformed), not an error.
      answer = _parse(response.read().decode("utf-8"))
    version = _mapping(answer.get("info")).get("version")
  except Exception:
    return None
  # Only a version string can differ from the running version; any other
  # shape (a list, a number) is malformed.
  return version if isinstance(version, str) and version else None


def origin(start):
  """FR 4: (url, revision, commit) for a git record, else None."""
  record = _mapping((start or {}).get("record"))
  vcs = _mapping(record.get("vcs_info"))
  if vcs.get("vcs") != "git" or not vcs.get("commit_id") or not record.get("url"):
    return None
  return (record["url"], vcs.get("requested_revision") or "HEAD", vcs["commit_id"])


def origin_head(url, revision):
  """FR 4, NFR Timeout: the commit `git ls-remote <url> <revision>` returns,
  or None on any failure, timeout or empty answer."""
  env = dict(os.environ, GIT_TERMINAL_PROMPT="0",
             GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=5")
  try:
    result = subprocess.run(["git", "ls-remote", url, revision], env=env,
                            capture_output=True, text=True, timeout=10)
  except (OSError, subprocess.SubprocessError):
    return None
  fields = result.stdout.split()
  return fields[0] if result.returncode == 0 and fields else None
