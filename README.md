# Galaxy Map

Selected live Beads work and persistent native Claude Code, Codex or Spectre terminals.
Run on the tracker host from a root containing a real .beads directory.

## Setup

Requires Python 3.12+, Beads, tmux and the installed native harnesses on PATH.
For Spectre, sr2-spectre must be on PATH.

~~~bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
~~~

Add .gmap.yaml in each work folder:

~~~yaml
version: 1
label: project:example
name: Example
description: Optional folder description
id_prefix: example # Optional; defaults to the project label slug
~~~

Select work with its existing gmap:show label and manifest membership label.
Galaxy Map reads the live tracker, including wisps. Its only tracker writes are
adding gmap:show, removing it when hiding a row, and creating session records;
it never changes status, assignee,
closure or other labels on existing records.
Duplicate or conflicting mappings are Unfiled and cannot launch. Symlinks and
nested tracker roots are excluded; invalid manifests produce warnings.

## Commands

~~~bash
cd <tracker-root>
gmap list
gmap select <work-id>
gmap start <work-id> --harness claude
gmap start <other-work-id> --harness codex
gmap start <spectre-work-id> --harness spectre
gmap start <other-spectre-work-id> --harness spectre --agent <discovered-name>
gmap start <work-id> --harness claude --no-warmup
gmap open <work-id>
gmap status <work-id>
~~~

Spectre agents are discovered from `$SR2_HOME/agents` (default `~/.sr2/agents`):
every `*.yaml` there is an agent, named by its file stem, except `base.yaml`,
the shared squadron config. The list is read fresh on each use, so adding an
agent file needs no restart. Without `--agent`, gmap launches `miranda` when
that file is present, otherwise the first agent in sorted order; it never
launches a name the directory does not hold. With no agent files, gmap prints
`spectre: no agents in <dir>` and launches nothing. Its session ID is the work
ID. Agent choice never changes tracker fields.

A fresh start hands the harness a warmup briefing about its bead when the harness's `inject` field asks for one (on for the Claude preset); `--no-warmup` launches bare. See [Warmup briefing](#warmup-briefing).

Open attaches the real native tmux terminal. Supply task context and answer setup
prompts there. Detach with native tmux Ctrl-b then d and open another record.
Start reuses existing owned terminals. Exit preserves pane output; it does not
close the record or restart the harness. Unknown ownership or uncertain launches
block open/start. No cleanup, resume or task execution is automated.

Status is Not started, Alive, Exited or Unknown. Alive describes process presence,
not activity or completion. Status prints retained output after native exit.
Without a terminal, default gmap lists selected work and command help. Mapping
changes leave existing owned terminals in their original folders.
Transient root locks live outside the tracker. GMAP_TMUX_SOCKET selects a tmux
socket for isolated use; ordinary invocation uses the normal native tmux server.

On Linux, start runs the harness in a systemd user scope (systemd-run must be
on PATH) capped by `memory_max` (default 6G) and `memory_swap_max` (default 0)
under `[scope]` in `~/.config/gmap/config.toml`, read fresh on each start;
close stops that scope after killing the tmux session.
`[scope]` limits apply on Linux only: on macOS, start never reads `[scope]`
and runs the harness directly with `GMAP_SESSION=<session name>` set.
On macOS, close reads the pane's descendants (`ps -axo pid=,ppid=`) and the
processes whose environment carries that marker (`ps -axE`) before killing the
tmux session, then sends them SIGTERM and, after about 2 s, SIGKILL; the status
line reports `swept N processes`, the PIDs still running, or `sweep failed`.
A start sweeps marked leftovers first and refuses to launch while one survives.
Known gap: `ps -E` hides the environment of Apple platform binaries (`/bin/sh`,
`/bin/sleep`, ...), so such a process that detached and whose parent already
exited is invisible to the sweep and keeps running.

## Sidebar

~~~bash
cd <tracker-root>
gmap
~~~

From a terminal, default gmap opens one tmux session for this root: a curses
sidebar on the left and the selected native terminal on the right. The right
pane is a native tmux client attached to the owned work session, so input and
processes stay native. Selecting another record shows its terminal; the others
keep running. Starts use the same operations as gmap start.

Each fresh sidebar starts in active mode, showing only Alive, Exited and Unknown
sessions. Press a to toggle all selected work; the header shows active or all.
All mode omits closed work without a session.
The choice is not persisted. An empty active list shows `No active work. a shows all`;
n still opens the picker and launches work from that empty list.

