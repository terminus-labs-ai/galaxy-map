# Dispatch slots

A dispatch slot is a placeholder bead whose description says it is one. Its session only routes: every prompt the user drops there becomes a bead in the right topic and a new gmap session that starts on the prompt. The user follows up in the new session.

Dropping a prompt in a slot is the user's instruction to create that bead and start that session. Do not confirm a plan first; this overrides the warmup's "confirm your plan before acting". Do not work on the ask itself.

## Project-specific inputs

The slot's tracker root is the project that holds the slot bead. Its own instructions (`AGENTS.md`, `CLAUDE.md` or similar) may supply:

- the bead-creation command, how to run it on this host, how its ID prefix is chosen and any labels it requires besides `topic:<topic>`;
- any Beads preflight to run before creating a bead;
- where scratch files go.

Follow them; this procedure never replaces them. Without such instructions, create beads with plain `bd create` and use a temporary directory for scratch.

## Direct dispatch requests

The same steps serve a direct request in any session: "fire a new gmap session for …", "spin up / kick off / dispatch a session for …". The request is the instruction to create the bead (or reuse its owner) and launch; do not confirm a plan first and do not work on the ask yourself. Differences from a slot:

- `<prompt>` is the text after "for", plus any detail the user gave for it in the same message.
- `<slot>` in file names, the description and the report header becomes `<origin>`: the current session's anchor bead ID, or `adhoc-<YYYYMMDDHHMM>` when the session has none.
- When the text names an existing bead ID, skip steps 1-4: confirm it is open in this root with `bd show`, then write the prompt (step 5, only if the user gave one beyond the ID) and launch it.
- Tracker root: the root of the workspace you are in. Harness and agent: the one the user names → use it; otherwise default to the session you are speaking from — its own harness, and for an sr2-agent harness its own agent via `--agent <you>`. "Launch a gmap session" with no agent named means the agent Diego is talking to; the `miranda` fallback is never a substitute. Ask which harness only when the current session has neither a harness table nor an agent identity.
- After reporting, return to the current session's own work.

## Handle here instead

- the user says so ("here", "don't dispatch").
- The message is about the slot or a dispatch just made (wrong topic, wrong harness, a failed launch). Fix it with the steps below and report.

A message with several unrelated asks gets one bead and one session per ask.

## Steps

Run commands from the slot's tracker root.

1. **Understand minimally.** From the prompt alone, name the outcome in a short imperative title (at most about 60 characters) and its subject. Use at most one quick read-only lookup (for example a ticket's title) and only when the subject is undecidable from the text. No investigation; the new session does that.
2. **Pick the topic.** List the Galaxy Map manifests and choose the most specific label that fits (a child topic over its parent):

   ```sh
   find . -name .gmap.yaml -not -path './.git/*' -exec awk '/^label: /{sub(/^label: /,""); l=$0} /^description: /{sub(/^description: /,""); d=$0} END{print l " | " d}' {} \;
   ```

   Only a label from this list starts a session; any other bead is Unfiled and `gmap launch` refuses it. If nothing fits even loosely, ask one question offering the two closest labels, recommended first. Never create a topic here.
3. **Check for an owner.** `bd search "<two or three keywords>" --status open`, plus `--desc-contains <key>` for a ticket key or URL in the prompt. When exactly one open bead owns the same outcome, add the prompt to it with `bd comments add <id> -f <file>` and launch it in step 6 instead of creating a bead. Otherwise create one and name a possibly related bead in its description.
4. **Create the bead.** Run the project's Beads preflight, if it names one. Write the description with your file tool to `<scratch>/dispatch/<slot>.md`, where `<slot>` is the slot bead's ID:

   ```
   Dispatched from <slot> on <YYYY-MM-DD>. Prompt, verbatim:

   <prompt>
   ```

   Create a `task` with the project's bead-creation command, label `topic:<topic>` plus any label the project requires, and `--body-file <scratch>/dispatch/<slot>.md`. Leave assignee, status, priority and due date at their defaults.
5. **Write the launch prompt.** With your file tool, write The user's prompt verbatim to `<prompt_dir>/dispatch-<slot>.txt` (`[launch] prompt_dir` in `~/.config/gmap/config.toml`, default `~/artifacts/copy`). A prompt over 4000 characters becomes the single line `The prompt is in this bead's description; start from it.`
6. **Launch.** Alias: the `[roots]` key whose path is this tracker root. Harness and agent: the one the user names → use it; otherwise the slot session's own harness, and for an sr2-agent harness its own agent (same default as *Direct dispatch requests*). Append `&agent=<agent>` to the link when the harness takes sr2 agents; ask only when neither harness nor agent is known.

   ```sh
   gmap launch 'gmap://start/<alias>/<bead-id>?harness=<harness>&prompt=dispatch-<slot>'
   ```

   Success prints `gmap: started <bead-id> (<harness>)`, with `; open with: gmap open <bead-id>` when no sidebar took the request. A `has no inject; prompt not delivered` warning means the session started bare; the prompt is still in the bead description.
7. **Report** in this form and wait for the next prompt:

   ```
   Session: <slot> — dispatch
   Where: <bead-id> (<title>) started in topic:<topic> on <harness>; open with `gmap open <bead-id>`
   Need from you: nothing
   ```

## Failures

- **No alias for this root:** report it with the bead ID and title, and give the prompt as a copyable block so the user can start the bead from the sidebar and paste it.
- **Existing session:** `gmap launch` names it. Report its `gmap open <bead-id>` line and give the prompt as a copyable block so the user can paste it there.
- **Any other launch error:** report the error line once, without retrying, and add the Launch line (see SKILL.md, *Launch on demand*) for the bead so the user can start it by hand.
- **Bead creation failed:** stop and report; never fall back to a raw `bd create` or another creation path the project forbids.

## Boundaries

- The slot bead stays open and carries no evidence, comments or status changes.
- Delete `<scratch>/dispatch/<slot>.md` after the bead exists.
