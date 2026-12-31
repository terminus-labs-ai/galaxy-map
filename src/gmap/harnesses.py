"""The config-driven harness registry, the sidebar key map and launch argv.

Plain functions over data (repo mandate: no plugin framework): the presets,
`load()` reading the `[harness.*]` and `[keys]` tables of
`sessions.config_path()` fresh with per-entry validation and warnings (FR 1-7,
FR 20) and `argv()` substituting the `{work_id}`, `{session_id}` and `{agent}`
placeholders (FR 10).  Nothing here touches tmux, PATH or the terminal."""

import os
import re
import secrets
import time
import tomllib

from gmap import sessions

# FR 19: the remappable single-character sidebar actions, in the order the
# help line shows them.  Defaults are unique, so the FR 20 collision round can
# always terminate.
ACTIONS = {
  "down": "j",
  "up": "k",
  "refresh": "r",
  "new": "n",
  "active": "a",
  "hide": "h",
  "quit": "q",
  "help": "?",
  "confirm": "y",
  "create": "+",
  "warmup": "w",  # FR 31: the sidebar's warmup toggle.
  "view": "v",  # Read the whole bead in the right pane, no session.
  "search": "/",  # Filter the work list by id or title.
  "default": "D",  # Choose the harness of [quick.*] entries that name none.
  "restore": "u",  # Open the restore list when snapshot candidates exist.
}

# FR 5: a harness name, and FR 12's session-tag rule, is lowercase ASCII
# alphanumeric or "-", starting with alphanumeric.
NAME_RULE = re.compile("^[a-z0-9][a-z0-9-]*$")

# FR 5: the fields a `[harness.<name>]` table may name.  There is no `enabled`
# field: leaving a harness out of the config is how a machine goes without it.
FIELDS = ("label", "key", "command", "agents", "idle", "question", "busy", "inject",
          "inject_flag")

# FR 28: how a fresh start hands the harness its warmup briefing.
INJECT = ("argv", "paste", "none")

# FR 2: today's three harnesses.  A preset is used only when the config has a
# table of that name, and a bare table then gives exactly today's behavior.
# The activity signatures are sessions' (FR 3 keeps slice 5's configured
# patterns replacing only the matching one), so they are read from there and
# never duplicated.
PRESETS = {
  "claude": {
    "label": "Claude",
    "key": "c",
    "command": ("claude",),
    "agents": None,
    "inject": "argv",
  },
  "codex": {
    "label": "Codex",
    "key": "x",
    "command": ("codex",),
    "agents": None,
    "inject": "none",
  },
  "spectre": {
    "label": "Spectre",
    "key": "s",
    "command": ("sr2-spectre", "--agent", "{agent}", "--session-id", "{session_id}"),
    "agents": "sr2",
    "inject": "none",
  },
  # --standalone: OpenCode's shared server can open a new folder on the wrong
  # model when --prompt arrives before the folder's config has loaded, and it
  # keeps the environment of whichever client started it.
  "opencode": {
    "label": "OpenCode",
    "key": "o",
    "command": ("opencode", "--standalone"),
    "agents": None,
    "inject": "argv",
    "inject_flag": "--prompt",
  },
}

# FR 5a: an invalid override of a preset is skipped and the preset keeps its
# built-in values.  The warning keeps the `harness: <name>: ` prefix and names
# the field and why it is unusable; FR 21's clash text has no `harness:` form,
# so a key clash reads `harness: <name>: key "<key>" is bound to <action>;
# override ignored`.  `<action>` is the action name, never its key: `q` on its
# own reads as a stray letter where `quit` names the rule to work around.
_OVERRIDE = "override ignored"


def _preset(name):
  """The built-in entry for a preset name: FR 2 fields plus its signatures.
  Today's Claude, Codex and Spectre have no separate busy pattern of their
  own: each busy marker is part of their waiting-for-input signature."""
  signatures = sessions.ACTIVITY_SIGNATURES.get(name, {})
  harness = {"inject_flag": None, **PRESETS[name]}
  harness["idle"] = signatures.get("prompt")
  harness["question"] = signatures.get("question")
  harness["busy"] = None
  return harness


def _valid_key(value):
  """FR 5/20: a single printable, non-space ASCII character."""
  return (
    isinstance(value, str)
    and len(value) == 1
    and 0x21 <= ord(value) <= 0x7E
  )