The sidebar shows a flat work list across topics. Each row has a ten-cell gray
topic name, session and bead icons, a gray short ID, a bold title and an optional
gray reason. Long topic names and titles end with an ellipsis. Matching IDs drop
the manifest's id_prefix followed by a hyphen, or the project label slug when
id_prefix is absent. Other IDs remain complete.

Question sessions sort first, then Unknown and Exited, then Running, then Idle
sessions, then in_progress or hooked work, then other work, then closed work. Each tier sorts by updated_at
newest first (missing timestamps last), then full ID. Refresh keeps the selected
record when it remains in the list.

Session icons: ▶ Running (green), □ Idle (yellow), ! Question (red),
■ Exited (yellow),
· Not started (gray), ? Unknown (red). Bead icons: ○ open, ◐ in_progress
(cyan), ● blocked (red),
‖ deferred (gray), ✓ closed (gray), ▪ pinned, ◇ hooked (cyan), - other (gray).
Gray uses color 8 on terminals with at least 16 colors, otherwise dim text.
Monochrome terminals retain the glyphs, bold titles and reverse selection.
Shortcut keys are green when colors are available. Press ? for the keys panel
and icon legend.

| Key (sidebar focused) | Action |
|---|---|
| Up/Down or k/j, mouse click | Select a record and show its terminal |
| Mouse wheel | Scroll the sidebar list and the agent window |
| Enter | Focus the native terminal |
| c / x / s | Start Claude / Codex, or choose a Spectre agent |
| n | Pick a topic and work record, then a harness |
| w | Toggle the warmup briefing for this sidebar run (the title shows `w Warmup: ON` or `OFF`) |
| r | Refresh the tracker and manifests |
| a | Toggle active sessions / all selected work |
| h | Hide the selected row unless its session is Alive |
| Ctrl-d | Close the selected row's tmux session after a y confirmation |
| ? | Toggle the keys panel and icon legend |
| q | Detach this frontend client and quit its sidebar |

Press r to refresh the tracker and re-read session state. Session state is also
reconciled in batched tmux reads every `reconcile_seconds` (default 5; set it
under `[sidebar]` in `~/.config/gmap/config.toml`), and after a launch; these
reads run no tracker command and never wait behind a running Refresh. A
failed reconciliation keeps the previous rows and shows the error, as a failed
Refresh does. While the topic picker, agent chooser, keys panel or close prompt
is open, automatic results are held and applied when it closes.

Press h to remove only gmap:show from a Not started, Exited or Unknown row.
The row leaves the list at once and the write runs in the background; writes
run one at a time in the order you made them, and the list refreshes after
each. Alive sessions refuse hiding. A failed write is not retried: its row
returns and the error shows in red (after the picker, keys panel or close
prompt closes, when one is open). Hiding leaves native sessions, panes,
processes and history intact. Select the bead again through the picker to
restore its row.

Press Ctrl-d on a row with a session to close it. The footer asks
`Close session for <work_id> · "<title>"?` (a long title ends in …) above
`[y] close / other cancels`; y closes, any other key or click cancels without
effect, and resizing the terminal keeps the prompt. Before killing, gmap re-verifies
that it owns the session and then runs tmux kill-session on that session only,
for Alive and Exited rows alike. A session that is gone or not owned is left
alone and the status line says why. The list refreshes after every attempt.
Closing never changes the tracker record.

Press n to list mapped topics by path. Enter opens the topic's open, in_progress,
blocked and deferred records, newest updated first; * marks selected records.
The picker opens at once: the record step shows `loading…` while the topic's
records are read in the background, then the records. A failed read returns to
the topic list and shows its error. Esc while loading returns to the topic
list, and the abandoned topic's records are never shown. Each picker step shows its own shortcuts in the footer, including + Create
when the record list is empty. Type an ID or title substring to filter,
Backspace to edit, j/k or arrows to move, and Enter to choose. In the record
filter, j/k, arrows, + and q are reserved for their actions; c/x/s/n/r/? remain
filter text. Press c or x to add gmap:show and launch the harness. Press s
to choose a Spectre agent, then confirm to add gmap:show and launch.

