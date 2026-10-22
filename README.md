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
