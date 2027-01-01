"""Disposable rooted tracker/native substitutes and private tmux only."""
import json
import os
import shutil
import sys
from pathlib import Path
import subprocess
import tempfile
import time
from unittest import TestCase
from gmap import sessions

# gmap-73 / FR 23: the suite pins its own gmap config.  XDG_CONFIG_HOME points
# at this shared fixture directory (the config is identical for every test, so
# it is not per-test), whose gmap/config.toml holds the three bare preset tables
# and no [scope] table.  No test may read the developer's ~/.config/gmap.
FIXTURE_CONFIG_HOME = Path(__file__).resolve().parent / "fixture_config"


def pin_config_home():
    """Point XDG_CONFIG_HOME at the fixture config (gmap-73 / FR 23) unless a
    test has claimed the variable for itself.  Called at package import by
    tests, tests.unit and tests.e2e -- whichever the layer command imports
    first -- so every layer starts pinned.  Fixture.setUp calls it too, but
    only after the fixture env is in place: at that point the variable either
    holds the pin or was left by an earlier test's own-dir test (its value
    leaks until that test's cleanup), and re-asserting the pin is what stops
    the leak from poisoning later tests.  Tests that set their own dir do so
    after Fixture.setUp (test_session_scope.py:92, test_platform_launch.py:48),
    so the re-pin never sees their value and they keep it."""
    os.environ["XDG_CONFIG_HOME"] = str(FIXTURE_CONFIG_HOME)


def back_to_sidebar(root, timeout=8):
    """A start moves the focus to its session (as a user sees it): wait for
    that, then select the sidebar again, as Ctrl-b ; does, so the next keys
    written to the frontend reach the sidebar."""
    deadline = time.monotonic() + timeout
    frontend = "=" + sessions.identity(root, "\0sidebar")
    while time.monotonic() < deadline:
        rows = [r.split("\t") for r in sessions.tmux(
            "list-panes", "-s", "-t", frontend, "-F",
            "#{pane_id}\t#{pane_active}\t#{window_active}\t#{pane_start_command}").splitlines()]
        sidebar = next(r for r in rows if "gmap.sidebar" in r[3])
        if any(r[1] == r[2] == "1" and r is not sidebar for r in rows):
            sessions.tmux("select-pane", "-t", sidebar[0])
            return
        time.sleep(.04)
    raise AssertionError("the started session never took the focus")


