"""Disposable rooted tracker/native substitutes and private tmux only."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from unittest import TestCase
from gmap import sessions


class Fixture(TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="gmap-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "root"
        self.root.mkdir()
        (self.root / ".beads").mkdir()
        self.bin = Path(self.temp.name) / "bin"
        self.bin.mkdir()
        self.env = dict(os.environ, PATH=str(self.bin) + ":" + os.environ["PATH"],
                        TERM="xterm", GMAP_TMUX_SOCKET=str(Path(self.temp.name) / "tmux.sock"),
                        TMPDIR=self.temp.name)
        self.env.pop("TMUX", None)
        self.old_env = dict(os.environ)
        os.environ.clear()
        os.environ.update(self.env)
        self.old_tempdir = tempfile.tempdir
        tempfile.tempdir = self.temp.name
        self.addCleanup(self.restore)
        self.addCleanup(self.restore_tempdir)
        self.addCleanup(lambda: subprocess.run(sessions.command("kill-server"), capture_output=True))
        self.gmap = str(Path(__file__).resolve().parents[1] / ".venv/bin/gmap")
        self.records = [dict(id="work-a", title="Current A", status="open",
                             labels=["gmap:show", "project:a"], assignee="liara"),
                        dict(id="work-b", title="Current B", status="in_progress",
                             labels=["gmap:show", "project:b"])]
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
if data.get("fail"): sys.exit(3)
if "context" in sys.argv:
    print(json.dumps(dict(beads_dir=data.get("context", str(root / ".beads")), is_redirected=False)))
elif "wisp" in sys.argv: print(json.dumps(dict(wisps=[dict(id=w["id"]) for w in data["wisps"]])))
elif "show" in sys.argv: print(json.dumps([w for w in data["wisps"] if w["id"] == sys.argv[-1]]))
else: print(json.dumps(data["records"]))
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

    def executable(self, name, body):
        import sys
        file = self.bin / name
        file.write_text("#!" + sys.executable + "\n" + body)
        file.chmod(0o700)

    def save(self):
        (self.root / "data.json").write_text(json.dumps(self.data))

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
