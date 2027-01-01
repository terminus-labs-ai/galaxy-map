"""Harness lifecycle hooks: one event becomes one @gmap-activity pane option.

`gmap hook <Event>` runs inside a Claude or Devin hook, so it never prints,
never fails and reads nothing but its stdin and the calling pane's tags
(FR 1-3)."""

import json
import shlex
import subprocess
from pathlib import Path

from gmap import sessions

# FR 1: the events whose value does not depend on the stdin payload.
EVENTS = {
  "SessionStart": "idle",
  "UserPromptSubmit": "running",
  "PostToolUse": "running",
  "PostToolUseFailure": "running",
  "PermissionRequest": "question",
}
ASK_TOOLS = ("AskUserQuestion", "ask_user_question")
AGENT_TASK_TYPES = ("subagent", "workflow", "teammate")
WAIT_TASK_TYPES = ("shell", "monitor")  # The turn ended; these wake the session later.


def value(event, payload):
  """FR 1: the activity value for one event and its stdin payload, or None
  when nothing should be written.  Pure."""
  if event == "PreToolUse":
    return "question" if payload.get("tool_name") in ASK_TOOLS else None
  if event == "Stop":
    tasks = payload.get("background_tasks")
    if isinstance(tasks, list) and any(
      isinstance(task, dict) and task.get("type") in AGENT_TASK_TYPES for task in tasks
    ):
      return "running"
    if asks(payload.get("last_assistant_message")):
      return "question"
    if isinstance(tasks, list) and any(
      isinstance(task, dict) and task.get("type") in WAIT_TASK_TYPES for task in tasks
    ):
      return "waiting"
    return "idle"
  return EVENTS.get(event)


def asks(message):
  """A turn that ends by asking the user: the message's last paragraph passes
  the same short-question test as screen detection (FR 29).  Trailing
  Markdown emphasis (`**Proceed?**`) is ignored.  Pure."""
  if not isinstance(message, str):
    return False
  paragraphs = [p for p in message.strip().split("\n\n") if p.strip()]
  if not paragraphs:
    return False
  block = [line.rstrip().rstrip("*_`").rstrip() for line in paragraphs[-1].splitlines() if line.strip()]
  return sessions.question_block(block)


def emit(event, stdin_text, environ):
  """FR 1-3: parse stdin_text (non-object or invalid -> {}), compute value(),
  and write @gmap-activity on environ["TMUX_PANE"] when that pane carries a
  non-empty @gmap-work tag.  Swallows every error; never prints."""
  try:
    try:
      payload = json.loads(stdin_text)
    except Exception:
      payload = {}
    if not isinstance(payload, dict):
      payload = {}
    activity = value(event, payload)
    pane = environ.get("TMUX_PANE")
    if activity is None or not pane:
      return
    tag = subprocess.run(
      sessions.command("show-options", "-pqv", "-t", pane, "@gmap-work"),
      capture_output=True,
      text=True,
      timeout=10,
    )
    if tag.returncode or not tag.stdout.strip():
      return
    subprocess.run(
      sessions.command("set-option", "-p", "-t", pane, "@gmap-activity", activity),
      capture_output=True,
      timeout=10,
    )
  except Exception:
    pass


def block(executable):
  """FR 4: the {"hooks": {...}} object with shlex-quoted `<executable> hook <Event>`
  commands and the PreToolUse matcher."""
  hooks = {}
  for event in (*EVENTS, "PreToolUse", "Stop"):  # FR 1 table order.
    entry = {"hooks": [{"type": "command", "command": f"{shlex.quote(executable)} hook {event}"}]}
    if event == "PreToolUse":
      entry = {"matcher": "|".join(ASK_TOOLS), **entry}
    hooks[event] = [entry]
  return {"hooks": hooks}


def opencode_plugin(executable):
  """The OpenCode TUI plugin that reports through `<executable> hook <Event>`."""
  source = Path(__file__).with_name("opencode_plugin.js").read_text(encoding="utf-8")
  return source.replace('"@GMAP@"', json.dumps(executable))