class Fixture(TestCase):
    def setUp(self):
        # ignore_cleanup_errors: a pane process killed by kill-server can still be
        # writing under root while the directory is removed.
        self.temp = tempfile.TemporaryDirectory(prefix="gmap-test-", dir=os.path.realpath(tempfile.gettempdir()),
                                                ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "root"
        self.root.mkdir()
        (self.root / ".beads").mkdir()
        self.bin = Path(self.temp.name) / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ, PATH=str(self.bin) + ":" + os.environ["PATH"],
                        TERM="xterm", GMAP_TMUX_SOCKET=str(Path(self.temp.name) / "tmux.sock"),
                        TMPDIR=self.temp.name)
        for key in tuple(self.env):
            # The runner's own tmux and scope/session markers must not leak
            # into pane environments: gmap sets them per launch, and the
            # darwin launch test asserts their absence (a suite run from
            # inside a gmap scope inherits SR2_SCOPE_UNIT otherwise). The
            # caller's BEADS_DIR would redirect every fixture tracker call.
            if (key == "TMUX" or key.startswith("TMUX_")
                    or key in ("SR2_SCOPE_UNIT", "GMAP_SESSION", "BEADS_DIR")):
                self.env.pop(key)
        self.old_env = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        # gmap-186: the refresh merge writes the snapshot on every successful
        # pane read.  Keep that IO inside this test's temporary state directory;
        # tests with their own snapshot pin replace it after setUp.
        self.fixture_state_dir = Path(self.temp.name) / "state"
        self.env["XDG_STATE_HOME"] = str(self.fixture_state_dir)
        os.environ["XDG_STATE_HOME"] = str(self.fixture_state_dir)
        # Spectre agents are discovered from $SR2_HOME/agents (gmap.sessions);
        # point it at a fixture roster so no test reads the developer's ~/.sr2.
        self.sr2_home = Path(self.temp.name) / "sr2-home"
        self.agents = self.sr2_home / "agents"
        self.agent_roster("miranda", "edi", "liara", "tali", "vexa")
        self.env["SR2_HOME"] = str(self.sr2_home)
        os.environ["SR2_HOME"] = str(self.sr2_home)
        # gmap-73 / FR 23: re-pin the fixture config home.  An earlier test
        # that set its own XDG_CONFIG_HOME can leak it (test_session_scope.py
        # registers addCleanup(os.environ.pop, ...), whose value survives until
        # that cleanup, and patch.dict leaves nothing behind at all); pinning
        # here means a leaked or popped value never reaches a later test.  A
        # test that wants its own dir sets it after Fixture.setUp, so it still
        # wins (AC0-r4).  self.env and old_env follow so the child env and the
        # restore match what the process now sees.
        pin_config_home()
        self.env["XDG_CONFIG_HOME"] = os.environ["XDG_CONFIG_HOME"]
        self.old_env["XDG_CONFIG_HOME"] = os.environ["XDG_CONFIG_HOME"]
        self.old_tempdir = tempfile.tempdir
        tempfile.tempdir = self.temp.name
        self.addCleanup(self.restore)
        self.addCleanup(self.restore_tempdir)
        # Registered before the tmux kill-server so it runs after (LIFO):
        # gmap-24, real launches make real transient scopes and the killed
        # panes can leave them loaded in the developer's user manager.
        self.addCleanup(self.reset_scopes)
        self.addCleanup(lambda: subprocess.run(sessions.command("kill-server"), capture_output=True))
        self.gmap = str(Path(__file__).resolve().parents[1] / ".venv/bin/gmap")
        self.records = [dict(id="work-a", title="Current A", status="open",
                             labels=["gmap:show", "project:a"], assignee="liara"),
                        dict(id="work-b", title="Current B", status="in_progress",
                             labels=["gmap:show", "project:b"]),
                        dict(id="work-c", title="Hidden idea", status="deferred",
                             labels=["project:a"], updated_at="2026-10-08", assignee="diego")]
        self.data = dict(records=self.records, wisps=[])
        self.save()
        for label in ("a", "b"):
            folder = self.root / label
            folder.mkdir()
            (folder / ".gmap.yaml").write_text(f"label: project:{label}\n")
        self.executable("bd", '''import json, pathlib, sys
root = pathlib.Path.cwd()
data = json.loads((root / "data.json").read_text())
with (root / "reads.log").open("a") as log: log.write(json.dumps(sys.argv[1:]) + "\\n")
if (data.get("fail") or ("update" in sys.argv and data.get("fail_update"))
        or ("create" in sys.argv and data.get("fail_create"))):
    print("fixture tracker rejected write", file=sys.stderr)
    sys.exit(3)
if "context" in sys.argv:
    print(json.dumps(dict(beads_dir=data.get("context", str(root / ".beads")), is_redirected=False)))
elif "wisp" in sys.argv: print(json.dumps(dict(wisps=[dict(id=w["id"]) for w in data["wisps"]])))
elif "comments" in sys.argv:
    print(json.dumps(data.get("comments", {}).get(sys.argv[sys.argv.index("comments") + 1], [])))
elif "history" in sys.argv:
    print(json.dumps(data.get("history", {}).get(sys.argv[sys.argv.index("history") + 1], [])))
elif "show" in sys.argv:
    print(json.dumps([r for r in data["wisps"] + data["records"] if r["id"] == sys.argv[-1]][:1]))
elif "create" in sys.argv:
    title = sys.argv[sys.argv.index("create") + 1]
    labels = sys.argv[sys.argv.index("-l") + 1].split(",")
    kind = sys.argv[sys.argv.index("-t") + 1]
    n = 1
    while any(r["id"] == f"new-{n}" for r in data["records"]): n += 1
    record = dict(id=f"new-{n}", title=title, status="open", labels=labels, issue_type=kind)
    if "-a" in sys.argv: record["assignee"] = sys.argv[sys.argv.index("-a") + 1]
    data["records"].append(record)
    (root / "data.json").write_text(json.dumps(data))
    print(json.dumps([record] if data.get("create_list") else record))
elif "update" in sys.argv:
    work = sys.argv[sys.argv.index("update") + 1]
    record = next((r for r in data["records"] + data["wisps"] if r["id"] == work), None)
    if record is None:
        print("unknown work ID", file=sys.stderr)
        sys.exit(1)
    label = sys.argv[sys.argv.index("--add-label") + 1]
    if label not in record.setdefault("labels", []): record["labels"].append(label)
    (root / "data.json").write_text(json.dumps(data))
    print(json.dumps(record))
else:
    records = data["records"]
    if "--label" in sys.argv:
        label = sys.argv[sys.argv.index("--label") + 1]
        records = [r for r in records if label in r.get("labels", [])
                   or any(key not in r for key in ("id", "title", "status"))]
    if "--exclude-type" in sys.argv:
        excluded = sys.argv[sys.argv.index("--exclude-type") + 1].split(",")
        records = [r for r in records if r.get("issue_type") not in excluded]
    if "--status" in sys.argv:
        statuses = sys.argv[sys.argv.index("--status") + 1].split(",")
        records = [r for r in records if r.get("status") in statuses
                   or any(key not in r for key in ("id", "title", "status"))]
    if "--id" in sys.argv:
        ids = sys.argv[sys.argv.index("--id") + 1].split(",")
        records = [r for r in records if r.get("id") in ids
                   or any(key not in r for key in ("id", "title", "status"))]
    if "--sort" in sys.argv:
        records = sorted(records, key=lambda r: r.get("updated_at", ""), reverse=True)
    print(json.dumps(records))
''')
        # The short marker comes last: a work window created at the default
        # size and then resized to a narrower viewer reflows the long line,
        # pushing its top rows into history, but the bottom row stays visible.
        for harness in ("claude", "codex", "sr2-spectre"):
            self.executable(harness, '''import os, sys
print("NATIVE", os.getcwd(), repr(sys.argv[1:]), flush=True)
print("NATIVE READY", flush=True)
for line in sys.stdin:
    print("USER:" + line.strip(), flush=True)
    if line.strip() == "quit": break
''')

    def restore(self):
        os.environ.clear()
        os.environ.update(self.old_env)

    def restore_tempdir(self):
        tempfile.tempdir = self.old_tempdir

    def scope_pattern(self):
        """The systemctl glob for every unit this fixture's root can create.
        sessions.identity ends each work identity with the root hash, so the
        glob covers this root's scopes and no other (gmap-24).  The probe
        work ID contributes nothing but the segment before the last dash."""
        root_hash = sessions.identity(self.root, "gmap-24-probe").rsplit("-", 1)[1]
        return "gmap-*-" + root_hash + ".scope"

    def reset_scopes(self):
        """Stop and unload every transient scope this test's root created
        (gmap-24).  Real launches wrap the harness in systemd-run --scope; the
        fixture's kill-server leaves the survivors loaded+failed in the real
        user manager, where they accumulate across runs.  Best-effort: no
        Linux, no systemctl or an unreachable user manager is a no-op."""
        if sys.platform != "linux" or shutil.which("systemctl") is None:
            return
        def run(*args):
            try:
                return subprocess.run(["systemctl", "--user", *args],
                                      capture_output=True, text=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                return subprocess.CompletedProcess(list(args), 1, "", "")
        pattern = self.scope_pattern()
        deadline = time.monotonic() + 5
        seen = False
        while True:
            listed = run("list-units", "--all", "--no-legend", "--plain", pattern)
            # Columns: UNIT LOAD ACTIVE SUB DESCRIPTION.  A unit still on
            # system needs a stop job; failed or inactive ones only need the
            # reset below, which unloads them.  No match at all skips even
            # the reset, so the common no-launch test pays one systemctl call.
            rows = [fields for line in listed.stdout.splitlines()
                    for fields in [line.split()]
                    if len(fields) > 2 and fields[0].endswith(".scope")]
            seen = seen or bool(rows)
            live = [fields[0] for fields in rows if fields[2] not in ("inactive", "failed")]
            for unit in live:
                run("stop", unit)
            if not live or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        if seen:
            run("reset-failed", pattern)

    def executable(self, name, body):
        import sys
        file = self.bin / name
        file.write_text("#!" + sys.executable + "\n" + body)
        file.chmod(0o700)

    def save(self):
        (self.root / "data.json").write_text(json.dumps(self.data))

    def agent_roster(self, *names):
        """Replace the fixture agents dir with base.yaml plus one named YAML
        per stem in names; returns the dir.  Reads are fresh per call in
        gmap.sessions, so tests may rewrite the roster at any time."""
        shutil.rmtree(self.agents, ignore_errors=True)
        self.agents.mkdir(parents=True)
        (self.agents / "base.yaml").write_text("# shared squadron config\nmodels: {}\n")
        for name in names:
            (self.agents / (name + ".yaml")).write_text(
                "extends: base.yaml\nagent:\n  name: " + name + "\n")
        return self.agents

    def cli(self, *args, ok=True):
        result = subprocess.run([self.gmap, *args], cwd=self.root, env=self.env,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0 if ok else 1, result.stderr)
        return result.stdout + result.stderr

    def wait_output(self, session, marker):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            result = sessions.output(session)
            if marker in result:
                return result
            time.sleep(.03)
        self.fail(f"missing {marker}: {result}")
