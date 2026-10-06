# Galaxy Map

Selected live Beads work and persistent native Claude Code or Codex terminals.
Run on the tracker host from a root containing a real .beads directory.

## Setup

Requires Python 3.12+, Beads, tmux and the installed native harnesses on PATH.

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
~~~

Select work with its existing gmap:show label and manifest membership label.
Galaxy Map reads the live tracker, including wisps, without changing records.
Duplicate or conflicting mappings are Unfiled and cannot launch. Symlinks and
nested tracker roots are excluded; invalid manifests produce warnings.

## Commands

~~~bash
cd <tracker-root>
gmap list
gmap start <work-id> --harness claude
gmap start <other-work-id> --harness codex
gmap open <work-id>
gmap status <work-id>
~~~

Open attaches the real native tmux terminal. Supply task context and answer setup
prompts there. Detach with native tmux Ctrl-b then d and open another record.
Start reuses existing owned terminals. Exit preserves pane output; it does not
close the record or restart the harness. Unknown ownership or uncertain launches
block open/start. No cleanup, resume or task execution is automated.

Status is Not started, Alive, Exited or Unknown. Alive describes process presence,
not activity or completion. Status prints retained output after native exit.
Default gmap lists selected work and command help. Refresh by listing again;
mapping changes leave existing owned terminals in their original folders.
Transient root locks live outside the tracker. GMAP_TMUX_SOCKET selects a tmux
socket for isolated use; ordinary invocation uses the normal native tmux server.

## Validation

~~~bash
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
~~~

Tests use temporary tracker/native substitutes and private tmux servers. The
installed CLI attachment test supplies its own PTY, user input and native detach.
No paid model turn is required. The persistent sidebar is a separate slice.