Choosing a harness closes the picker and shows the record's row at once as a
starting row: a gray `·` and gray `starting…`. It shows in the active view and
is selected; h and the harness keys refuse it. The label write runs in the
background behind earlier writes, and the session launches by the record's
full ID only after that write succeeds. The row becomes the live session row
on the next session read after the launch. A failed write is not retried: it
launches nothing, removes the starting row and shows its error in red. A
failed launch removes the starting row, keeps gmap:show and shows the launch
error. q while the write is pending shows `saving…`, lets the write finish and
launches nothing.

From either the work list or harness picker, s opens the agent chooser listing
the discovered roster in sorted order, with the default agent (miranda when
present, otherwise the first in sorted order) selected each time. Up/Down move
through the list, stopping at each end. Enter launches; Esc returns to the
originating screen without a launch or selection-label write; q quits. Choosing
another agent reuses an existing owned terminal without replacing its process.
Esc returns one step, or closes the topic list; q quits. A label error prevents
launch. After a successful label write, a launch error leaves the record selected:
retry with its ordinary harness key. gmap select adds the same label from the CLI
and prints the record's list line.

In the record list, press + to enter a title. All printable characters, including
q, are title text. Backspace edits it; Enter creates
a durable task assigned to diego with the topic label, gmap:show and gmap:session,
then offers the harness keys. Esc or an empty title returns without creating.
The harness keys show at once while the create runs in the background; a
harness chosen then shows a starting row that launches with the created ID once
the create succeeds. Esc at the harness step launches nothing, and the create
still completes. Creation errors prevent launch. A launch error keeps the new record selected;
retry with its ordinary harness key. Close or hide session records manually
with bd close or by removing gmap:show through bd.

Work-session names use `gmap-<bead-id>-<12-character-root-hash>`. The hash
keeps the same bead ID distinct across vault roots; tmux-unsafe ID characters
are percent-encoded. Existing owned sessions remain discoverable through their
pane ownership labels. Internal frontend and lock identities retain their names.

From the native terminal, return to the sidebar with the native tmux keys
Ctrl-b then ; (last pane), Ctrl-b then an arrow key, or a mouse click on the
sidebar. Inside the right pane, Ctrl-b Ctrl-b sends the prefix to the nested
work session. gmap sets only session options (mouse, and detach-on-destroy
when started inside tmux) on its own sidebar session and changes no key bindings.

A failed Refresh is shown in the sidebar and disables Start until a Refresh
succeeds; listed terminals stay selectable. The sidebar holds the root lock
while open, so gmap start and a second gmap for the same root are rejected.
A detached sidebar session is reattached instead. While a write is still
running, q shows `saving…` in the footer, ignores keys and quits once the write
completes; reads still running are abandoned. Quit first detaches its
frontend client, then closes the sidebar and its viewer, releases the lock and
leaves work sessions running. Extra frontend windows and their processes stay
intact. Reopening reuses a healthy sidebar, or creates a fresh sidebar window
when the old sidebar is gone or dead, without replacing surviving windows.
Multiple living sidebar windows or unverifiable state prevent recovery.

## Harness configuration

Galaxy Map's harnesses are configured in `~/.config/gmap/config.toml` (or
`$XDG_CONFIG_HOME/gmap/config.toml`). Each machine lists exactly the harnesses
it runs; adding a harness is a config edit, not a code change.

### Upgrade step

Configure your `[harness.*]` tables before pulling the update that introduces
this feature. Without them, gmap offers no harness: the sidebar placeholder
says `No harnesses configured: add [harness.<name>] to <config path>` and
`gmap start` refuses every name.

### Presets

gmap ships three built-in presets: `claude`, `codex` and `spectre`. A bare
table enables a preset with its default fields:

~~~toml
[harness.claude]
[harness.codex]
[harness.spectre]
~~~

This gives exactly the behavior of earlier versions: keys `c`, `x`, `s`;
commands `claude`, `codex`, `sr2-spectre`; the built-in activity patterns.

### Fields

Each `[harness.<name>]` table may set these fields:

