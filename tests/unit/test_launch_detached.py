"""gmap-116 / launch links slice 2 (FR 5-6, FR 9-12, FR 14): with no sidebar,
`gmap launch` labels an unselected bead, starts it detached with warmup plus
the link's prompt, and fails on a bead that already has an owned session.

gmap-130 (FR 10, case-table row 240): the no-inject warning of an
`inject = "none"` harness rides the stdout result line, which ENDS with
`launch: <harness> has no inject; prompt not delivered`; it no longer goes to
stderr, since FR 14 reserves stderr for warmup warnings on a successful launch.

gmap-128 (FR 11, AC1): the existing-session check runs under the controller
lock inside sessions.launch(fresh_only=True), so a session that appears
between the CLI's pre-lock check and lock acquisition still fails with the
FR 11 error instead of reporting success.

Boundaries substituted: the tracker (fixture `bd`, which logs every call to
<root>/reads.log and keeps its records in <root>/data.json), tmux (a private
socket), the native harnesses (fixture executables that record their argv or
the bytes they read on stdin), the gmap config (a per-test XDG_CONFIG_HOME)
and HOME (the default prompt directory).  `gmap launch` runs as a subprocess,
except AC5-r5, which runs cli.main in-process so the briefing render can be
forced to fail."""
import contextlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest import mock

from gmap import cli, links, sessions
from tests.fixtures import Fixture

# One JSON line per start: the argv, and every record's labels at that moment
# (so a test sees whether gmap:show was added before the start).  It then
# reads stdin until a "quit" line and exits (an Exited session).
RECORDER = (
    "import json, sys\n"
    "data = json.load(open(DATA))\n"
    "labels = dict((r['id'], r.get('labels', [])) for r in data['records'])\n"
    "with open(LOG, 'a') as f:\n"
    "    f.write(json.dumps(dict(argv=sys.argv[1:], labels=labels)) + '\\n')\n"
    "print('RECORDER UP', flush=True)\n"
    "for line in sys.stdin:\n"
    "    if line.strip() == 'quit':\n"
    "        break\n"
)
# An inject = "paste" harness: idle once it prints "ready> " (about 1 s in);
# logs every byte it reads on stdin.  The pane's tty is in cooked mode, so a
# pasted line break and the Enter key both arrive as "\n".
IDLE_CLI = (
    "import os, time\n"
    'print("booting", flush=True)\n'
    "time.sleep(1)\n"
    'print("ready> ", end="", flush=True)\n'
    "with open(STDIN_LOG, 'ab') as log:\n"
    "    while True:\n"
    "        chunk = os.read(0, 4096)\n"
    "        if not chunk:\n"
    "            break\n"
    "        log.write(chunk)\n"
    "        log.flush()\n"
)
CONFIG = (
    "[harness.claude]\n\n[harness.codex]\n\n"
    "[harness.hermes]\n"
    'key = "p"\n'
    'command = ["hermes-cli"]\n'
    "idle = '^ready>\\s*$'\n"
    'inject = "paste"\n'
)
# FR 25-27: the default warmup template over fixture record work-a (no
# description and no notes, so Body: and Latest notes: drop).
BRIEF = (
    "New gmap session for work-a — status: open, assignee: liara.\n"
    "Current A\n"
    "Labels: gmap:show, project:a\n"
    "\n"
    "State may be stale — run `bd show work-a` to verify"
    " and confirm your plan before acting."
)
PROMPT = "Finish the README"
TEXT = "text=Finish%20the%20README"


def link(query="harness=claude", bead="work-a"):
    return f"gmap://start/vault/{bead}?{query}"


def started(bead, harness, warning=None):
    """FR 9, 14: the one stdout line of a detached launch.  FR 10 (gmap-130):
    an `inject = "none"` harness carrying a prompt adds the no-inject warning
    to the line, which then ends with it."""
    line = f"gmap: started {bead} ({harness}); open with: gmap open {bead}"
    return line + (f"; {warning}" if warning else "") + "\n"


