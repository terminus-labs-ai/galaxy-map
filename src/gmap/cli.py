"""Selected work and explicit native terminal commands."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from gmap import hook, links, mapping, sessions, sidebar, tracker, warmup

BUSY = "controller: another start or sidebar owns this root"
POLL = 0.05  # Seconds between the handoff's file and lock checks.


def held(root):
    """Launch links FR 7: whether a sidebar (or another start) holds the
    root's controller lock."""
    try:
        with sessions.controller(root):
            return False
    except ValueError as exc:
        if str(exc) != BUSY:
            raise
        return True


def handoff(root, link, prompt):
    """Launch links FR 7-8, 13-14: with the controller lock held, write one
    request for the sidebar, print the result it writes and remove both
    files; the exit code.  None when the lock is free, at first or once an
    unclaimed request is removed: the caller launches detached."""
    if not held(root):
        return None
    links.find(root, link.bead)  # FR 5: the bead exists before any request.
    wait = sidebar.reconcile_seconds()  # FR 13: read fresh, before any file.
    path = links.request(root, link.bead, link.harness, link.agent, prompt)
    deadline = time.monotonic() + wait
    while not links.claimed(path).exists():
        if time.monotonic() >= deadline:
            try:
                path.unlink()
            except FileNotFoundError:
                break  # Claimed meanwhile.
            if held(root):
                raise ValueError("sidebar did not take the request; nothing launched")
            return None
        time.sleep(POLL)
    # Claimed: like gmap start, no fixed limit; the result, or the lock's release.
    while (outcome := links.read_result(path)) is None:
        if not held(root):
            outcome = links.read_result(path)  # Written just before it quit.
            if outcome is None:
                links.remove(path)
                raise ValueError(f"sidebar quit before reporting; check: gmap status {link.bead}")
            break
        time.sleep(POLL)
    links.remove(path)
    ok, line = outcome
    print(mapping.text("gmap: " + line), file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def adopt(bead):
    """Give the draft session this runs in to an existing bead, and print the
    bead's warmup briefing, which the session started without."""
    pane = os.environ.get("TMUX_PANE")
    root, draft = sessions.draft_pane(pane)
    links.find(root, bead)
    links.check_session(root, bead)
    record = links.label(root, bead)
    sessions.adopt(root, draft, bead, pane)
    print(mapping.text(f"gmap: this session is now {bead}"))
    try:
        settings, warnings = warmup.load()
        brief, rendered = warmup.render(record, settings)
    except ValueError as exc:
        print(mapping.text(f"warmup: {exc}"), file=sys.stderr)
        return
    for warning in warnings + rendered:
        print(mapping.text(warning), file=sys.stderr)
    if brief:
        print("\n" + brief)


def main():
    parser = argparse.ArgumentParser(prog="gmap")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("list")
    commands.add_parser("select").add_argument("work_id")
    # Harness and agent names are read per invocation (the registry and the
    # roster), so any value is accepted here; sessions.native_command rejects
    # an unknown harness or an agent the roster does not hold (FR 9).
    for name in ("start", "open", "status"):
        command = commands.add_parser(name)
        command.add_argument("work_id")
        if name == "start":
            command.add_argument("--harness", metavar="NAME", required=True)
            command.add_argument("--agent", metavar="NAME")
            # FR 31: warmup is on by default; this launches a fresh session bare.
            command.add_argument("--no-warmup", action="store_true")
    commands.add_parser("adopt").add_argument("work_id")
    commands.add_parser("hook").add_argument("event", nargs="?", default="")
    commands.add_parser("hooks")
    # Launch links FR 2, 14: any count is accepted here so a wrong one is a
    # one-line gmap: failure, not an argparse usage exit.
    commands.add_parser("launch").add_argument("text", nargs="*")
    args = parser.parse_args()
    if args.command == "hook":
        # FR 3: before any tracker, mapping or config read; silent, exit 0.
        try:
            stdin_text = sys.stdin.read()
        except Exception:
            stdin_text = ""
        hook.emit(args.event, stdin_text, os.environ)
        return 0
    if args.command == "hooks":
        # FR 4: the install block; no tracker root, no file written.
        print(json.dumps(hook.block(os.path.abspath(sys.argv[0])), indent=2))
        return 0
    try:
        if args.command == "adopt":
            adopt(args.work_id)
            return 0
        prompt = None  # Launch links FR 10: only a launch link carries one.
        if args.command == "launch":
            # Launch links FR 1-5, 11-12: link, root alias, prompt, harness,
            # agent and the existing-session check all come before any
            # tracker, file or tmux effect; the root is the alias's, never
            # the cwd.  FR 9: the launch is gmap start with warmup on plus
            # the prompt.
            if len(args.text) != 1:
                raise ValueError("launch: expects one text argument")
            link = links.parse(args.text[0])
            root = links.resolve_root(link.alias)
            prompt = links.read_prompt(link)
            sessions.native_command(link.harness, {"id": link.bead}, link.agent)
            # FR 7: a sidebar holding the root's controller lock takes the
            # launch; otherwise (or once it quit) the launch is detached.
            # FR 11: the existing-session check runs under the lock inside
            # sessions.start(fresh_only=True); a pre-lock check here guards
            # the label write below (FR 5: validation before effect).
            code = handoff(root, link, prompt)
            if code is not None:
                return code
            links.check_session(root, link.bead)
            args.work_id, args.harness, args.agent = link.bead, link.harness, link.agent
            args.no_warmup = False
        else:
            root = Path.cwd().resolve()
        if args.command == "select":
            tracker.select(root, args.work_id)
        records = tracker.selected(root)
        if args.command == "launch" and all(r["id"] != args.work_id for r in records):
            # FR 6: a bead without gmap:show gets it, unless it is closed.
            links.label(root, args.work_id)
            records = tracker.selected(root)
        folders, warnings = mapping.discover(root)
        for warning in warnings:
            print("mapping: " + mapping.text(warning), file=sys.stderr)
        if args.command is None and sys.stdin.isatty() and sys.stdout.isatty():
            sidebar.open_frontend(root)
            return 0
        if args.command in (None, "list", "select"):
            for record in records:
                if args.command == "select" and record["id"] != args.work_id:
                    continue
                folder, reason = mapping.mapped(record, folders)
                group = str(folder["path"].relative_to(root)) + "/" + folder["name"] if folder else "Unfiled"
                _, state, _ = sessions.status(root, record["id"])
                print(mapping.text(f"{group} | {record['id']} ({record['title']}) | {record['status']} | {state} {reason}"))
            if not records:
                print(tracker.NONE_SELECTED, file=sys.stderr)
            if args.command is None:
                parser.print_help()
            return 0
        record = next((r for r in records if r["id"] == args.work_id), None)
        if record is None:
            raise ValueError("selection: work ID is not selected in this root")
        folder, reason = mapping.mapped(record, folders)
        if args.command in ("start", "launch"):
            session = sessions.start(root, record, folder, args.harness, args.agent,
                                     warmup=not args.no_warmup, prompt=prompt,
                                     fresh_only=(args.command == "launch"))
            paste = session.pop("paste", None)
            # Launch links FR 9, 14: launch's one result line carries "gmap: ".
            outcome = (f"gmap: started {record['id']} ({args.harness})"
                       if args.command == "launch" else session["state"])
            launch_warning = session.pop("launch_warning", None)
            if args.command == "launch":
                # FR 10 (gmap-130): the warning ends the launch's one result
                # line, after the open-with hint (FR 14: the success-path
                # stderr stays reserved for warmup warnings).
                outcome += ("; open with: gmap open " + record["id"]
                            + (f"; {launch_warning}" if launch_warning else ""))
                print(mapping.text(outcome), flush=True)
            else:
                print(mapping.text(f"{outcome}; open with: gmap open {record['id']}"), flush=True)
            if paste:
                # FR 30: gmap start waits out the paste budget before exiting.
                for warning in sessions.paste_briefing(session["name"], **paste):
                    print(mapping.text(warning), file=sys.stderr)
        elif args.command == "open":
            sessions.open_terminal(sessions.inspect(root, record["id"]))
        else:
            session, state, reason = sessions.status(root, record["id"])
            print(state)
            if reason:
                print(mapping.text(reason), file=sys.stderr)
            elif session and state == "Exited":
                print(mapping.text(sessions.output(session)))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(mapping.text(f"gmap: {exc}"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
