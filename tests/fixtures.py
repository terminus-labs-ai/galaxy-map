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


class Fixture(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gmap-test-", dir=os.path.realpath(tempfile.gettempdir()))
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
            # inside a gmap scope inherits SR2_SCOPE_UNIT otherwise).
            if (key == "TMUX" or key.startswith("TMUX_")
                    or key in ("SR2_SCOPE_UNIT", "GMAP_SESSION")):
                self.env.pop(key)
        self.old_env = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        # Spectre agents are discovered from $SR2_HOME/agents (gmap.sessions);
        # point it at a fixture roster so no test reads the developer's ~/.sr2.
        self.sr2_home = Path(self.temp.name) / "sr2-home"
        self.agents = self.sr2_home / "agents"
        self.agent_roster("miranda", "edi", "liara", "tali", "vexa")
        self.env["SR2_HOME"] = str(self.sr2_home)
        os.environ["SR2_HOME"] = str(self.sr2_home)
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
elif "show" in sys.argv: print(json.dumps([w for w in data["wisps"] if w["id"] == sys.argv[-1]]))
elif "create" in sys.argv:
    title = sys.argv[sys.argv.index("create") + 1]
    labels = sys.argv[sys.argv.index("-l") + 1].split(",")
    assignee = sys.argv[sys.argv.index("-a") + 1]
    kind = sys.argv[sys.argv.index("-t") + 1]
    n = 1
    while any(r["id"] == f"new-{n}" for r in data["records"]): n += 1
    record = dict(id=f"new-{n}", title=title, status="open", labels=labels,
                  assignee=assignee, issue_type=kind)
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
    if "--status" in sys.argv:
        statuses = sys.argv[sys.argv.index("--status") + 1].split(",")
        records = [r for r in records if r["status"] in statuses]
    if "--sort" in sys.argv:
        records = sorted(records, key=lambda r: r.get("updated_at", ""), reverse=True)
    print(json.dumps(records))
''')
        for harness in ("claude", "codex", "sr2-spectre"):
            self.executable(harness, '''import os, sys
print("NATIVE", os.getcwd(), repr(sys.argv[1:]), flush=True)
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