# FR 10 (gmap-130): the no-inject warning of an `inject = "none"` harness.
NO_INJECT = "launch: codex has no inject; prompt not delivered"


class DetachedFixture(Fixture):
    def setUp(self):
        super().setUp()
        temp = Path(self.temp.name)
        config_home = temp / "config"
        (config_home / "gmap").mkdir(parents=True)
        (config_home / "gmap" / "config.toml").write_text(
            CONFIG + f"[roots]\nvault = {json.dumps(str(self.root))}\n")
        self.home = temp / "home"
        self.home.mkdir()
        self.outside = temp / "outside"  # No .beads here or above it.
        self.outside.mkdir()
        for key, value in (("XDG_CONFIG_HOME", config_home), ("HOME", self.home)):
            os.environ[key] = self.env[key] = str(value)
        self.started_log = temp / "started.log"
        self.stdin_log = temp / "stdin.log"
        recorder = (RECORDER.replace("DATA", repr(str(self.root / "data.json")))
                    .replace("LOG", repr(str(self.started_log))))
        for harness in ("claude", "codex"):
            self.executable(harness, recorder)
        self.executable("hermes-cli", IDLE_CLI.replace("STDIN_LOG", repr(str(self.stdin_log))))
        # Unselected records beside the fixture's work-a/work-b (gmap:show)
        # and work-c (deferred, unselected): open, closed and Unfiled.
        self.records += [
            dict(id="work-d", title="Unselected D", status="open", labels=["project:a"]),
            dict(id="work-x", title="Closed X", status="closed", labels=["project:a"]),
            dict(id="work-u", title="Unfiled U", status="open", labels=["project:none"]),
        ]
        self.save()

    def launch(self, *text):
        return subprocess.run([self.gmap, "launch", *text], cwd=self.outside, env=self.env,
                              capture_output=True, text=True, timeout=45)

    def calls(self):
        log = self.root / "reads.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def updates(self):
        return [call for call in self.calls() if "update" in call]

    def update_call(self, bead):
        """The exact `gmap select` write (tracker.select) for one bead."""
        return ["--sandbox", "--db", str(self.root / ".beads"), "--json",
                "update", bead, "--add-label", "gmap:show"]

    def labels(self, bead):
        data = json.loads((self.root / "data.json").read_text())
        return next(r for r in data["records"] if r["id"] == bead)["labels"]

    def starts(self, count):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            lines = self.started_log.read_text().splitlines() if self.started_log.exists() else []
            if len(lines) >= count:
                return [json.loads(line) for line in lines]
            time.sleep(.03)
        self.fail(f"expected {count} harness starts in {self.started_log}")

    def assert_started(self, result, bead, harness, stderr=""):
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, started(bead, harness), stderr))
        session = sessions.inspect(self.root, bead)
        self.assertEqual((session["state"], session["harness"]), ("Alive", harness))
        return session

    def assert_failed(self, result, line, bead):
        """exit 1, one exact stderr line, nothing on stdout, no session."""
        self.assertEqual((result.returncode, result.stdout, result.stderr), (1, "", line + "\n"))
        self.assertIsNone(sessions.inspect(self.root, bead))
        self.assertFalse(self.started_log.exists(), "a harness was started")


