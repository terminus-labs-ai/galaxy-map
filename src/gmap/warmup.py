"""The warmup briefing: the `[warmup]` config table and the briefing renderer.

Plain functions over data (repo mandate: no plugin framework): `load()` reads
the `[warmup]` table of `sessions.config_path()` fresh with per-field
validation and warnings (FR 24), and `render()` fills the briefing template
from a bd record (FR 26) and applies the render rules and the 2000-character
cap (FR 27).  Nothing here touches tmux, PATH or the terminal."""

import re
import tomllib

from gmap import sessions

# FR 25: the briefing used when `[warmup] prompt` is absent or not a string.
DEFAULT_PROMPT = (
  "New gmap session for {bead_id} — status: {bead_status}, assignee: {bead_assignee}.\n"
  "{bead_title}\n"
  "Labels: {bead_labels}\n"
  "Body:\n"
  "{bead_body}\n"
  "Latest notes:\n"
  "{bead_notes}\n"
  "\n"
  "State may be stale — run `bd show {bead_id}` to verify, read the area's"
  " source NOW.md, and confirm your plan before acting."
)

# FR 24: the paste budget in seconds when `paste_wait` is absent or unusable.
PASTE_WAIT = 30

# FR 26: each token and the bd record field it renders.
TOKENS = {
  "{bead_id}": "id",
  "{bead_title}": "title",
  "{bead_status}": "status",
  "{bead_assignee}": "assignee",
  "{bead_labels}": "labels",
  "{bead_body}": "description",
  "{bead_notes}": "notes",
}

# FR 27: the briefing cap; the truncation marker counts toward it.
LIMIT = 2000

_TOKEN = re.compile(r"\{[^{}]*\}")
# FR 27: a template line's leading label; a bare label is this and nothing else.
_LABEL = re.compile(r"^[A-Z][A-Za-z ]*:")


def load():
  """([warmup] settings — prompt, paste_wait — warnings).

  Reads sessions.config_path() fresh; FR 24.  Every unusable field falls back
  to its default with one warning; a config file that cannot be parsed raises
  ValueError naming the file, as harnesses.load() does, and a missing file
  gives the defaults."""
  path = sessions.config_path()
  try:
    config = tomllib.loads(path.read_text())
  except OSError:
    config = {}
  except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
    raise ValueError(f"warmup config: cannot parse {path}") from exc
  settings = {"prompt": DEFAULT_PROMPT, "paste_wait": PASTE_WAIT}
  warnings = []
  table = config.get("warmup", {})
  if not isinstance(table, dict):
    warnings.append("warmup: table: expected a [warmup] table")
    return settings, warnings
  for field, value in table.items():
    if field == "prompt":
      if isinstance(value, str):
        settings["prompt"] = value
      else:
        warnings.append("warmup: prompt: expected a string; using default")
    elif field == "paste_wait":
      # TOML booleans are Python ints; they are not a number of seconds.
      if isinstance(value, bool) or not isinstance(value, int):
        warnings.append(f"warmup: paste_wait: expected an integer; using {PASTE_WAIT}")
      elif value < 1:
        warnings.append(f"warmup: paste_wait: {value} below 1; using {PASTE_WAIT}")
      else:
        settings["paste_wait"] = value
    else:
      warnings.append(f"warmup: unknown field {field}")
  return settings, warnings


def _value(record, field):
  """FR 26: a field's rendering; a missing or empty field is the empty string
  and labels are comma-joined."""
  value = record.get(field)
  if not value:
    return ""
  if field == "labels":
    return ", ".join(str(label) for label in value)
  return str(value)


def render(record, settings):
  """(briefing text, warnings).  Tokens per FR 26, rules per FR 27.

  An unknown `{...}` token stays verbatim with one warning however often it
  appears; record values are inserted as-is and never scanned for tokens."""
  values = {token: _value(record, field) for token, field in TOKENS.items()}
  warnings = []

  def substitute(match):
    token = match.group(0)
    if token in values:
      return values[token]
    warning = f"warmup: unknown token {token} left as-is"
    if warning not in warnings:
      warnings.append(warning)
    return token

  def empty(line):
    """True when the line holds a token and every token on it renders empty;
    an unknown token renders as itself, so it is never empty."""
    tokens = _TOKEN.findall(line)
    return bool(tokens) and all(values.get(token) == "" for token in tokens)

  template = settings["prompt"].splitlines()
  kept = []
  for index, line in enumerate(template):
    if _dropped(line, template[index + 1] if index + 1 < len(template) else "", empty):
      continue
    kept.append(_TOKEN.sub(substitute, line))
  text = _tidy("\n".join(kept))
  if len(text) > LIMIT:
    marker = f"\n[truncated — run `bd show {values['{bead_id}']}` for the full record]"
    text = text[:LIMIT - len(marker)].rstrip() + marker
  return text, warnings


def _dropped(line, following, empty):
  """FR 27, judged on template lines only: a bare label goes when the next
  template line holds tokens that all render empty; a label followed only by
  tokens and whitespace goes when its own tokens all render empty.  Trailing
  whitespace after a bare label is ignored."""
  label = _LABEL.match(line)
  if not label:
    return False
  rest = line[label.end():]
  if not rest.strip():
    return empty(following)
  return not _TOKEN.sub("", rest).strip() and empty(rest)


def _tidy(text):
  """FR 27: collapse consecutive blank (or whitespace-only) lines to one and
  trim the result.  No line of the substituted text is otherwise dropped."""
  lines = []
  for line in text.splitlines():
    if not line.strip():
      if lines and lines[-1] == "":
        continue
      line = ""
    lines.append(line)
  return "\n".join(lines).strip()
