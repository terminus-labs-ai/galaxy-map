"""Read only the explicitly rooted live Beads tracker."""
import json
import os
from pathlib import Path
import subprocess

NONE_SELECTED = "No work selected: label records gmap:show; .gmap.yaml manifests group them (README Setup)"


def selected(root):
    root = Path(root).resolve()
    tracker = root / ".beads"
    if tracker.is_symlink() or not tracker.is_dir():
        raise ValueError(f"tracker: requires a direct real directory: {tracker}")
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("BEADS_", "BD_"))}

    def read(*args):
        try:
            result = subprocess.run(
                ["bd", "--readonly", "--sandbox", "--db", str(tracker),
                 "--json", *args], cwd=root, env=env, capture_output=True,
                text=True, check=True, timeout=30)
            return json.loads(result.stdout)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            raise ValueError(f"tracker: live read failed: {exc}") from exc

    context = read("context")
    if (not isinstance(context, dict) or context.get("beads_dir") != str(tracker)
            or context.get("is_redirected") is not False):
        raise ValueError("tracker: effective database is not the direct root tracker")
    records = read("list", "--all", "--flat", "--limit", "0", "--label", "gmap:show")
    wisps = read("mol", "wisp", "list", "--all")
    if not isinstance(wisps, dict) or not isinstance(wisps.get("wisps"), list):
        raise ValueError("tracker: invalid live wisp response")
    if not isinstance(records, list):
        raise ValueError("tracker: invalid record list")
    for wisp in wisps["wisps"]:
        if not isinstance(wisp, dict) or not isinstance(wisp.get("id"), str):
            raise ValueError("tracker: invalid wisp identity")
        detail = read("show", "--", wisp["id"])
        if (not isinstance(detail, list) or len(detail) != 1
                or not isinstance(detail[0], dict) or detail[0].get("id") != wisp["id"]):
            raise ValueError("tracker: invalid live wisp detail")
        records.extend(detail)
    result = {}
    for record in records:
        if (not isinstance(record, dict)
                or any(not isinstance(record.get(key), str) or not record[key]
                       for key in ("id", "title", "status"))
                or not isinstance(record.get("labels", []), list)
                or any(not isinstance(label, str) for label in record.get("labels", []))):
            raise ValueError("tracker: malformed record")
        if "gmap:show" in record.get("labels", []):
            result[record["id"]] = record
    return list(result.values())
