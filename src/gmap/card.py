"""A bead as a card for the right pane: a colored status band, a boxed title
and properties, then description, notes, conversation and a grouped
timeline.  Read-only: bd show, bd comments and bd history --events.

Run as `python -m gmap.card <bd argv...> -- <work id>`; the width is the
pane's.  Colors are ANSI (the reader pipes into less -R)."""
import json
import os
import shutil
import subprocess
import sys
import textwrap
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

RESET, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"
CYAN, YELLOW = "\033[36m", "\033[33m"
# Status band: background color, then the glyph the sidebar uses.
STATUS = {
  "open": ("\033[30;42m", "○"),
  "in_progress": ("\033[30;43m", "◐"),
  "blocked": ("\033[97;41m", "●"),
  "deferred": ("\033[97;44m", "‖"),
  "closed": ("\033[97;100m", "✓"),
}
FIELDS = {
  "status": "status", "priority": "priority", "issue_type": "type", "assignee": "assignee",
  "title": "title", "description": "description", "notes": "notes", "design": "design",
  "acceptance_criteria": "acceptance", "external_ref": "ref", "due": "due", "defer_until": "deferred",
}
EDITED = ("title", "description", "notes", "design", "acceptance_criteria", "external_ref")


def when(stamp):
  return datetime.fromisoformat(stamp.replace("Z", "+00:00")).astimezone()


def local(stamp):
  """YYYY-MM-DD HH:MM in local time, or the stamp as given when unparseable."""
  try:
    return when(stamp).strftime("%Y-%m-%d %H:%M")
  except (AttributeError, ValueError):
    return str(stamp)


def short(stamp):
  try:
    return when(stamp).strftime("%d/%m %H:%M")
  except (AttributeError, ValueError):
    return str(stamp or "?")


def ago(stamp):
  try:
    days = (datetime.now(timezone.utc) - when(stamp)).days
  except (AttributeError, ValueError):
    return "?"
  return "today" if days <= 0 else "yesterday" if days == 1 else f"{days}d ago"


def wrap(text, width, indent=""):
  out = []
  for paragraph in (text or "").rstrip().split("\n"):
    out += textwrap.wrap(paragraph, max(width, 10), initial_indent=indent,
                         subsequent_indent=indent, break_on_hyphens=False) or [indent.rstrip()]
  return out


def change_bits(event):
  try:
    old = json.loads(event.get("old_value") or "{}")
    new = json.loads(event.get("new_value") or "{}")
  except ValueError:
    return []
  if not isinstance(old, dict) or not isinstance(new, dict):
    return []
  bits = []
  for field, name in FIELDS.items():
    if field not in new or new[field] == old.get(field):
      continue
    if field in EDITED:
      bits.append(f"{name} edited")
    elif field == "priority":
      bits.append(f"P{old.get(field, '?')}→P{new[field]}")
    else:
      bits.append(f"{name} {old.get(field) or '—'}→{new[field] or '—'}")
  return bits


def event_bits(event):
  kind = event.get("event_type", "?")
  label = (event.get("comment") or "").split(": ", 1)[-1]
  if kind == "created":
    return "✚", ["created"]
  if kind == "closed":
    return "✓", ["closed: " + " ".join((event.get("new_value") or "").split())]
  if kind == "reopened":
    return "↺", ["reopened"]
  if kind in ("updated", "claimed"):
    return "✎", (["claimed"] if kind == "claimed" else []) + change_bits(event)
  if kind == "label_added":
    return "+", ["+" + label]
  if kind == "label_removed":
    return "−", ["−" + label]
  if kind.startswith("dependency"):
    return "⇢", [" ".join((event.get("new_value") or "").split())]
  return "·", [kind.replace("_", " ")]


def grouped(events):
  """Events of the same minute and actor in one row; gmap's own labels left out."""
  groups = []
  for event in sorted(events, key=lambda e: (e.get("created_at") or "", e.get("event_type") != "created")):
    icon, bits = event_bits(event)
    bits = [b for b in bits if not b.lstrip("+−").startswith("gmap:")]
    if not bits:
      continue
    key = (short(event.get("created_at")), event.get("actor") or "?")
    if groups and groups[-1][0] == key:
      if icon in ("✚", "✓"):
        groups[-1][1] = icon
      groups[-1][2] += bits
    else:
      groups.append([key, icon, bits])
  return groups


