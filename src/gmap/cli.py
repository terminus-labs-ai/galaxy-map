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
    for name in ("start", "open", "status"):
        command = commands.add_parser(name)
        command.add_argument("work_id")
        if name == "start":
            command.add_argument("--harness", choices=("claude", "codex"), required=True)
    args = parser.parse_args()
    try:
        root = Path.cwd().resolve()
        records = tracker.selected(root)
        folders, warnings = mapping.discover(root)
        for warning in warnings:
            print("mapping: " + mapping.text(warning), file=sys.stderr)
        if args.command is None and sys.stdin.isatty() and sys.stdout.isatty():
            sidebar.open_frontend(root)
            return 0
        if args.command in (None, "list"):
            for record in records:
                folder, reason = mapping.mapped(record, folders)
                group = str(folder["path"].relative_to(root)) + "/" + folder["name"] if folder else "Unfiled"
                try:
                    session = sessions.inspect(root, record["id"])
                    state = session["state"] if session else "Not started"
                except ValueError:
                    state = "Unknown"
                print(mapping.text(f"{group} | {record['id']} ({record['title']}) | {record['status']} | {state} {reason}"))
            if args.command is None:
                parser.print_help()
            return 0
        record = next((r for r in records if r["id"] == args.work_id), None)
        if record is None:
            raise ValueError("selection: work ID is not selected in this root")
        folder, reason = mapping.mapped(record, folders)
        if args.command == "start":
            session = sessions.start(root, record, folder, args.harness)
            print(mapping.text(f"{session['state']}; open with: gmap open {record['id']}"))
        else:
            try:
                session = sessions.inspect(root, record["id"])
            except ValueError as exc:
                if args.command != "status":
                    raise
                print("Unknown")
                print(mapping.text(str(exc)), file=sys.stderr)
                return 0
            if args.command == "open":
                sessions.open_terminal(session)
            else:
                print(session["state"] if session else "Not started")
                if session and session["state"] == "Exited":
                    print(mapping.text(sessions.output(session)))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(mapping.text(f"gmap: {exc}"), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
