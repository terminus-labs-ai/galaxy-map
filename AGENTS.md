# Galaxy Map engineering instructions

The canonical product spec and Beads tracker live in the tracker root workspace,
outside this repository. This code repo's main checkout is not auto-synced. Preserve user changes;
feature builds use separate worktrees. No runtime product acceptance is implied
by the repository setup.

## Commands

Install: python3 -m venv .venv && .venv/bin/python -m pip install -e .
Full suite: PYTHONPATH="$PWD/src" .venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
Unit layer (once authored): PYTHONPATH="$PWD/src" .venv/bin/python -m unittest discover -s tests/unit -t . -p 'test_*.py' -v
E2E layer (once authored): PYTHONPATH="$PWD/src" .venv/bin/python -m unittest discover -s tests/e2e -p 'test_*.py' -v
Run these from the checkout under test. PYTHONPATH makes a build worktree import its own src, not the main checkout that the shared editable install points at.
Do not treat zero discovered tests as a passing feature validation layer.

## Mandates

- Native tmux terminals provide interaction and persistence; no terminal emulator.
- Beads reads are explicitly rooted with no ancestor/global fallback: the
  database is BEADS_DIR when set, as for bd, else <root>/.beads. gmap's only
  tracker writes are adding gmap:show, removing gmap:show when hiding a row,
  and creating session records; never status,
  assignee, closure or other labels.
- No automatic task turn, prompt answers, native permission changes or task closure. The one permitted first input is the user-initiated launch briefing: on a fresh start the user launched, gmap may inject the warmup briefing (spec FR 29 argv, FR 30 paste + Enter) or a launch link's prompt; the `w` toggle or `--no-warmup` launches bare.
- Preserve unrelated processes, tmux sessions, workspace files and native histories.
- One controller per root and one managed terminal per root/work identity.
- No deferred event daemon, notification store, plugin framework or recovery system.
- Keep tracker/process/tmux boundaries testable; prefer plain functions and cohesive
  modules over abstractions for hypothetical future features.
- gmap runs on Linux and macOS; sessions.platform() is the only platform source.
- Platform branches live only in the launch command and sessions.cleanup; nothing
  else may test the platform.
- The full suite stays green on both platforms: tests of the systemd path pin
  GMAP_PLATFORM=linux, tests of the darwin path pin darwin, and tests needing the
  real macOS ps skip unless sys.platform == "darwin".
- Memory caps are Linux-only. The Mac sweep gap (detached Apple platform binaries)
  is documented in README, never claimed closed.

## Test ownership

On code/journey profiles A owns the declared unit paths and E owns declared
E2E paths; C cannot modify those artifacts. On a direct profile C owns only the
production and test paths named in the bead contract; every other test stays
frozen. The existing tests/test_environment.py is readiness infrastructure and
must not be edited by feature C. G accepts direct builds independently.
Assign any new shared helper/configuration owner in the feature task contract.
All tmux tests use private sockets and deterministic process substitutes; clean
up only those fixture servers. The real harness/SSH check needs no paid model turn.

## Releases

A push to `main` that changes `src/` or `pyproject.toml` tags the next patch version, creates its GitHub release and publishes it to PyPI (`.github/workflows/publish.yml`). Docs, tests and CI changes release nothing. The version comes from the Git tag through setuptools-scm, so never write a version into `pyproject.toml`. For a minor or major bump, create the release by hand (`gh release create v0.2.0 --target main --generate-notes`); the workflow publishes it.