| Field | Type | Required | Description |
|---|---|---|---|
| `key` | single printable character | new harnesses | The sidebar key that starts this harness. Preset defaults: `c` (claude), `x` (codex), `s` (spectre). |
| `command` | non-empty list of strings | new harnesses | The argv to launch. Supports `{work_id}` and `{agent}` placeholders. Preset defaults: `["claude"]`, `["codex"]`, `["sr2-spectre", "--agent", "{agent}", "--session-id", "{work_id}"]`. |
| `label` | non-empty string | no | Display name in the sidebar. Defaults to the harness name with its first letter capitalized. Preset defaults: `Claude`, `Codex`, `Spectre`. |
| `agents` | `"sr2"` | no | Enables the agent chooser and `{agent}` substitution. Only value: `"sr2"` (discovers agents from `$SR2_HOME/agents`). Preset default: `None` except Spectre (`"sr2"`). |
| `idle` | regex string | no | The waiting-for-input pattern. When it matches the screen or its bottom non-blank line, the session shows Idle. Without it, the session stays Running. |
| `question` | regex string | no | Matches the input-prompt line for Question detection: the last output block above the matched line is checked for a short question ending in "?". |
| `busy` | regex string | no | A busy-marker pattern. When it matches anywhere on screen, the session stays Running even if `idle` matches (a veto against false Idles). |
| `inject` | `"argv"`, `"paste"` or `"none"` | no | How a fresh start hands over the [warmup briefing](#warmup-briefing). Preset defaults: `"argv"` (claude), `"none"` (codex, spectre). A new harness defaults to `"none"`. `"paste"` needs an idle pattern (the preset's or `idle`). |

A preset table merges field by field: each field it names replaces the
preset's field, and every other field keeps the preset's value. A new name
(like `devin`) requires at least `key` and `command`.

### Example: Devin

~~~toml
[harness.devin]
key = "d"
command = ["devin"]
idle = "^devin> $"
~~~

This gives Devin the key `d` and the command `devin`. The `idle` pattern
matches when the screen's bottom line is the Devin prompt. Until you tune
`idle` against your live panes, Devin rows always show Running (the default
when no `idle` is set or the pattern never matches).

### Key remapping

The sidebar's single-character actions are remappable through a `[keys]` table
in the same config file:

| Action | Default key | Meaning |
|---|---|---|
| `down` | `j` | Move selection down |
| `up` | `k` | Move selection up |
| `refresh` | `r` | Refresh the tracker and manifests |
| `new` | `n` | Open the picker |
| `active` | `a` | Toggle active / all view |
| `hide` | `h` | Hide the selected row |
| `quit` | `q` | Quit the sidebar |
| `help` | `?` | Toggle the keys panel |
| `confirm` | `y` | Confirm the close prompt |
| `create` | `+` | Create a new record |
| `warmup` | `w` | Toggle the warmup briefing for this sidebar run |

Arrows, Enter, Esc, Ctrl-d and the mouse are fixed and cannot be remapped.

Example — free `h` for a harness:

~~~toml
[keys]
hide = "H"

[harness.hermes]
key = "h"
command = ["hermes"]
~~~

### Action-wins clash rule

When a harness key equals an action key, the action wins and the harness is
skipped at startup. The warning names the clash and how to fix it:

    keys: quit = "c" takes harness claude's key; claude skipped. Change [keys].quit or [harness.claude].key

If the action is at its default, the text says `the default for <action>`
instead of `[keys].<action>`.

### Warnings

Every invalid entry is skipped with one warning printed to stderr and shown
in the sidebar status line until the next refresh produces none. The rest of
the registry still loads. An entry is invalid when:

- its name does not match `^[a-z0-9][a-z0-9-]*$`;
- it has an unknown field or a field of the wrong type;
- `command` is not a non-empty list of strings;
- `key` is not a single printable, non-space ASCII character;
- `key` is bound to a sidebar action (the action wins);
- `key` is already used by an earlier harness in registry order;
- `idle`, `question` or `busy` does not compile as a Python regex;
- `agents` is present with a value other than `"sr2"`;
- `command` holds a `{...}` token other than `{work_id}` or `{agent}`, or
  holds `{agent}` without `agents`;
- `inject` is not `"argv"`, `"paste"` or `"none"` (`harness: <name>: inject must be "argv", "paste" or "none"`);
- `inject = "paste"` has no idle pattern (`harness: <name>: inject "paste" requires an idle pattern`).

A config file that cannot be parsed as TOML is a hard error naming the file.

### Notes

- Registry order: configured presets in preset order (claude, codex, spectre),
  then other harnesses sorted by name.
- A harness removed from config while running: its session stays visible and
  openable; only new launches are refused.
- Devin's Idle detection (`idle = "^devin> $"`) is untuned against live panes.
  Adjust the pattern to match your terminal's rendering of the Devin prompt.

## Warmup briefing

A fresh start can hand the harness a short briefing about its bead, so the agent begins with the record's context. The `[warmup]` table in the same config file shapes the briefing; each harness's `inject` field decides how it is delivered. The table is read fresh on each CLI invocation and on each sidebar refresh.

### The `[warmup]` table

| Field | Type | Default | Description |
|---|---|---|---|
| `prompt` | string | the default template below | The briefing template. |
| `paste_wait` | integer seconds | `30` | How long an `inject = "paste"` start waits for the harness to go idle. |

~~~toml
[warmup]
prompt = "Pick up {bead_id}: {bead_title}\n{bead_body}"
paste_wait = 45
~~~

No other field exists. Bad values warn and fall back, they never stop a launch:

- an unknown field: `warmup: unknown field <name>`, ignored;
- a `prompt` that is not a string: `warmup: prompt: expected a string; using default`;
- a `paste_wait` that is not an integer (booleans included): `warmup: paste_wait: expected an integer; using 30`;
- a `paste_wait` below 1: `warmup: paste_wait: <value> below 1; using 30`;
- a `warmup` value that is not a table: `warmup: table: expected a [warmup] table`, and every default applies.

### Default template

~~~text
New gmap session for {bead_id} — status: {bead_status}, assignee: {bead_assignee}.
{bead_title}
Labels: {bead_labels}
Body:
{bead_body}
Latest notes:
{bead_notes}

State may be stale — run `bd show {bead_id}` to verify, read the area's source NOW.md, and confirm your plan before acting.
~~~

### Tokens

Tokens take their values from the bd record gmap already loads (the `bd list --all --json` row); no extra bd call is made.

| Token | Record field | Rendering |
|---|---|---|
| `{bead_id}` | `id` | raw |
| `{bead_title}` | `title` | raw |
| `{bead_status}` | `status` | raw |
| `{bead_assignee}` | `assignee` | raw; empty when absent |
| `{bead_labels}` | `labels` | comma-joined; empty when none |
| `{bead_body}` | `description` | raw |
| `{bead_notes}` | `notes` | raw; empty when absent |

A missing or empty field renders as the empty string. An unknown `{...}` token stays verbatim in the briefing, with one warning `warmup: unknown token {bead_foo} left as-is` (once per sidebar run).

### Render rules

1. Label lines are judged on the template, never on the substituted record text, which is inserted as-is and never filtered.
2. A template line that is a bare label (matching `^[A-Z][A-Za-z ]*:$`, such as `Body:`) is dropped when the next template line holds at least one token and every token on it renders empty.
3. A template line that starts with such a label and otherwise holds only tokens and whitespace (`Labels: {bead_labels}`) is dropped when every one of its tokens renders empty. On the default template, a record without labels loses `Labels:`, one without a description loses `Body:`, and one without notes loses `Latest notes:`; with values present all three stay.
4. After substitution, consecutive blank lines collapse to one and leading and trailing whitespace is trimmed.
5. The briefing is capped at 2000 characters. A longer result is cut so that the text plus the trailing marker ``[truncated — run `bd show <bead_id>` for the full record]`` (on its own line) is at most 2000 characters.

### Delivery: `inject`

| Value | Delivery | Preset default |
|---|---|---|
| `"argv"` | The briefing is appended to the launch argv as one final element. For Claude this is its interactive positional prompt, so the session starts working on it at once. | claude |
| `"paste"` | After the pane starts, gmap polls it once per second. When the harness's idle pattern holds, gmap pastes the briefing into the pane (a tmux buffer and `paste-buffer -p`) and presses Enter. | — |
| `"none"` | No briefing. | codex, spectre, and every new harness |

For `"paste"`:

- If the harness does not reach idle within `paste_wait` seconds, one warning says `warmup: <harness> did not reach idle within <n>s; briefing not injected`, and the session keeps running.
- Opening or attaching to the pane before the paste cancels it silently. In the sidebar, pressing Enter to focus the pane cancels it; the sidebar's own right pane showing the session does not.
- A launch that fails pastes nothing.
- `gmap start` waits out the budget before it exits. In the sidebar, the refresh loop does the polling, so the sidebar stays responsive.

### Turning it off

- CLI: warmup is on by default. `gmap start <work-id> --harness <name> --no-warmup` launches bare. The CLI has no other toggle.
- Sidebar: press `w` (the `warmup` action, remappable under `[keys]`) on the main view, the picker's harness step or the agent chooser to flip warmup for the current sidebar run. The title line ends with ` · w Warmup: ON` or ` · w Warmup: OFF`, and the keys panel (`?`) shows a `w` line reading `Warmup: ON` or `Warmup: OFF`, each with the effective key. The help lines are unchanged. The state survives `r` and resets to ON each time the sidebar starts; it is never saved.

### Silent no-ops

- Only a fresh start gets a briefing. A start that reuses an existing session gets none, and no notice says so.
- With the sidebar toggle OFF or with `--no-warmup`, the launch is bare, silently.

### Failures

Building the briefing never blocks a launch. Any error while building it launches the harness bare with one warning, `warmup: <reason>; launched without briefing`. `gmap start` prints warmup warnings on stderr; the sidebar shows them in its status line.

## Activity hooks

Claude Code and Devin can report a session's activity (Running, Idle, Question) through their own lifecycle hooks instead of gmap reading the screen. Each hook runs `gmap hook <Event>`, which sets the `@gmap-activity` option on the calling pane when that pane is a gmap-owned session, prints nothing and exits 0. It never answers a prompt, approves a permission or blocks a tool. gmap never edits a harness's config file: you merge the hooks block yourself.

### Install

The file to edit is `~/.claude/settings.json`. Devin reads user-level hooks from the same file, so one block covers both harnesses.

1. Print the block:

   ~~~bash
   gmap hooks
   ~~~

   It prints a JSON object `{"hooks": {...}}` with entries for `SessionStart`, `UserPromptSubmit`, `PostToolUse`, `PostToolUseFailure`, `PermissionRequest`, `PreToolUse` (matcher `AskUserQuestion|ask_user_question`) and `Stop`. Every command holds the absolute, shell-quoted path of the gmap you ran; run `gmap hooks` again after moving your gmap install. It writes no file and works from any directory.

2. Merge its output into `~/.claude/settings.json`, keeping any hooks you already have. If the file has no `"hooks"` key, add gmap's `"hooks"` object as it is. If it has one, add each gmap event entry to that event's list, next to your existing entries for that event; do not replace the lists.

3. Verify: start a new Claude or Devin session from gmap, send it a prompt, then read the option on its pane (the pane ID is in `tmux list-panes -a -F '#{pane_id} #{session_name}'`):

   ~~~bash
   tmux show-options -pv -t <pane> @gmap-activity
   ~~~

   It prints `running`, `idle` or `question`. `invalid option: @gmap-activity` means no hook has written to that pane: the session predates the install, or the hooks did not run.

### Behavior and limits

- Sessions started before installation keep screen-text detection until they are restarted: a harness reads its hooks when the session starts.
- Codex and spctr are unaffected: they keep screen-text detection.
- Esc: Claude runs no hook when you interrupt a turn with Esc, so the row stays Running (`▶`) until you send the next prompt.
- A Claude row stays Running after its turn ends while background subagents are still working.

### Removal

Delete the gmap entries (the commands ending in `hook <Event>`) from `~/.claude/settings.json`, and the `"hooks"` key if nothing else is left in it. New sessions return to screen-text detection. A session that was already running keeps the last value its hooks wrote until it restarts, or until you clear it with `tmux set-option -p -u -t <pane> @gmap-activity`.

## Validation

~~~bash
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
~~~

Tests use temporary tracker/native substitutes and private tmux servers. The
installed CLI attachment test supplies its own PTY, user input and native detach.
No paid model turn is required. The sidebar terminal test runs default gmap in
a PTY against a private tmux server: keyboard and SGR mouse selection, native
input, focus return, resize, Refresh error, Quit, reopen and controller rejection.

Native SSH presentation check (manual, needs no model turn): ssh -t to the
tracker host, cd to the root and run gmap. Click two records, press Enter, type
in the native terminal, press Ctrl-b ; and resize the local window. Expect the
selection to follow clicks and keys, input to reach the native process and both
panes to resize. The automated test drives a PTY, not a real SSH client or
terminal emulator; record any manual run with its date and client.

Recorded run, 2026-10-07: a script drove ssh -tt from a Mac PTY into default
gmap on the tracker host, using fixture tracker/native substitutes and a private
tmux socket. tmux state showed key and SGR mouse selection, native input,
Ctrl-b ; focus return, resize with a 46-column sidebar, and Quit keeping both
work sessions and an unrelated one. No person viewed the screen, and no real
terminal emulator or native Claude/Codex was used.