class Selection(DetachedFixture):
    """AC4: a bead without gmap:show gets it, then launches; a closed one is
    never labeled."""

    def test_open_bead_without_label_is_labeled_then_launched(self):  # AC4-r1
        self.assertEqual(self.labels("work-d"), ["project:a"])
        self.assert_started(self.launch(link(bead="work-d")), "work-d", "claude")
        self.assertEqual(self.updates(), [self.update_call("work-d")])
        self.assertEqual(self.labels("work-d"), ["project:a", "gmap:show"])
        # The label was already on the record when the harness started.
        self.assertEqual(self.starts(1)[0]["labels"]["work-d"], ["project:a", "gmap:show"])

    def test_bead_with_label_launches_without_update(self):  # AC4-r2
        self.assert_started(self.launch(link()), "work-a", "claude")
        self.assertEqual(self.updates(), [])
        self.assertEqual(self.labels("work-a"), ["gmap:show", "project:a"])

    def test_closed_bead_fails_unlabeled(self):  # AC4-r3
        before = (self.root / "data.json").read_bytes()
        self.assert_failed(self.launch(link(bead="work-x")), "gmap: launch: closed record", "work-x")
        self.assertEqual(self.updates(), [])
        self.assertEqual((self.root / "data.json").read_bytes(), before)

    def test_unfiled_bead_is_labeled_then_fails(self):  # AC4-r4
        self.assert_failed(self.launch(link(bead="work-u")), "gmap: launch: Unfiled record",
                           "work-u")
        self.assertEqual(self.updates(), [self.update_call("work-u")])
        self.assertEqual(self.labels("work-u"), ["project:none", "gmap:show"])

    def test_unknown_bead_fails_without_update(self):  # AC4-r5
        before = (self.root / "data.json").read_bytes()
        result = self.launch(link(bead="work-zzz"))
        self.assertEqual((result.returncode, result.stdout), (1, ""), result.stderr)
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertTrue(lines[0].startswith("gmap: "), result.stderr)
        self.assertIn("work-zzz", lines[0])
        self.assertEqual(self.updates(), [])
        self.assertEqual((self.root / "data.json").read_bytes(), before)
        self.assertIsNone(sessions.inspect(self.root, "work-zzz"))
        self.assertFalse(self.started_log.exists(), "a harness was started")


class Delivery(DetachedFixture):
    """AC5: a fresh start delivers <briefing>\\n\\n<prompt> through the
    harness's inject; without a prompt it is gmap start's launch."""

    def test_argv_prompt_is_final_element_after_briefing(self):  # AC5-r1
        self.assert_started(self.launch(link("harness=claude&" + TEXT)), "work-a", "claude")
        self.assertEqual(self.starts(1)[0]["argv"], [BRIEF + "\n\n" + PROMPT])

    def test_argv_without_prompt_equals_gmap_start(self):  # AC5-r2
        session = self.assert_started(self.launch(link()), "work-a", "claude")
        launched = self.starts(1)[0]["argv"]
        sessions.tmux("kill-session", "-t", session["name"])
        result = subprocess.run([self.gmap, "start", "work-a", "--harness", "claude"],
                                cwd=self.root, env=self.env, capture_output=True, text=True,
                                timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(launched, self.starts(2)[1]["argv"])
        self.assertEqual(launched, [BRIEF])

    def test_paste_prompt_after_briefing_then_enter(self):  # AC5-r3
        prompt = "Finish the README.\nThen run the suite."
        copy = self.home / "artifacts" / "copy"
        copy.mkdir(parents=True)
        (copy / "p1.txt").write_text(prompt + "\n")
        began = time.monotonic()
        result = self.launch(link("harness=hermes&prompt=p1"))
        elapsed = time.monotonic() - began
        self.assertEqual((result.returncode, result.stdout, result.stderr),
                         (0, started("work-a", "hermes"), ""))
        # The CLI waited for idle (about 1 s in), well inside paste_wait (30).
        self.assertGreaterEqual(elapsed, 1)
        self.assertLess(elapsed, 30)
        # One paste of the whole text, then Enter, and nothing else.
        expected = (BRIEF + "\n\n" + prompt).encode() + b"\n"
        read = lambda: self.stdin_log.read_bytes() if self.stdin_log.exists() else b""
        deadline = time.monotonic() + 5
        while read() != expected and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertEqual(read(), expected)

    def test_none_starts_bare_with_warning(self):  # AC5-r4, row 240 (gmap-130)
        # FR 10, FR 14: the warning rides the stdout result line, which ends
        # with it; stderr stays empty (only warmup warnings go there).
        result = self.launch(link("harness=codex&" + TEXT))
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (0, started("work-a", "codex", NO_INJECT), ""))
        self.assertEqual(self.starts(1)[0]["argv"], [])
        session = sessions.inspect(self.root, "work-a")
        self.assertEqual((session["state"], session["harness"]), ("Alive", "codex"))
        self.wait_output(session, "RECORDER UP")
        screen = sessions.output(session)
        self.assertNotIn(PROMPT, screen)
        self.assertNotIn("New gmap session", screen)

    def test_briefing_failure_delivers_prompt_alone(self):  # AC5-r5 (in-process)
        for harness in ("claude", "hermes"):
            with self.subTest(harness=harness):
                subprocess.run(sessions.command("kill-server"), capture_output=True)
                stdout, stderr = io.StringIO(), io.StringIO()
                with mock.patch.object(sys, "argv", ["gmap", "launch", link(f"harness={harness}&" + TEXT)]), \
                        mock.patch("gmap.warmup.render", side_effect=RuntimeError("forced render failure")), \
                        mock.patch.object(sessions, "paste_briefing", return_value=[]) as paste, \
                        contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = cli.main()
                self.assertEqual((code, stdout.getvalue(), stderr.getvalue()),
                                 (0, started("work-a", harness),
                                  "warmup: forced render failure; launched without briefing\n"))
                if harness == "claude":
                    paste.assert_not_called()
                    self.assertEqual(self.starts(1)[0]["argv"], [PROMPT])
                else:
                    paste.assert_called_once()
                    self.assertEqual(paste.call_args.kwargs["text"], PROMPT)


