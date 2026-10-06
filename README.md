# Galaxy Map

A selected-work terminal cockpit for Claude Code and Codex CLI on Normandy.
The repository currently contains package and validation setup. The cockpit CLI
is not implemented yet.

## Setup

Requires Python 3.12+, tmux and an authenticated native harness installation.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

## Validation

Run the full suite, including isolated tmux readiness tests:

```bash
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
```

The readiness test uses its own temporary tmux socket/server and no existing
sessions, tracker or harness. Product unit tests will live under tests/unit and
journeys under tests/e2e, with __init__.py files for unittest discovery.

The first release delivers selected-work browsing, native starts, switching,
quit/reopen persistence and basic process status. Notifications, automatic context,
external import, daily planning and integrated resume are deferred.
