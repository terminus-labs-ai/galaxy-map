---
name: galaxy-map-ops
description: Operate Galaxy Map (gmap) as the cross-topic work-session board - list, select, start, launch (gmap:// links) and inspect native harness terminals (Claude Code, Codex, Spectre or any configured harness) bound to Beads work, and dispatch new sessions from a request ("fire a new gmap session for ...") or a dispatch slot. Load when asked to fire, start, dispatch, open, check or reconcile a work session, to add/hide a bead on the galaxy map, when the session's anchor bead describes itself as a dispatch slot, or when a response points at a bead as work to start (the Launch on demand line). Not for reading or closing beads (use bd directly) or for changing gmap itself.
---

# Galaxy Map operations

Galaxy Map (`gmap`) shows live Beads work across a tracker root and runs one managed native terminal (tmux) per work record. It is a board and launcher, not a task runner: it never runs turns, answers prompts, or closes work.

Repo: `github.com/terminus-labs-ai/galaxy-map` (install from PyPI: `uv tool install galaxy-map`; update: `uv tool upgrade galaxy-map`; the command is `gmap` in `~/.local/bin`). Its `README.md` is the reference for every command and config table. This skill is only about *using* it.

If a `LOCAL.md` sits next to this `SKILL.md`, read it before acting: it holds the installing workspace's own rules for gmap and wins where it differs from this skill.

## Prerequisites

- Run `gmap` on the box you are running on, unless the user asks for another box. Its sessions are tmux terminals on that box and the user's board shows that box's sessions; never reach for SSH to launch.
- Run from a tracker root containing a real `.beads` directory, one root per invocation. No ancestor/global tracker fallback. `gmap launch` is the exception: it takes the root from the link's alias and works from any directory on this box.
- Each mapped work folder carries a `.gmap.yaml` manifest (`version: 1`, `label: topic:...`, `name`, optional `description` and `id_prefix`).
- Requires Beads, tmux, and each configured harness command on PATH.
- Harnesses are configured per machine in `~/.config/gmap/config.toml` as `[harness.<name>]` tables; gmap offers no harness without one. `claude`, `codex`, `spectre` and `opencode` are presets (a bare table enables one); any other name, such as `devin`, needs at least `key` and `command`.
- `inject` (`argv`, `paste` or `none`) decides whether a fresh start hands the harness the `[warmup]` briefing and a launch prompt. A harness with `none` starts bare.

## Commands

```bash
cd <tracker-root>
gmap list                        # selected work + command help
gmap select <work-id>            # add gmap:show, print the record's list line
gmap start <work-id> --harness <name> [--agent <name>] [--no-warmup]
gmap open <work-id>              # attach the real tmux terminal
gmap status <work-id>            # Not started | Alive | Exited | Unknown
gmap launch '<text holding a gmap://start/ link>'   # any directory
gmap hooks                       # print the activity-hooks JSON block to merge by hand
```

`--agent` is valid only for a harness with `agents = "sr2"` (the `spectre` preset). Agents are discovered from `$SR2_HOME/agents` (default `~/.sr2/agents`); without `--agent`, gmap uses `miranda` when present, regardless of the bead assignee. The session ID is the work ID; agent choice never changes tracker fields. `gmap hook <Event>` is called by harness lifecycle hooks, never by an agent.

## Launch links

A launch link starts a bead's session with the warmup briefing plus an optional prompt, whether or not a sidebar is open for its root:

```text
gmap://start/<alias>/<bead-id>?harness=<name>[&agent=<name>][&prompt=<slug>|&text=<url-encoded text>]
```

- `<alias>` is the key in `[roots]` of `~/.config/gmap/config.toml` whose path is the bead's tracker root. Never emit a link into another root's tracker.
- `prompt=<slug>` reads `<prompt_dir>/<slug>.txt` (`[launch] prompt_dir`, default `~/artifacts/copy`); `text=` carries a short percent-encoded prompt. At most one of them; the prompt is at most 4000 characters.
- Quote the argument in a shell (`?` and `&`). Success prints `gmap: started <bead> (<harness>)`, plus `; open with: gmap open <bead>` when no sidebar took it, and exits 0. Any failure prints one `gmap: <reason>` line on stderr, exits 1 and changes nothing.
- A bead with an existing session (Alive or Exited) fails with `already has a session (...); open with: gmap open <bead>`: launch never types into an existing session. A closed bead fails; an Unfiled bead gets `gmap:show` and then fails.
- `launch: <harness> has no inject; prompt not delivered` means the session started bare.

## Launch on demand

It applies on macOS and Linux and needs `gmap` with launch links.

When a response points at a bead as work to start (a confirmed session start, a newly created bead, or "next: <bead>" at a session end), add one line right after the pointer, outside any code span:

```text
Launch: [gmap://start/<alias>/<bead>?harness=<h>&prompt=<slug>](gmap://start/<alias>/<bead>?harness=<h>&prompt=<slug>) or !gmap launch '<link>'
```

- `<link>` repeats the same link.
- `<alias>` is the bead's tracker root alias from the `[roots]` table in `~/.config/gmap/config.toml`. Use the alias whose path is the root of the workspace you are in; never emit a link into another root's tracker.
- `<h>` is the harness the user named for the work; otherwise the harness you are running in (Claude Code `claude`, Codex `codex`, OpenCode `opencode`, Spectre `spectre`, or any custom name) when `~/.config/gmap/config.toml` has a `[harness.<h>]` entry for it; otherwise omit the line.
- `prompt=<slug>` names a `<prompt_dir>/<slug>.txt` file you wrote holding the prompt; `text=<percent-encoded text>` carries a short prompt instead; omit both when there is no prompt, and never use both.
- The user clicks the link (with the URL handler from `contrib/url-handler` installed) or runs the command.
- Omit the line when the bead's tracker has no alias or the link would not fit on one line.

## Hard rules

- **Tracker writes:** gmap only adds/removes `gmap:show` and creates session records. Never expect or allow it to touch status, assignee, closure, or other labels. `gmap:show` is the selection label; select work through it or the manifest, hide rows by removing it.
- **Ownership:** start reuses existing *owned* terminals; unknown ownership or uncertain launches block open/start. Never kill or adopt tmux sessions gmap does not own (`gmap-<bead-id>-<root-hash>`); leave unrelated sessions, panes, files, and native histories alone.
- **One controller per root:** the sidebar holds the root lock while open, so `gmap start` and a second `gmap` for the same root are rejected. `gmap launch` hands its request to that sidebar instead.
- **Exit semantics:** an exited terminal preserves pane output; exiting does not close the record. `status` prints retained output after exit. "Alive" means the process is present, not that it is working.
- **No automation:** no cleanup, resume, or task execution is automated. Answer setup prompts in the attached terminal; detach with Ctrl-b d.
- `GMAP_TMUX_SOCKET` selects a private tmux socket for isolated/testing use; ordinary invocation uses the normal tmux server.

## "Fire a new gmap session for …"

This phrase (or "spin up", "kick off", "dispatch a session for") means: create or find the bead for that ask and launch a fresh gmap session on it now, with the ask as its prompt. Do not do the work here, do not ask for plan confirmation, and do not hand the user a launch link instead of launching. Follow [references/dispatch-slots.md](references/dispatch-slots.md), section *Direct dispatch requests*, then its Steps 1-7. One ask, one bead, one session.

## Typical agent flows

- *Launch a session for a bead:* confirm the bead is in this root's tracker, then `gmap launch` its link (works with or without an open sidebar). `gmap start <id> --harness <h>` works only when no sidebar holds the root. Report the result line. A prompt reaches the session only through the link's `prompt=` or `text=` on a fresh start.
- *Check on running work:* `gmap status <id>`; retained output comes from the owned pane, treat it as a snapshot.
- *Board says Unfiled:* duplicate or conflicting mappings cannot launch — fix or report the mapping, do not force a start.
- *Dispatch slot:* the session's anchor bead describes itself as a dispatch slot. Follow [references/dispatch-slots.md](references/dispatch-slots.md).

## When NOT to use

- Reading/closing beads: use `bd` directly.
- Changing gmap behavior: that is a code change in the gmap repo, not an ops task.

## Gotchas

- `gmap start` rejected with a root-lock error → the sidebar holds the one-controller-per-root lock → use `gmap launch`, which hands the request to the open sidebar, or close the sidebar first.
- Launch prints `already has a session (...)` → launch never types into an existing session, Alive or Exited → attach with `gmap open <bead>` instead.
- The prompt never reaches the started session → the harness has `inject = none` (it starts bare), or the link carried both `prompt=` and `text=` → check the harness table; carry at most one prompt form.
- The link launches against the wrong tracker → the `<alias>`'s `[roots]` path is not the bead's tracker root → emit links only into the current workspace's alias; a `launch: <harness> has no inject` notice means the session started without the prompt.
- `--agent` errors out → the flag is valid only for a harness with `agents = "sr2"` (the `spectre` preset), and agents come from `$SR2_HOME/agents`.
- `status` says Alive but nothing moves → Alive means the process exists, not that it works → attach with `gmap open` to look at the pane.