def render(record, comments, events, width, hint=""):
  width = max(min(width, 110), 40)
  inner = width - 4
  status = record.get("status", "?")
  color, glyph = STATUS.get(status, ("\033[7m", "-"))
  labels = record.get("labels") or []
  area = next((l.split(":", 1)[1] for l in labels if l.startswith("area:")), "")
  tags = [l for l in labels if not l.startswith(("area:", "gmap:"))]
  groups = grouped(events)
  out = []
  band = (f" {record['id']} ▏ {glyph} {status.upper()}  P{record.get('priority', '?')}  "
          f"{record.get('issue_type', '')}  {area}").rstrip()
  right = f"opened {ago(record.get('created_at'))} "
  gap = max(width - len(band) - len(right), 1)
  out.append(f"{color}{BOLD}{band}{' ' * gap}{right}{RESET}")
  box = [f"{BOLD}{line}{RESET}" + " " * (inner - len(line)) for line in wrap(record.get("title"), inner)]
  box.append(" " * inner)
  meta = (f"by {record.get('created_by', '?')} {short(record.get('created_at'))} · "
          f"assignee {record.get('assignee') or '—'} · parent {record.get('parent') or '—'} · "
          f"updated {ago(record.get('updated_at'))} {short(record.get('updated_at'))[-5:]}")
  if tags:
    meta += " · tags " + " ".join(tags)
  box += [f"{DIM}{line}{RESET}" + " " * (inner - len(line)) for line in wrap(meta, inner)]
  if comments:
    last = comments[-1]
    text = " ".join((last.get("text") or "").split())
    text = text[:140] + ("…" if len(text) > 140 else "")
    box.append(" " * inner)
    box += [line + " " * (inner - len(line))
            for line in wrap(f"Latest: {last.get('author', '?')}, {ago(last.get('created_at'))}: \"{text}\"", inner)]
  out.append("╭" + "─" * (width - 2) + "╮")
  out += [f"│ {line} │" for line in box]
  out.append("╰" + "─" * (width - 2) + "╯")
  if hint:  # The bead's agent session state, and how to start one.
    out.append(f"  {YELLOW}{BOLD}{'○' if hint.startswith('No agent session') else '▶'} {hint}{RESET}")
  sections = ["Description"] + (["Notes"] if record.get("notes") else [])
  sections += [f"Conversation ({len(comments)})", f"Timeline ({len(groups)})"]
  out.append(f"{DIM}  {' · '.join(sections)}   / search{RESET}")

  def section(name, body):
    out.extend(["", f"{BOLD}  ── {name} {RESET}{DIM}{'─' * max(width - 6 - len(name), 2)}{RESET}", *body])

  body = wrap(record.get("description") or "(no description)", inner, "  ")
  if record.get("close_reason"):
    body += [""] + wrap(f"✓ Closed {short(record.get('closed_at'))}: {record['close_reason']}", inner, "  ")
  section("Description", body)
  if record.get("notes"):
    section("Notes", wrap(record["notes"], inner, "  "))
  talk = []
  for index, comment in enumerate(comments):
    if index:
      talk.append("")
    talk.append(f"  {CYAN}{BOLD}● {comment.get('author', '?')}{RESET}{DIM} · "
                f"{short(comment.get('created_at'))} ({ago(comment.get('created_at'))}){RESET}")
    talk += [f"  {CYAN}┃{RESET} {line[4:]}" for line in wrap(comment.get("text"), inner - 2, "  ┃ ")]
  section(f"Conversation ({len(comments)})", talk or ["  (no comments)"])
  rows = []
  for (stamp, actor), icon, bits in groups:
    room = max(width - 4 - 14 - len(actor) - 3, 20)
    lines = textwrap.wrap(", ".join(bits), room) or [""]
    dots = "·" * max(room - len(lines[0]), 2)
    rows.append(f"  {DIM}{stamp}{RESET}  {icon} {lines[0]} {DIM}{dots}{RESET} {CYAN}{actor}{RESET}")
    rows += [" " * 17 + line for line in lines[1:]]
  section(f"Timeline ({len(groups)})", rows or ["  (no events)"])
  return out


def pane_width():
  """The pane's columns: stdout is the pager's pipe, so ask the terminal."""
  try:
    with open("/dev/tty") as tty:
      return os.get_terminal_size(tty.fileno()).columns
  except OSError:
    return shutil.get_terminal_size((100, 40)).columns


def read(bd, *args):
  result = subprocess.run([*bd, "--json", *args], capture_output=True, text=True, timeout=30)
  try:
    return json.loads(result.stdout)
  except ValueError:
    raise ValueError((result.stderr or result.stdout).strip()[:300] or "bd failed") from None


def main(argv):
  hint = ""
  if argv[:1] == ["--hint"]:
    hint, argv = argv[1], argv[2:]
  split = argv.index("--")
  bd, work = argv[:split], argv[split + 1]
  with ThreadPoolExecutor(3) as pool:  # Three independent reads, at once.
    jobs = [pool.submit(read, bd, *args) for args in
            (("show", work), ("comments", work), ("history", work, "--events"))]
  try:
    record = jobs[0].result()
    record = record[0] if isinstance(record, list) else record
    comments = jobs[1].result() or []
    try:
      events = jobs[2].result() or []
    except ValueError:
      events = []
  except (OSError, ValueError, subprocess.SubprocessError) as exc:
    print(f"{work}: cannot read the bead: {exc}")
    return 0
  print("\n".join(render(record, comments, events, pane_width(), hint)))
  return 0


if __name__ == "__main__":
  sys.exit(main(sys.argv[1:]))
