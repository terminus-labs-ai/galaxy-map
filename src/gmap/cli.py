"""Selected work and explicit native terminal commands."""
import argparse
from pathlib import Path
import subprocess
import sys
from gmap import mapping, sessions, sidebar, tracker


def main():
    parser = argparse.ArgumentParser(prog="gmap")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("list")
    commands.add_parser("select").add_argument("work_id")
    # Agent names are discovered per invocation, so any value is accepted
    # here; sessions.native_command rejects one the roster does not hold.
    for name in ("start", "open", "status"):
        command = commands.add_parser(name)
        command.add_argument("work_id")
        if name == "start":
            command.add_argument("--harness", choices=sessions.HARNESSES, required=True)
            command.add_argument("--agent", metavar="NAME")
    args = parser.parse_args()
    if args.command == "start" and args.agent is not None and args.harness != "spectre":
        parser.error("--agent requires --harness spectre")
    try:
        root = Path.cwd().resolve()
        if args.command == "select":
            tracker.select(root, args.work_id)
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
        if args.command == "start":
            session = sessions.start(root, record, folder, args.harness, args.agent)
            print(mapping.text(f"{session['state']}; open with: gmap open {record['id']}"))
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
