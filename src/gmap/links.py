"""Launch links: the `gmap://start/` grammar, the `[roots]` aliases, the
link's prompt sources (launch-links FR 1-4) and the detached launch's
existing-session and selection checks (FR 5-6, 11-12).

Plain functions over data: `parse()` finds and checks the first link in a
text, `resolve_root()` maps its alias to a tracker root and `read_prompt()`
reads and checks its prompt.  The config is `sessions.config_path()`, read
fresh on each call.  Every failure is a ValueError, so `gmap launch` checks
all of it before any tracker, file or tmux effect (FR 5).  Only
`check_session()` (a tmux read) and `label()` (a tracker read, then the
gmap:show write) touch tmux or the tracker; nothing here reads the working
directory."""

from dataclasses import dataclass
from pathlib import Path
import re
import tomllib
from urllib.parse import unquote

from gmap import sessions, tracker

# FR 4: ^[a-z0-9][a-z0-9-]{0,63}$ for a prompt slug, and for a root alias;
# matched with fullmatch, so a trailing newline never passes.
SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
# A Beads ID, child IDs (`gmap-114.1`) included.
BEAD = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
# FR 1: the only query keys a link may carry.
KEYS = ("harness", "agent", "prompt", "text")
# FR 4: the prompt cap, in characters, and the default prompt directory.
PROMPT_LIMIT = 4000
PROMPT_DIR = "~/artifacts/copy"
GRAMMAR = "gmap://start/<alias>/<bead-id>?harness=<name>"
# FR 2: a link runs to the first character a URL never carries unescaped
# (whitespace, a quote, a bracket), so a Markdown link or a quoted command
# around it ends it.
_LINK = re.compile(r"gmap://start/([^\s\"'`<>()\[\]]*)")


@dataclass(frozen=True)
class Link:
  alias: str
  bead: str
  harness: str
  agent: str | None
  slug: str | None  # prompt=<slug>
  text: str | None  # text=<percent-decoded>


def parse(text):
  """FR 1-2: the first gmap://start/<alias>/<bead>?... in `text`; ValueError
  on a bad link.  Query values are percent-decoded (`+` stays a plus)."""
  match = _LINK.search(text)
  if match is None:
    raise ValueError("launch: no gmap://start/ link in the text")
  path, _, query = match.group(1).partition("?")
  parts = path.split("/")
  if len(parts) != 2 or not SLUG.fullmatch(parts[0]) or not BEAD.fullmatch(parts[1]):
    raise ValueError(f"launch: a link is {GRAMMAR}")
  fields = {}
  for item in query.split("&") if query else ():
    key, equals, value = item.partition("=")
    if key not in KEYS:
      raise ValueError(f"launch: unknown query key {key!r}")
    if key in fields:
      raise ValueError(f"launch: duplicate query key {key}")
    if not equals:
      raise ValueError(f"launch: query key {key} needs a value")
    try:
      fields[key] = unquote(value, errors="strict")
    except UnicodeDecodeError as exc:
      raise ValueError(f"launch: {key} is not valid UTF-8 once decoded") from exc
  if not fields.get("harness"):
    raise ValueError(f"launch: harness is required: {GRAMMAR}")
  if fields.get("agent") == "":
    raise ValueError("launch: agent needs a name")
  if "prompt" in fields and "text" in fields:
    raise ValueError("launch: prompt and text are mutually exclusive")
  if "prompt" in fields and not SLUG.fullmatch(fields["prompt"]):
    raise ValueError("launch: prompt must be a slug: ^[a-z0-9][a-z0-9-]{0,63}$")
  return Link(parts[0], parts[1], fields["harness"], fields.get("agent"),
              fields.get("prompt"), fields.get("text"))


def _config():
  """(config path, parsed config); a missing file is an empty config and one
  that cannot be parsed raises ValueError naming the file (warmup.load)."""
  path = sessions.config_path()
  try:
    return path, tomllib.loads(path.read_text(encoding="utf-8"))
  except OSError:
    return path, {}
  except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
    raise ValueError(f"launch config: cannot parse {path}") from exc


def _absolute(value, owner):
  """A configured directory: a string, `~` expanded, absolute (a relative one
  would make the launch depend on the working directory, FR 2)."""
  if not isinstance(value, str):
    raise ValueError(f"launch: {owner}: expected a path string")
  path = Path(value).expanduser()
  if not path.is_absolute():
    raise ValueError(f"launch: {owner}: {value} is not an absolute path")
  return path.resolve()


def resolve_root(alias):
  """FR 3: the tracker root `[roots] <alias>` names, read fresh, `~` expanded;
  it must hold a real .beads directory.  Every failure names the alias."""
  path, config = _config()
  roots = config.get("roots")
  if not isinstance(roots, dict):
    raise ValueError(f"launch: no [roots] table in {path} for alias {alias}")
  if alias not in roots:
    raise ValueError(f"launch: unknown root alias {alias}")
  root = _absolute(roots[alias], f"root alias {alias}")
  beads = root / ".beads"
  if beads.is_symlink() or not beads.is_dir():
    raise ValueError(f"launch: root alias {alias}: {root} has no real .beads directory")
  return root


def read_prompt(link):
  """FR 4: the link's prompt, trimmed, or None without one: prompt=<slug>
  reads <prompt_dir>/<slug>.txt ([launch] prompt_dir, default
  ~/artifacts/copy); text= is already decoded.  It must be UTF-8, non-empty
  after trimming and at most 4000 characters."""
  if link.text is not None:
    text = link.text
  elif link.slug is not None:
    _, config = _config()
    table = config.get("launch", {})
    if not isinstance(table, dict):
      raise ValueError("launch: [launch]: expected a table")
    file = _absolute(table.get("prompt_dir", PROMPT_DIR), "[launch] prompt_dir") / (link.slug + ".txt")
    try:
      data = file.read_bytes()
    except OSError as exc:
      raise ValueError(f"launch: prompt {link.slug}: cannot read {file}") from exc
    try:
      text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
      raise ValueError(f"launch: prompt {link.slug}: {file} is not valid UTF-8") from exc
  else:
    return None
  text = text.strip()
  if not text:
    raise ValueError("launch: prompt is empty")
  if len(text) > PROMPT_LIMIT:
    raise ValueError(f"launch: prompt is longer than {PROMPT_LIMIT} characters")
  return text


def check_session(root, bead):
  """FR 11-12: a bead with an owned Alive or Exited session fails the launch,
  naming the session's own harness, whatever the link names; Unknown keeps
  the uncertain-launch error.  A tmux read only: nothing is started."""
  session = sessions.inspect(root, bead)
  if session is None:
    return
  if session["state"] == sessions.UNKNOWN:
    raise ValueError("tmux: uncertain launch; inspect owned pane before retry")
  raise ValueError(f"{bead} already has a session ({session['state']}, {session['harness']});"
                   f" open with: gmap open {bead}")


def label(root, bead):
  """FR 5-6, for a bead not in tracker.selected(root): it must be a record of
  the root's tracker and not closed; it then gets gmap:show through the write
  `gmap select` performs.  Read directly, so a closed bead is never labeled."""
  records = tracker.validate(tracker.read(root, "list", "--all", "--flat", "--limit", "0",
                                          "--id", bead, "--exclude-type", "decision"))
  record = next((r for r in records if r["id"] == bead), None)
  if record is None:
    raise ValueError(f"launch: {bead} is not a record in {root}")
  if record["status"] == "closed":
    raise ValueError("launch: closed record")
  tracker.select(root, bead)