class ExistingSession(DetachedFixture):
    """AC6: a bead with an owned Alive or Exited session fails the launch;
    labels and pane are unchanged and nothing is started."""

    def own(self, harness="claude"):
        result = subprocess.run([self.gmap, "start", "work-a", "--harness", harness],
                                cwd=self.root, env=self.env, capture_output=True, text=True,
                                timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        session = sessions.inspect(self.root, "work-a")
        self.wait_output(session, "RECORDER UP")
        return session

    def snapshot(self, session):
        return dict(
            pane=sessions.output(session),
            sessions=sessions.tmux("list-sessions", "-F", "#{session_name}:#{pane_pid}"),
            starts=self.started_log.read_text(),
            data=(self.root / "data.json").read_bytes(),
            updates=self.updates(),
        )

    def assert_refused(self, session, text, state="Alive", harness="claude"):
        before = self.snapshot(session)
        result = self.launch(text)
        self.assertEqual(
            (result.returncode, result.stdout, result.stderr),
            (1, "", f"gmap: work-a already has a session ({state}, {harness});"
                    " open with: gmap open work-a\n"))
        time.sleep(.3)  # Anything typed or started would reach the pane by now.
        self.assertEqual(self.snapshot(session), before)
        self.assertEqual(sessions.inspect(self.root, "work-a")["state"], state)

    def test_alive_session_with_prompt_fails(self):  # AC6-r1
        self.assert_refused(self.own(), link("harness=claude&" + TEXT))

    def test_alive_session_without_prompt_fails(self):  # AC6-r2
        self.assert_refused(self.own(), link())

    def test_exited_session_fails(self):  # AC6-r3
        session = self.own()
        sessions.tmux("send-keys", "-t", session["pane"], "quit", "Enter")
        deadline = time.monotonic() + 5
        while sessions.inspect(self.root, "work-a")["state"] != "Exited":
            if time.monotonic() >= deadline:
                self.fail("the fixture harness never exited")
            time.sleep(.05)
        self.assert_refused(session, link("harness=claude&" + TEXT), state="Exited")

    def test_line_names_the_sessions_own_harness(self):  # AC6-r4
        self.assert_refused(self.own(), link("harness=codex&" + TEXT))

    def test_unlabeled_bead_with_session_gets_no_update(self):  # AC6-r5
        session = self.own()
        self.data["records"][0]["labels"] = ["project:a"]  # work-a loses gmap:show.
        self.save()
        self.assert_refused(session, link("harness=claude&" + TEXT))
        self.assertEqual(self.updates(), [])
        self.assertEqual(self.labels("work-a"), ["project:a"])


class RaceCondition(DetachedFixture):
    """AC1/gmap-128: a session that appears after the CLI's pre-lock check but
    before sessions.start acquires the lock must still fail with the FR 11
    error (exit 1, no session started), not report success."""

    def test_fresh_only_raises_when_session_appears_under_lock(self):
        """Simulate the race: no session at pre-lock check time, but a session
        exists by the time sessions.start(fresh_only=True) acquires the lock.
        The under-lock check in launch() must raise the FR 11 error."""
        record = self.records[0]  # work-a, open, has gmap:show
        folder = {"path": self.root / "a", "name": "A", "label": "project:a"}

        # First, create a real session so there IS one to find under the lock.
        result = subprocess.run(
            [self.gmap, "start", "work-a", "--harness", "claude"],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        session = sessions.inspect(self.root, "work-a")
        self.assertIsNotNone(session)
        self.assertEqual(session["state"], "Alive")

        # Now call sessions.start with fresh_only=True: the under-lock check
        # must see the existing session and raise the FR 11 error, not reuse it.
        with self.assertRaises(ValueError) as ctx:
            sessions.start(self.root, record, folder, "claude", fresh_only=True)
        self.assertIn("already has a session", str(ctx.exception))
        self.assertIn("work-a", str(ctx.exception))
        self.assertIn("Alive", str(ctx.exception))

    def test_fresh_only_false_reuses_existing_session(self):
        """gmap start (fresh_only=False) still reuses an existing session."""
        record = self.records[0]
        folder = {"path": self.root / "a", "name": "A", "label": "project:a"}

        result = subprocess.run(
            [self.gmap, "start", "work-a", "--harness", "claude"],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        first = sessions.inspect(self.root, "work-a")

        # gmap start (not launch) should reuse, not raise.
        reused = sessions.start(self.root, record, folder, "claude")
        self.assertEqual(reused["pane"], first["pane"])

    def test_uncertain_launch_literal_appears_once_in_src(self):
        """AC2: the uncertain-launch error message appears in exactly one
        place in src/gmap/*.py (the UNCERTAIN_LAUNCH constant in sessions.py),
        not duplicated in links.py."""
        import glob
        src_dir = Path(__file__).resolve().parents[2] / "src" / "gmap"
        literal = "tmux: uncertain launch; inspect owned pane before retry"
        occurrences = []
        for path in sorted(src_dir.glob("*.py")):
            text = path.read_text()
            count = text.count(literal)
            if count:
                occurrences.append((path.name, count))
        # The literal must appear exactly once total across all src/gmap/*.py.
        total = sum(count for _, count in occurrences)
        self.assertEqual(total, 1,
                         f"'uncertain launch' literal found {total} times in "
                         f"{occurrences}, expected exactly 1")
        # And it must be in sessions.py (the canonical location).
        self.assertIn("sessions.py", [name for name, _ in occurrences])

    def test_launch_fresh_only_rejects_unknown_session(self):
        """FR 12: an Unknown-state session under fresh_only raises the
        uncertain-launch error, not the FR 11 already-has-a-session error."""
        record = self.records[0]
        folder = {"path": self.root / "a", "name": "A", "label": "project:a"}

        # Create a session, then make it Unknown by clearing the ready tag.
        result = subprocess.run(
            [self.gmap, "start", "work-a", "--harness", "claude"],
            cwd=self.root, env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        session = sessions.inspect(self.root, "work-a")
        sessions.tmux("set-option", "-p", "-t", session["pane"], "@gmap-ready", "unknown")

        with self.assertRaises(ValueError) as ctx:
            sessions.start(self.root, record, folder, "claude", fresh_only=True)
        self.assertEqual(str(ctx.exception), sessions.UNCERTAIN_LAUNCH)

        # Cleanup: kill the session.
        sessions.tmux("kill-session", "-t", session["name"])