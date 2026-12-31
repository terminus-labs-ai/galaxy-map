# Galaxy Map

A terminal cockpit for running several coding agents at once, Claude Code, Codex, [Hermes Agent](https://github.com/NousResearch/hermes-agent) or any other terminal agent, each bound to a task in your [Beads](https://github.com/gastownhall/beads) tracker.

`gmap` opens a tmux session with a sidebar listing the work you picked. Each row is a bead; selecting it shows that bead's own agent terminal on the right, so you can switch between agents in one keystroke while the others keep running. The sidebar shows which agents are working, idle, waiting or asking you something.

It is for people who already use Beads and run more than one agent session in parallel. Galaxy Map never runs tasks for you: it starts native terminals, shows their state and leaves the work to you and the agent.

![Galaxy Map: the work list on the left, a live Claude Code session for the selected bead on the right](https://raw.githubusercontent.com/terminus-labs-ai/galaxy-map/main/docs/screenshot.png)

## Quickstart

Requires Python 3.12+, [Beads](https://github.com/gastownhall/beads) (`bd`), tmux, [uv](https://docs.astral.sh/uv/) and at least one agent CLI (`claude`, `codex`, `hermes` or your own) on PATH. Linux and macOS. Claude Code, Codex, OpenCode 2.x and Spectre work out of the box; Hermes takes one config table ([Example: Hermes Agent](#example-hermes-agent)).

~~~bash
uv tool install galaxy-map   # or: pipx install galaxy-map
cd <your-tracker-root>   # the folder that holds .beads
gmap
~~~

Install it as a tool rather than through `uvx`: the activity hooks store gmap's path, and a `uvx` path breaks when uv prunes its cache (see [Activity hooks](#activity-hooks)). To upgrade, run `uv tool upgrade galaxy-map`.

## Setup

Run gmap on the tracker host from a root containing a real .beads directory.

Like bd, gmap uses `BEADS_DIR` as the Beads client directory when it is set and non-empty, and the root's own `.beads` otherwise. It must be a real directory, not a symlink. gmap passes it to bd as `--db` and verifies bd reports it as the effective directory; no other `BEADS_*` or `BD_*` variable reaches bd. `BEADS_DIR` applies to every root, as it does for bd.

For development, install from a clone instead:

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

## Agent skill

`skills/galaxy-map-ops` teaches a coding agent to use gmap: start and check sessions, emit `gmap://start/` launch links, and dispatch a new session from a request such as "fire a new gmap session for ...".

Claude Code (as a plugin from this repository's marketplace):

~~~text
/plugin install galaxy-map --marketplace terminus-labs-ai/galaxy-map
~~~

On older Claude Code versions, run `/plugin marketplace add terminus-labs-ai/galaxy-map`, then `/plugin install galaxy-map@galaxy-map`.

Codex or any other harness that reads Agent Skills folders: copy the folder into its skills directory, for example:

~~~bash
git clone --depth 1 https://github.com/terminus-labs-ai/galaxy-map.git /tmp/galaxy-map
cp -r /tmp/galaxy-map/skills/galaxy-map-ops ~/.codex/skills/
~~~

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
gmap launch <text>
~~~

`gmap launch` starts a bead's session from a `gmap://start/` link, from any directory; see [Launch links](#launch-links).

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
systemd-run and systemctl get the user bus spelled out (`XDG_RUNTIME_DIR`, default
`/run/user/<uid>`, and `DBUS_SESSION_BUS_ADDRESS`, default `unix:path=<that dir>/bus`;
values already set win), so gmap also starts work when it runs outside a login
session: from a system service, a web terminal, or a tmux server one of those
started. That directory exists only while the user is logged in or has
lingering enabled (`loginctl enable-linger <user>`); without it every start fails
with `Failed to connect to user scope bus`.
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
All mode omits closed work without a session. The refresh reads skip closed
records too, except selected ones that still have a session in this root.
The choice is not persisted. An empty active list shows `No active work. a: show / open`;
n still opens the picker and launches work from that empty list.

The sidebar shows a flat work list across topics. Each row has a ten-cell gray
topic name, session and bead icons, a gray short ID, a bold title and an optional
gray reason. Long topic names and titles end with an ellipsis. Matching IDs drop
the manifest's id_prefix followed by a hyphen, or the project label slug when
id_prefix is absent. Other IDs remain complete.

Question sessions sort first, then Unknown and Exited, then Running, then Idle
sessions, then in_progress or hooked work, then other work, then closed work. Each tier sorts by updated_at
newest first (missing timestamps last), then full ID. Rows labelled gmap:pinned
sort first within their tier, and pinned rows with no session sort directly
below the live rows. gmap never writes the label: Diego sets it with `bd update
<id> --add-label gmap:pinned`. Refresh keeps the selected record when it
remains in the list.

Session icons: ▶ Running (green), □ Idle (yellow), ! Question (red),
⧗ Waiting (cyan: the turn ended with only shells or monitors in the background), ■ Exited (yellow),
· Not started (gray), ? Unknown (red). Bead icons: ○ open, ◐ in_progress
(cyan), ● blocked (red),
‖ deferred (gray), ✓ closed (gray), ▪ pinned, ◇ hooked (cyan), - other (gray).
A ⚑ in the row's first cell marks priority: red P0, yellow P1 (⚐ on a
monochrome terminal); P2 and below leave it blank.
Gray uses color 8 on terminals with at least 16 colors, otherwise dim text.
Monochrome terminals retain the glyphs, bold titles and reverse selection.
Shortcut keys are green when colors are available. Press ? for the keys panel
and icon legend.

| Key (sidebar focused) | Action |
|---|---|
| Up/Down or k/j, mouse click | Select a record and show its terminal |
| Mouse wheel | Scroll the sidebar list and the agent window; on the selected row without a session in the right pane, open and close that bead's card |
| Enter | Focus the native terminal |
| c / x / s | Start Claude / Codex, or choose a Spectre agent; the session takes the focus (not while a paste briefing is pending) |
| n | Pick a topic and work record, then a harness |
| w | Toggle the warmup briefing for this sidebar run (the title shows `w Warmup: ON` or `OFF`) |
| r | Refresh the tracker and manifests |
| a | Cycle active sessions → show (all gmap:show work) → open: first-level open beads of the whole ledger (children of a root such as an area epic, and lone beads; no roots, no subtasks), grouped by topic (named once per group, unfiled last), then by status (in progress, blocked, open, deferred), then by ID |
| h | Hide the selected row unless its session is Alive |
| v | Read the selected bead in the right pane (no session) |
| / | Search by id or title across the whole ledger; Enter keeps the filter, Esc clears it |
| → / ← | Show or hide the selected bead's children (one level) under it: a row with children shows ▸ in the topic column's last cell, ▾ when open. Only non-closed children list, sorted by status, then ID; a child with a session shows its state. ← from a child closes its parent's list |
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

Beads also change outside the sidebar: an agent closes its bead, an intake
triages one, you edit one in a shell. So the tracker is also re-read whenever
a session's turn ends, that is, a live session whose activity was running
turns idle or question, or exits; the `Stop` hook in
[Activity hooks](#activity-hooks) is what reports a turn's end. To also catch
changes made outside sessions, set `tracker_seconds` under `[sidebar]` (for
example 30) for a background re-read on that cadence; it is off by default.

When a newer gmap is available, the main title ends with
` · Update: <quit key>, gmap` after the warmup segment — quit the sidebar and
run `gmap` to pick it up. The sidebar records its running build at startup,
compares it each `reconcile_seconds` with the build the `gmap` on PATH runs,
and also contacts servers on its own: for a git install it asks the
repository's origin, and for an index (PyPI) install it asks pypi.org for the
newest release — each `update_check_seconds` (default 900 seconds) on a
background thread. Set `update_check_seconds` under `[sidebar]` to change
that cadence, or `0` to stop both network calls; the local installed check
keeps running either way. Development runs (an editable install, the test
suite) never check, a failed check stays silent, and gmap never restarts
itself.

Press h to remove only gmap:show from a Not started, Exited or Unknown row.
The row leaves the list at once and the write runs in the background; writes
run one at a time in the order you made them, and the list refreshes after
each. Alive sessions refuse hiding. A failed write is not retried: its row
returns and the error shows in red (after the picker, keys panel or close
prompt closes, when one is open). Hiding leaves native sessions, panes,
processes and history intact. Select the bead again through the picker to
restore its row.

The bead's card is what the right pane shows for a row without a session: a
band colored by status (id, status, priority, type, area, age), a box with the
title, author, assignee, parent, last update, tags and the latest comment, a
line saying there is no agent session and which keys start one, then the
description (and close reason), notes, the conversation (each comment with
its author and time) and a timeline of tracker events from `bd history
--events`, grouped by minute and actor, with gmap's own labels left out. The
card is read by `python -m gmap.card` from `bd show`, `bd comments` and `bd
history`, rooted and read-only like every other tracker read, in the pane's
process (the sidebar itself reads nothing), and shown in `less` (`less` must
be on PATH) with mouse-wheel scrolling.

Press v to focus the card: arrows, PgUp/PgDn, `/` search and the wheel work at
once, and its prompt line says so. q (or Esc Esc, where `less` supports
`--lesskey-content`) closes it and returns focus to the sidebar. The mouse wheel
opens and closes the card too: a wheel event over the selected row while the
pane shows its fallback details opens the card, and a wheel event over that same
row while the card shows closes it and puts the details back; a wheel over the
card itself stays `less`'s scrolling, and a row whose session is in the pane
keeps the wheel for the list. On a row with
a session, v shows the card in place of the terminal, its line names the
session's agent and state (`Claude session: Idle`), and q puts the terminal
back. Reading starts no session, writes no label and changes nothing in the
tracker. A read stays while that row stays selected (refreshes keep it) and
gives way when you select another row or start a harness; Enter refocuses it.
In the picker's harness step, v reads the chosen record before you decide to
launch it: q returns to that step, where c or x launches it, and Esc out of the
step closes the read.

The open view and a search also list beads without `gmap:show` (read once on
entering them, then on every refresh while they last). c or x on such a row
adds `gmap:show` and launches, as the picker does; v reads it without either.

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
a durable task (assigned per [tracker] assignee, unassigned by default) with the topic label, gmap:show and gmap:session,
then offers the harness keys. During the tracker migration, a `topic:<name>`
topic label also carries the matching `project:<name>` compatibility label on
created records (already-present labels are never duplicated). Esc or an empty title returns without creating.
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

The right pane shows the selected work's session when it has one. When it has none (or its session state is Unknown), the pane shows that bead's card (above). The pane's fallback, run when the card is closed with q or `less` is missing, is the plain details from the records the sidebar already holds: ID, title, status, opened and updated times, assignee and a notes summary (the latest notes paragraph, cut to 300 characters), followed by the start hint. The pane follows the selection, not the mouse pointer.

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

### Tracker: `[tracker]`

A record created from the picker (`+`) is assigned per `[tracker] assignee` in `~/.config/gmap/config.toml` (or `$XDG_CONFIG_HOME/gmap/config.toml`):

~~~toml
[tracker]
assignee = "diego"
~~~

- Unassigned is the default: with no config file, no `[tracker]` table or no `assignee` key, the create passes no `-a` and the record has no assignee.
- The value is passed to `bd create -a` unchanged, and the file is read fresh at each create, so an edit applies to the next create without restarting the sidebar.
- An invalid config fails the create before any tracker write, through the usual create-failure path (the starting row is removed, nothing launches, the error shows in red): `tracker config: cannot parse <path>` for a file that is not valid TOML, and `tracker config: invalid assignee in <path>` when `tracker` is not a table or `assignee` is not a string, is empty or is whitespace only.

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

gmap ships four built-in presets: `claude`, `codex`, `spectre` and `opencode`. A bare
table enables a preset with its default fields:

~~~toml
[harness.claude]
[harness.codex]
[harness.spectre]
[harness.opencode]
~~~

The first three give exactly the behavior of earlier versions: keys `c`, `x`,
`s`; commands `claude`, `codex`, `sr2-spectre`; the built-in activity patterns.

`opencode` (key `o`) needs OpenCode 2.x and runs `opencode --standalone`, a
private server per session. With OpenCode's shared server, a prompt passed at
launch can reach a folder before its config has loaded, and the session then
opens on a model you did not configure; the shared server also keeps the
environment of the client that started it. To use it anyway, set
`command = ["opencode"]`. For Question and Waiting states, install the
[OpenCode plugin](#opencode).

### Fields

Each `[harness.<name>]` table may set these fields:

| Field | Type | Required | Description |
|---|---|---|---|
| `key` | single printable character | new harnesses | The sidebar key that starts this harness. Preset defaults: `c` (claude), `x` (codex), `s` (spectre). |
| `command` | non-empty list of strings | new harnesses | The argv to launch. Supports `{work_id}`, `{session_id}` and `{agent}` placeholders. `{session_id}` is the bead ID, or for a `gmap:pinned` dispatch-slot bead the bead ID plus a per-launch suffix, so each launch gets a fresh harness session. Preset defaults: `["claude"]`, `["codex"]`, `["sr2-spectre", "--agent", "{agent}", "--session-id", "{session_id}"]`. |
| `label` | non-empty string | no | Display name in the sidebar. Defaults to the harness name with its first letter capitalized. Preset defaults: `Claude`, `Codex`, `Spectre`. |
| `agents` | `"sr2"` | no | Enables the agent chooser and `{agent}` substitution. Only value: `"sr2"` (discovers agents from `$SR2_HOME/agents`). Preset default: `None` except Spectre (`"sr2"`). |
| `idle` | regex string | no | The waiting-for-input pattern. When it matches the screen or its bottom non-blank line, the session shows Idle. Without it, the session stays Running. |
| `question` | regex string | no | Matches the input-prompt line for Question detection: the last output block above the matched line is checked for a short question ending in "?". |
| `busy` | regex string | no | A busy-marker pattern. When it matches anywhere on screen, the session stays Running even if `idle` matches (a veto against false Idles). |
| `inject` | `"argv"`, `"paste"` or `"none"` | no | How a fresh start hands over the [warmup briefing](#warmup-briefing). Preset defaults: `"argv"` (claude, opencode), `"none"` (codex, spectre). A new harness defaults to `"none"`. `"paste"` needs an idle pattern (the preset's or `idle`). |
| `inject_flag` | non-empty string | no | With `inject = "argv"`, the option placed before the briefing, for a harness that takes its first prompt through a flag. A launch without a briefing omits it. Preset default: `"--prompt"` (opencode), none elsewhere. |

A preset table merges field by field: each field it names replaces the
preset's field, and every other field keeps the preset's value. A new name
(like `devin`) requires at least `key` and `command`.

### Example: Devin

~~~toml
[harness.devin]
key = "d"
command = ["devin", "--"]
idle = "^devin> $"
inject = "argv"
~~~

This gives Devin the key `d` and the command `devin --`. With `inject = "argv"`, a fresh start appends the [warmup briefing](#warmup-briefing) (and a [launch link](#launch-links)'s prompt) as the final argument, after the trailing `"--"`, so it becomes Devin's initial prompt. The `idle` pattern matches when the screen's bottom line is the Devin prompt. Until you tune `idle` against your live panes, Devin rows always show Running (the default when no `idle` is set or the pattern never matches).

### Example: Hermes Agent

[Hermes Agent](https://github.com/NousResearch/hermes-agent) has no built-in preset, so add one table to `~/.config/gmap/config.toml`:

~~~toml
[harness.hermes]
key = "e"
command = ["hermes"]
~~~

That is enough: press `e` on a row to start Hermes on that bead, or run `gmap start <work-id> --harness hermes`. Without an `idle` pattern, Hermes rows always show Running.

To get Idle and Question states and a warmup briefing, add a prompt pattern and paste injection. Hermes's `-q` flag runs one query and exits, so the briefing is pasted into the interactive session instead of passed as an argument:

~~~toml
[harness.hermes]
key = "e"
label = "Hermes"
command = ["hermes"]
idle = "^> ?$"      # Hermes's input line; check it against your own pane
inject = "paste"    # needs the idle pattern above
~~~

The `idle` value is a starting point taken from Hermes's documented layout, not tested against every Hermes version or theme. If rows stay Running while Hermes waits for you, open the pane, look at its bottom line and adjust the regex. To use `h` as the key instead, remap hide first (see [Key remapping](#key-remapping)).

### Key remapping

The sidebar's single-character actions are remappable through a `[keys]` table
in the same config file:

| Action | Default key | Meaning |
|---|---|---|
| `down` | `j` | Move selection down |
| `up` | `k` | Move selection up |
| `refresh` | `r` | Refresh the tracker and manifests |
| `new` | `n` | Open the picker |
| `active` | `a` | Cycle active / show / open view |
| `hide` | `h` | Hide the selected row |
| `quit` | `q` | Quit the sidebar |
| `help` | `?` | Toggle the keys panel |
| `confirm` | `y` | Confirm the close prompt |
| `create` | `+` | Create a new record |
| `warmup` | `w` | Toggle the warmup briefing for this sidebar run |
| `view` | `v` | Read the bead in the right pane |
| `search` | `/` | Search the ledger by id or title |
| `default` | `D` | Choose the [default harness](#default-harness) |
| `restore` | `u` | Open the restore list after a reboot |

Arrows, Enter, Esc, Ctrl-d and the mouse are fixed and cannot be remapped.

Example — free `h` for a harness:

~~~toml
[keys]
hide = "H"

[harness.hermes]
key = "h"
command = ["hermes"]   # see Example: Hermes Agent for the full table
~~~

### Quick start: `[quick.<name>]`

A quick entry binds one key on the work list to "create a record here and
start on it". The key creates a record in the entry's topic and starts the
entry's harness on it, with warmup and the entry's prompt. The row shows at
once, selected, and the session takes the focus, so the agent can ask its first
question. Entries are named freely, and each needs its own key.

~~~toml
[quick.new]
key = "+"                    # required; free on the work list (+ creates only inside the picker)
topic = "inbox"              # required; folder with a .gmap.yaml, relative to the root
harness = "claude"           # optional; a configured harness without an agent roster (default: the default harness)
label = "New"                # optional; Keys panel text (default: the name, capitalized)
title = "New (describing…)"  # optional; the record's title until the agent rewrites it
type = "task"                # optional; bd issue type
assignee = "me"              # optional; default: [tracker] assignee, else unassigned
labels = ["needs-triage"]    # optional; added to the topic label, gmap:show and gmap:session
prompt = """
Ask me what this is about, then rewrite the title and description.
"""                          # optional; at most 4000 characters
~~~

The record gets the topic's label, `gmap:show`, `gmap:session` and `labels`.
Something that sweeps the topic (a triage bot, say) can recognize records a
session is still working on by `gmap:session`. An invalid entry, or one whose
key is already bound to an action or a harness, is skipped with a warning.

### Default harness

A quick entry without `harness` starts the default harness. Press `D` on the
work list to choose it: move and press Enter, or press the harness's key. The
footer marks it with `*`. The choice is saved in
`$XDG_STATE_HOME/gmap/default-harness` (default `~/.local/state`) for every
root on the machine. To set it in the config instead:

~~~toml
[defaults]
harness = "opencode"
~~~

The order is: the entry's own `harness`, the choice made with `D`,
`[defaults]`, then the first configured harness. A harness with an agent
roster cannot be the default. A saved choice that is no longer configured is
ignored.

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

State may be stale — run `bd show {bead_id}` to verify and confirm your plan before acting.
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
| `"argv"` | The briefing is appended to the launch argv as one final element. For Claude this is its interactive positional prompt, so the session starts working on it at once. With `inject_flag`, that option comes right before it. | claude, opencode |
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

## Launch links

A launch link starts a bead's gmap session from one line of text. An agent ends its reply with the link; a double-click on it in tmux, or a click in a browser or note through a URL handler, runs `gmap launch` on it. The session starts with the warmup briefing plus the link's prompt and shows in the sidebar. gmap never edits `~/.tmux.conf` and installs no handler by itself: the binding and installers below are yours to add.

### The link

~~~text
gmap://start/<alias>/<bead-id>?harness=<name>[&agent=<name>][&prompt=<slug>|&text=<url-encoded text>]
~~~

- `<alias>` names a tracker root in `[roots]` (below); `<bead-id>` is a record in that tracker.
- `harness` is required and names a configured harness. `agent` passes through as `gmap start --agent` does.
- `prompt=<slug>` reads the prompt from `<prompt_dir>/<slug>.txt`; the slug matches `^[a-z0-9][a-z0-9-]{0,63}$`. `text=` carries the prompt in the link, percent-encoded (`%20` for a space; `+` stays a plus). Both are optional, and a link carries at most one of them.
- An unknown or repeated query key, or one without a value, fails the launch.
- The prompt, from either source, must be valid UTF-8, non-empty after trimming and at most 4000 characters.

`gmap launch <text>` takes exactly one argument: a bare link or any text holding one, such as a whole terminal line. It uses the first `gmap://start/` in the text; the link ends at the first whitespace, quote, backtick, angle bracket, parenthesis or square bracket. Quote the argument in a shell, since `?` and `&` are shell characters. The working directory does not matter: the root comes from the alias.

~~~bash
gmap launch 'gmap://start/vault/gmap-901?harness=devin&prompt=gmap-901-start'
gmap launch 'Next: gmap://start/vault/gmap-903?harness=claude&text=Finish%20the%20README'
~~~

### Configuration: `[roots]` and `[launch]`

Both tables live in the same `~/.config/gmap/config.toml` (or `$XDG_CONFIG_HOME/gmap/config.toml`) and are read fresh on each launch.

~~~toml
[roots]
vault = "~/git/obsidian"
other = "~/git/<another-tracker-root>"

[launch]
prompt_dir = "~/artifacts/copy"   # optional; this is the default
~~~

- `[roots]` maps each alias (`^[a-z0-9][a-z0-9-]{0,63}$`) to an absolute tracker root, `~` expanded, that holds a real `.beads` directory. It has no default. An unknown alias, a missing `[roots]` table or a path without a real `.beads` fails with a message naming the alias.
- `[launch] prompt_dir` is the directory `prompt=` slugs are read from: optional, absolute after `~` expansion, default `~/artifacts/copy`.

### What a launch does

1. **Checks first.** The link, the alias, the prompt, the harness (the registry) and agent (the roster), the bead's record in that tracker and the existing-session check all pass before any tracker write, request file or tmux change. A failure leaves everything as it was.
2. **Existing session fails.** A bead that already has an owned session, Alive or Exited, fails with `<bead> already has a session (<state>, <harness>); open with: gmap open <bead>`, naming the session's own harness, whatever harness or prompt the link names. Nothing is started, typed, labeled or selected; open the session and decide there what to tell it. An Unknown session fails with `tmux: uncertain launch; inspect owned pane before retry`.
3. **Selection.** A bead without `gmap:show` gets it, through the same write as `gmap select`. A closed bead fails with `launch: closed record` and gets no label. An Unfiled bead gets the label and then fails with `launch: Unfiled record`.
4. **Routing.** Without a sidebar for the bead's root, `gmap launch` starts the session itself, detached: `gmap start` with warmup on plus the prompt. It prints `gmap: started <bead> (<harness>); open with: gmap open <bead>`, and the session is in the sidebar's active list the next time it opens. With a sidebar open for that root (it holds the root's controller lock, so `gmap start` would be refused), the sidebar does the launch; see the handoff below.
5. **Delivery.** A fresh start delivers the warmup briefing, one blank line, then the prompt, through the harness's [`inject`](#delivery-inject): `"argv"` appends it as the final argument, `"paste"` pastes it once the harness is idle and presses Enter. With `inject = "none"` the session starts bare with the warning `launch: <harness> has no inject; prompt not delivered`. When the briefing cannot be built, the prompt is delivered alone. A link without a prompt launches exactly as `gmap start` does.
6. **Output.** On a start, `gmap launch` prints one `gmap: ` result line on stdout and exits 0. Any failure prints one `gmap: <reason>` line on stderr and exits 1. Warmup warnings go to stderr, as with `gmap start`. A detached `"paste"` launch waits out `[warmup] paste_wait` before it exits, as `gmap start` does.

Handoff to an open sidebar:

- `gmap launch` writes one request file (mode `0600`: bead, harness, agent and the resolved prompt) into the root's launch directory, `<tempdir>/gmap-<uid>/<root identity>.d/` (mode `0700`, beside the root locks). It creates no other file and needs no daemon.
- The sidebar checks that directory on every loop tick, claims each request by renaming it, and runs it through its own selection and start path. It first checks the existing session again (a session that appeared meanwhile fails the same way) and fails a bead that already has a starting row with `<bead> is already starting`, leaving the selection as it was; otherwise it selects the bead's row and starts it. It writes a result; `gmap launch` prints it (`gmap: started <bead> (<harness>)` on success) and removes both files. A paste then runs in the sidebar's refresh loop, and its warnings go to the sidebar status line.
- If the sidebar does not claim the request within `[sidebar] reconcile_seconds` (default 5), `gmap launch` removes it and routes once more: it launches detached when the sidebar has quit, and otherwise fails with `sidebar did not take the request; nothing launched`. A sidebar that quits after claiming a request without writing its result ends the launch with `sidebar quit before reporting; check: gmap status <bead>` (exit 1).
- A malformed request is removed, reported on the sidebar status line and never executed. A result whose `gmap launch` is gone is removed after one `reconcile_seconds` interval.

### tmux double-click

Add these lines to `~/.tmux.conf` and reload it with `tmux source-file ~/.tmux.conf`:

~~~tmux
%hidden GMAP_HERE='#{&&:#{m:*gmap://start/*,#{mouse_line}},#{!:#{m/r:^(tmux|ssh|mosh-client)$,#{pane_current_command}}}}'
%hidden GMAP_LAUNCH='tmux display-message "$(gmap launch #{q:mouse_line} 2>&1 | tail -n 1)"'
bind -n SecondClick1Pane if -F "$GMAP_HERE" { select-pane -t = } { send -M }
bind -n DoubleClick1Pane if -F "$GMAP_HERE" { run-shell -b "$GMAP_LAUNCH" } { select-pane -t = ; if -F '#{||:#{pane_in_mode},#{mouse_any_flag}}' { send -M } { copy-mode -H ; send -X select-word ; run -d0.3 ; send -X copy-pipe-and-cancel } }
~~~

`GMAP_HERE` is true when the clicked pane line contains `gmap://start/` and the pane is not running a nested client (`pane_current_command` is not `tmux`, `ssh` or `mosh-client`). A double-click on such a line runs `gmap launch` on the whole line (`#{mouse_line}`) in the background and shows its last output line, the result or the failure, as a tmux message. This also works in a pane whose program has turned on mouse reporting, such as a Claude Code session. In a pane running a nested tmux, ssh or mosh client, the click goes through to that client, so the innermost tmux, the one showing the line, runs the launch. Any other double-click runs the second block: what the double-click did before. Shown is tmux's default `DoubleClick1Pane` binding (tmux 3.8); print yours with `tmux list-keys -T root DoubleClick1Pane` and use its command there if it differs. The binding is the same on macOS and Linux. `run-shell` uses the tmux server's environment, so `gmap` must be on the PATH the tmux server started with.

The `SecondClick1Pane` binding keeps the second click of the double-click on a launch line away from a mouse-aware program: tmux only selects the pane. Every other second click goes to the program as before (`send -M`). The `%hidden` variables are config-file variables only; they do not enter the tmux environment. To share `SecondClick1Pane` with another double-click scheme, OR its condition in, for example `if -F "#{||:$OTHER_HERE,$GMAP_HERE}"`.

tmux keeps one `DoubleClick1Pane` binding per key table, and a later `bind` replaces an earlier one. To keep an existing binding for another scheme, nest it: the existing binding's whole `if -F ... { ... } { ... }` command becomes the gmap binding's second block. For an existing `bind -n DoubleClick1Pane if -F '#{m:*other://*,#{mouse_line}}' { run-shell -b 'other-handler #{q:mouse_line}' } { <default> }`, keep the two `%hidden` lines and the `SecondClick1Pane` binding above, and bind:

~~~tmux
bind -n DoubleClick1Pane if -F "$GMAP_HERE" { run-shell -b "$GMAP_LAUNCH" } { if -F '#{m:*other://*,#{mouse_line}}' { run-shell -b 'other-handler #{q:mouse_line}' } { select-pane -t = ; if -F '#{||:#{pane_in_mode},#{mouse_any_flag}}' { send -M } { copy-mode -H ; send -X select-word ; run -d0.3 ; send -X copy-pipe-and-cancel } } }
~~~

### URL handlers

A URL handler runs `gmap launch` with the URL when you click a `gmap://` link outside tmux, for example in a browser or a rendered note. From the repository checkout, in a shell where `gmap`, `bd`, `tmux` and the harnesses are on PATH, run the installer for your platform.

macOS:

~~~bash
contrib/url-handler/install-macos.sh
~~~

It builds `~/Applications/GmapLaunch.app` with `osacompile`: an AppleScript app whose `on open location` handler runs `gmap launch` with the quoted URL and shows the result line, or the failure, as a notification. Its `Info.plist` claims the `gmap` scheme (`CFBundleURLSchemes`) and sets `LSUIElement`, so it shows no Dock icon, and `lsregister -f` registers it with LaunchServices.

Linux:

~~~bash
contrib/url-handler/install-linux.sh
~~~

It writes the desktop entry `$XDG_DATA_HOME/applications/gmap-launch.desktop` (`XDG_DATA_HOME` defaults to `~/.local/share`) with `MimeType=x-scheme-handler/gmap;` and `Exec=<wrapper> <gmap path> launch %u`. The wrapper, `$XDG_DATA_HOME/gmap/gmap-url-handler`, runs that command, shows its output with `notify-send` when `notify-send` is on PATH, and exits with its status. `xdg-mime default gmap-launch.desktop x-scheme-handler/gmap` makes the entry the `gmap` handler, and `update-desktop-database` refreshes the entry cache when it is installed. Because the paths go into `Exec` unquoted, the installer refuses a gmap or data path holding anything but letters, digits and `/._+-`.

Both handlers:

- run the gmap the installer found on PATH, with the installer's PATH; rerun the installer after moving gmap, `bd`, `tmux` or a harness. Rerunning replaces the earlier app or entry;
- show the result when `gmap launch` exits: for a detached `"paste"` launch, after the paste or `[warmup] paste_wait`;
- take overrides from the environment: `GMAP_HANDLER_DIR` (the macOS app's directory, default `~/Applications`), `XDG_DATA_HOME` (Linux) and `GMAP_HANDLER_NO_REGISTER=1` (write the files without registering them).

To remove the macOS handler, run `/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -u ~/Applications/GmapLaunch.app` and delete the app. To remove the Linux handler, delete the desktop entry and the wrapper, then the `x-scheme-handler/gmap` line in `~/.config/mimeapps.list`.

## Activity hooks

Claude Code and Devin can report a session's activity (Running, Idle, Question) through their own lifecycle hooks instead of gmap reading the screen. Each hook runs `gmap hook <Event>`, which sets the `@gmap-activity` option on the calling pane when that pane is a gmap-owned session, prints nothing and exits 0. It never answers a prompt, approves a permission or blocks a tool. gmap never edits a harness's config file: you merge the hooks block yourself.

### Install

The file to edit is `~/.claude/settings.json`. Devin reads user-level hooks from the same file, so one block covers both harnesses.

1. Print the block:

   ~~~bash
   gmap hooks
   ~~~

   It prints a JSON object `{"hooks": {...}}` with entries for `SessionStart`, `UserPromptSubmit`, `PostToolUse`, `PostToolUseFailure`, `PermissionRequest`, `PreToolUse` (matcher `AskUserQuestion|ask_user_question`) and `Stop`. Every command holds the absolute, shell-quoted path of the gmap you ran; run `gmap hooks` again after moving your gmap install. It writes no file and works from any directory. Install gmap as a tool (`uv tool install galaxy-map`) rather than running it through `uvx`: a `uvx` gmap lives in uv's cache, and its path changes when the cache is pruned or the package is refreshed, which makes every hook fail silently. The tool's executable at `~/.local/bin/gmap` survives upgrades and cache prunes.

2. Merge its output into `~/.claude/settings.json`, keeping any hooks you already have. If the file has no `"hooks"` key, add gmap's `"hooks"` object as it is. If it has one, add each gmap event entry to that event's list, next to your existing entries for that event; do not replace the lists.

3. Verify: start a new Claude or Devin session from gmap, send it a prompt, then read the option on its pane (the pane ID is in `tmux list-panes -a -F '#{pane_id} #{session_name}'`):

   ~~~bash
   tmux show-options -pv -t <pane> @gmap-activity
   ~~~

   It prints `running`, `idle` or `question`. `invalid option: @gmap-activity` means no hook has written to that pane: the session predates the install, or the hooks did not run.

### OpenCode

OpenCode 2.x reports through a terminal UI plugin instead of the hooks block:

~~~bash
mkdir -p ~/.config/opencode/plugins/gmap
gmap hooks opencode > ~/.config/opencode/plugins/gmap/tui.js
~~~

Run it again after moving or upgrading gmap. Sessions opened afterwards report
Running, Idle, Question (a permission request, a question, or a reply that ends
by asking) and Waiting, and an interrupted turn shows Idle. Only the session on
screen and its subagents count. Without the plugin, gmap reads the screen:
Running, Idle and Blocked, but no Question or Waiting. To remove it, delete the
`gmap` folder.

### Behavior and limits

- Sessions started before installation keep screen-text detection until they are restarted: a harness reads its hooks when the session starts.
- Codex and spctr are unaffected: they keep screen-text detection.
- A reported `Running` or `Question` never hides a dialog. Once per refresh, gmap captures that pane's visible screen and checks it against its harness's blocked-dialog signature (the same signature screen detection uses, so an approval prompt, a choice picker and an MCP elicitation or form all count): a match shows ✋ Blocked, sorted with Question, and the warmup paste guard keeps out of it. No match — and a screen it cannot read — keeps the reported value; the capture never turns a row into a guess.
- A hook never reports Blocked, and hooks miss an MCP elicitation or form: only the screen check above can see one. A row reported `Idle` or `Waiting` is therefore not captured, so a dialog that appears on such a row shows once the next hook event makes it `Running` or `Question`.
- Stop: a turn whose last message ends in a short question (its last paragraph: at most 3 lines and 240 characters, no code, ending in `?`; trailing Markdown emphasis is ignored) shows Question, the same rule screen detection uses; any other finished turn shows Idle. Claude passes that message as `last_assistant_message`.
- Esc: Claude runs no hook when you interrupt a turn with Esc, so the row stays Running (`▶`) until you send the next prompt; if a dialog is on the screen meanwhile, the Blocked check above shows it.
- A Claude row stays Running after its turn ends while background subagents are still working.
- A Claude turn that ends with only background shells or monitors left (a build, a `tail`, a watch) shows Waiting (`⧗`): the session will wake by itself when they report, so it sorts with Running rather than Idle. A question at the end of the turn still shows Question.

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