def load():
  """Return (effective action key map, registry in registry order, warnings).

  Reads sessions.config_path() once, fresh (dec-15).  `[keys]` is resolved
  first (FR 20) and harness keys are checked against it (FR 21).  Every
  invalid `[keys]` value or `[harness.*]` entry is skipped or reverted with
  one warning (FR 5, FR 20); a config file that cannot be parsed raises
  ValueError naming the file (FR 6), and a missing file is an empty registry.
  """
  path = sessions.config_path()
  try:
    config = tomllib.loads(path.read_text())
  except OSError:
    config = {}
  except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
    raise ValueError(f"harness config: cannot parse {path}") from exc
  warnings = []
  keys = _resolve_keys(config.get("keys", {}), warnings)
  registry = _registry(config, keys, warnings)
  return keys, registry, warnings


# [quick.<name>]: one key that creates a record in a topic and starts a
# harness on it with a prompt.  Modal actions (create in the picker, confirm
# in the close prompt) do not hold their key on the work list.
QUICK_FIELDS = ("key", "label", "topic", "harness", "title", "type", "assignee", "labels", "prompt")
MODAL_ACTIONS = ("create", "confirm")


def load_quick(keys, registry):
  """Return ({name: entry} in config order, warnings) for the `[quick.*]`
  tables; an invalid entry is skipped with one warning.  A file that cannot be
  read is no entries (load() reports parse errors)."""
  try:
    config = tomllib.loads(sessions.config_path().read_text())
  except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
    return {}, []
  table, quick, warnings = config.get("quick", {}), {}, []
  if not isinstance(table, dict):
    return {}, ["quick: expected [quick.<name>] tables"]
  taken = {key for action, key in keys.items() if action not in MODAL_ACTIONS}
  taken |= {entry["key"] for entry in registry.values()}
  for name, fields in table.items():
    entry, reason = _quick_entry(name, fields, registry)
    if not reason and entry["key"] in taken:
      reason = f'key "{entry["key"]}" is already bound'
    if reason:
      warnings.append(f"quick: {name}: {reason}; skipped")
      continue
    taken.add(entry["key"])
    quick[name] = entry
  return quick, warnings


def _quick_entry(name, fields, registry):
  """(entry, "") for a valid `[quick.<name>]` table, (None, reason) otherwise."""
  if not isinstance(fields, dict):
    return None, "expected a table"
  unknown = [field for field in fields if field not in QUICK_FIELDS]
  if unknown:
    return None, f"unknown field {unknown[0]} (fields: {', '.join(QUICK_FIELDS)})"
  for field in ("key", "topic"):
    if field not in fields:
      return None, f"{field} is required"
  if not _valid_key(fields["key"]):
    return None, "key must be one printable non-space ASCII character"
  if "harness" in fields:
    reason = _unusable(fields["harness"], registry)
    if reason:
      return None, reason
  elif not default_choices(registry):
    return None, "no harness can be the default"
  label = fields.get("label", name[:1].upper() + name[1:])
  entry = dict(name=name, key=fields["key"], label=label, topic=fields["topic"],
               harness=fields.get("harness"), title=fields.get("title", f"New {label}"),
               type=fields.get("type", "task"), assignee=fields.get("assignee"),
               labels=fields.get("labels", []), prompt=fields.get("prompt"))
  for field in ("label", "topic", "title", "type"):
    if not isinstance(entry[field], str) or not entry[field].strip():
      return None, f"{field} must be a non-empty string"
  if entry["assignee"] is not None and (not isinstance(entry["assignee"], str)
                                        or not entry["assignee"].strip()):
    return None, "assignee must be a non-empty string"
  if not isinstance(entry["labels"], list) or any(
      not isinstance(item, str) or not item.strip() or "," in item for item in entry["labels"]):
    return None, "labels must be a list of label strings"
  prompt = entry["prompt"]
  if prompt is not None and (not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 4000):
    return None, "prompt must be non-empty text of at most 4000 characters"
  return entry, ""


def _unusable(name, registry):
  """Why a quick entry cannot start this harness, or ""."""
  harness = registry.get(name) if isinstance(name, str) else None
  if harness is None:
    return f"harness {name!r} is not configured"
  return f"harness {name!r} needs an agent choice" if harness.get("agents") else ""


def default_choices(registry):
  """The harnesses that can be the default: a quick start asks for no agent."""
  return [name for name, entry in registry.items() if not entry.get("agents")]


def default_path():
  """The sidebar's saved default harness, beside the session snapshot."""
  return sessions.snapshot_path().with_name("default-harness")


def load_default(registry):
  """(name or None, warnings): the harness of a `[quick.*]` entry that names
  none.  The sidebar's saved choice wins, then `[defaults] harness`, then the
  first configured harness.  A saved choice that is no longer configured is
  ignored silently: the config changed since."""
  choices, warnings = default_choices(registry), []
  try:
    saved = default_path().read_text(encoding="utf-8").strip()
  except (OSError, UnicodeDecodeError):
    saved = ""
  try:
    table = tomllib.loads(sessions.config_path().read_text()).get("defaults", {})
  except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError):
    table = {}
  configured = None
  if not isinstance(table, dict):
    warnings.append("defaults: expected a table")
  else:
    warnings += [f"defaults: unknown field {field}" for field in table if field != "harness"]
    if "harness" in table:
      reason = _unusable(table["harness"], registry)
      if reason:
        warnings.append(f"defaults: {reason}")
      else:
        configured = table["harness"]
  if saved in choices:
    return saved, warnings
  return configured or next(iter(choices), None), warnings


