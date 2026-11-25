"""Update notice (spec: update-notice.md FR 1-8): the running build, the
gmap installed on PATH and the origin head of a git install."""
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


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
  """FR 1: {"prefix": str, "record": dict | None} for this process: the real
  path of sys.prefix and galaxy-map's parsed direct_url.json
  (importlib.metadata), None when absent or unreadable."""
  try:
    text = importlib.metadata.distribution("galaxy-map").read_text("direct_url.json")
  except (importlib.metadata.PackageNotFoundError, OSError, ValueError):
    text = None
  return {"prefix": os.path.realpath(sys.prefix),
          "record": _parse(text) if text is not None else None}


def installed():
  """FR 2: the same shape for the gmap on PATH, or None when there is no
  gmap on PATH or its environment has no readable galaxy-map record."""
  gmap = shutil.which("gmap")
  if gmap is None:
    return None
  env = Path(os.path.realpath(gmap)).parent.parent
  for site in sorted(env.glob("lib/python*/site-packages")):
    for dist_info in sorted(site.glob("galaxy_map-*.dist-info")):
      try:
        record = _parse((dist_info / "direct_url.json").read_text())
      except (OSError, ValueError):
        record = None
      if record is None:
        return None
      return {"prefix": str(env), "record": record}
  return None


def tracking(start):
  """FR 6: False when start's record is None or editable."""
  record = (start or {}).get("record")
  return (isinstance(record, dict)
          and not _mapping(record.get("dir_info")).get("editable", False))


def installed_update(start, now):
  """FR 3: True when now is not None and its prefix or record differs from
  start's."""
  return (now is not None
          and (now["prefix"] != start["prefix"] or now["record"] != start["record"]))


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
