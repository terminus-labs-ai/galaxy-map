"""Selected work and explicit native terminal commands."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from gmap import hook, links, mapping, sessions, sidebar, tracker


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
                                     warmup=not args.no_warmup, prompt=prompt)
            paste = session.pop("paste", None)
            # Launch links FR 9, 14: launch's one result line carries "gmap: ".
            outcome = (f"gmap: started {record['id']} ({args.harness})"
                       if args.command == "launch" else session["state"])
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