def save_default(name):
  """Save the sidebar's choice; ValueError names the path on failure."""
  path = default_path()
  temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
  try:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary.write_text(name + "\n", encoding="utf-8")
    os.replace(temporary, path)
  except OSError as exc:
    raise ValueError(f"default harness: cannot write {path}") from exc


def _resolve_keys(table, warnings):
  """FR 20: the `[keys]` map, then its collision rule; the result always binds
  every action to exactly one key, so quit stays reachable (dec-28)."""
  keys = dict(ACTIONS)
  if not isinstance(table, dict):
    warnings.append('keys: table: expected a table of action = "key"')
    return keys
  for action, value in table.items():
    if action not in ACTIONS:
      warnings.append(f"keys: {action}: unknown action")
      continue
    if not _valid_key(value):
      warnings.append(f"keys: {action}: expected one printable non-space character")
      continue
    keys[action] = value
  # Any remapped action sitting on another action's key reverts to its
  # default, repeating until every key is unique; the defaults are unique, so
  # this ends.
  while True:
    holders = {}
    for action, key in keys.items():
      holders.setdefault(key, []).append(action)
    clashing = [action for key, actions in holders.items()
                if len(actions) > 1 for action in actions if keys[action] != ACTIONS[action]]
    if not clashing:
      return keys
    for action in clashing:
      warnings.append(f"keys: {action}: key {keys[action]!r} is taken by another action")
      keys[action] = ACTIONS[action]


def _registry(config, keys, warnings):
  """FR 7: the configured presets in preset order, then the other configured
  harnesses sorted by name; every invalid entry is skipped with one warning
  (FR 5) while the rest still load."""
  tables = config.get("harness")
  if tables is None:
    return {}
  if not isinstance(tables, dict):
    warnings.append("harness: table: expected [harness.<name>] tables")
    return {}
  names = [name for name in PRESETS if name in tables]
  names += sorted(
    name
    for name in tables
    # FR 5: a name that is not a usable harness name skips this entry.
    if isinstance(name, str) and name not in PRESETS and NAME_RULE.match(name)
  )
  registry = {}
  for name in tables:
    if isinstance(name, str) and not NAME_RULE.match(name):
      # FR 5: the entry is skipped, and its warning names it as written.
      warnings.append(f"harness: {name}: name must match [a-z0-9][a-z0-9-]*")
  for name in names:
    harness = _entry(name, tables[name], keys, registry, warnings)
    if harness is not None:
      registry[name] = harness
  return registry


def _entry(name, table, keys, registry, warnings):
  """The merged entry for one `[harness.<name>]` table, or None when it is
  skipped.  FR 3: a preset merges field by field; FR 5a: an invalid preset
  override is skipped with its warning and the preset keeps its built-in
  values.  FR 5: a new harness needs `key` and `command`."""
  preset = _preset(name) if name in PRESETS else None
  if preset is None:
    entry = {
      "label": name[:1].upper() + name[1:],
      "key": None,
      "command": None,
      "agents": None,
      "idle": None,
      "question": None,
      "busy": None,
      "inject": "none",  # FR 28: a new harness gets no briefing by default.
      "inject_flag": None,
    }
  else:
    entry = dict(preset)
  if not isinstance(table, dict):
    warnings.append(f"harness: {name}: expected a table of harness fields")
    return preset
  for field in table:
    if field not in FIELDS:
      warnings.append(
        f"harness: {name}: unknown field {field}"
        f" (fields: {', '.join(FIELDS)})"
      )
      return preset
  for field in FIELDS:
    if field not in table:
      continue
    value, reason = _field(field, table[field])
    if reason:
      warnings.append(f"harness: {name}: {reason}")
      return preset
    entry[field] = value
  if entry["command"] is None:
    warnings.append(f"harness: {name}: command is required")
    return preset
  if entry["key"] is None:
    warnings.append(f"harness: {name}: key is required")
    return preset
  # FR 5: `{agent}` needs a roster to fill it, and `agents` arrives in the
  # same table, so this check follows the whole merge.
  if "{agent}" in entry["command"] and not entry["agents"]:
    warnings.append(f"harness: {name}: command uses {{agent}} without agents")
    return preset
  # FR 28: paste waits for the idle condition (FR 17), so it needs one, from
  # the preset signatures or the config.
  if entry["inject"] == "paste" and entry["idle"] is None:
    warnings.append(f'harness: {name}: inject "paste" requires an idle pattern')
    return preset
  clash = _key_clash(entry["key"], keys)
  if clash:
    # FR 5 / FR 21: actions win.  An override that named this key is ignored
    # and the preset keeps its built-in values (FR 5a); a preset left on its
    # built-in key is skipped like any other entry (dec-29).
    if preset is not None and "key" in table:
      warnings.append(
        f'harness: {name}: key "{entry["key"]}" is bound to '
        f'{clash}; {_OVERRIDE}'
      )
      return preset
    warnings.append(_skipped(name, clash, entry["key"], keys))
    return None
  # FR 5: a key already used by an earlier entry in registry order drops this
  # entry; a preset override that collides with an earlier harness is ignored
  # the same way an invalid override is (5a).
  if any(harness["key"] == entry["key"] for harness in registry.values()):
    return preset if preset is not None else None
  harness = {"name": name}
  harness.update(entry)
  return harness


def _key_clash(key, keys):
  """The first action in FR 19 order holding this key, or None."""
  return next((action for action, bound in keys.items() if bound == key), None)


def _skipped(name, action, key, keys):
  """FR 21: the action wins and the harness is skipped.  An action sitting on
  its default key is named `the default for <action>` in place of
  `[keys].<action>`."""
  holder = f"[keys].{action}" if keys[action] != ACTIONS[action] else f"the default for {action}"
  return (
    f'keys: {action} = "{key}" takes harness {name}\'s key; {name} skipped. '
    f"Change {holder} or [harness.{name}].key"
  )


def _field(field, value):
  """(value, "") for one valid field value, (None, reason) for an invalid one."""
  if field == "label":
    if not isinstance(value, str) or not value.strip():
      return None, "label must be a non-empty string"
    return value, ""
  if field == "key":
    if not _valid_key(value):
      return None, "key must be one printable non-space ASCII character"
    return value, ""
  if field == "command":
    if (
      not isinstance(value, list)
      or not value
      or any(not isinstance(word, str) or not word for word in value)
    ):
      return None, "command must be a non-empty list of strings"
    for word in value:
      for token in re.findall(r"\{[^{}]*\}", word):
        if token not in PLACEHOLDERS:
          return None, f"command token {token} is not one of {' '.join(PLACEHOLDERS)}"
    return tuple(value), ""
  if field == "agents":
    if value != "sr2":
      return None, 'agents must be "sr2"'
    return value, ""
  if field == "inject":
    if value not in INJECT:
      return None, 'inject must be "argv", "paste" or "none"'
    return value, ""
  if field == "inject_flag":
    if not isinstance(value, str) or not value.strip():
      return None, "inject_flag must be a non-empty string"
    return value, ""
  # idle, question, busy
  if not isinstance(value, str):
    return None, f"{field} must be a regex string"
  try:
    pattern = re.compile(value)
  except re.error:
    return None, f"{field} must compile as a Python regex"
  return pattern, ""


PLACEHOLDERS = ("{work_id}", "{session_id}", "{agent}")

# Dispatch-slot beads carry this label and a fixed ID that many unrelated
# launches share (gmap-158).
DISPATCH_SLOT_LABEL = "gmap:pinned"


def session_id(record):
  """gmap-158: the record ID, so an ordinary bead's session resumes; on a
  dispatch-slot bead the ID plus a per-launch suffix, so each launch gets its
  own harness session instead of replaying unrelated ones."""
  work_id = str(record["id"])
  if DISPATCH_SLOT_LABEL not in record.get("labels", ()):
    return work_id
  return f"{work_id}-{time.strftime('%Y%m%dT%H%M%S', time.gmtime())}-{secrets.token_hex(3)}"


def argv(harness, record, agent=None):
  """FR 10: the harness's command with `{work_id}` replaced by the record ID,
  `{session_id}` by session_id(record) (one value per launch) and `{agent}` by the chosen agent in every element.  The record ID lives
  under "id", the key sessions.launch and native_command already read.  The
  roster rules and the PATH check belong to sessions.launch, not here, so a
  `{agent}` placeholder with no agent chosen stays an error rather than
  silently launching without one."""
  work_id = str(record["id"])
  words = list(harness["command"])
  session = None
  if any("{session_id}" in word for word in words):
    session = session_id(record)
  for index, word in enumerate(words):
    words[index] = word.replace("{work_id}", work_id)
    if session is not None:
      words[index] = words[index].replace("{session_id}", session)
    if "{agent}" in word:
      if agent is None:
        raise ValueError("launch: agent must be supported")
      words[index] = words[index].replace("{agent}", agent)
  return words
