"""gmap-115 / launch links slice 1 (FR 1-5, FR 14): `gmap launch <text>`
parses the link, resolves the root alias and checks the prompt before any
effect, then runs the same launch as `gmap start` from the alias root.

Boundaries substituted: the tracker (fixture `bd`, which logs every call to
<root>/reads.log), tmux (a private socket), the native harness (a fixture
`claude` that appends its cwd and argv to a log), the gmap config (a per-test
XDG_CONFIG_HOME) and HOME (the default prompt directory).  `gmap launch` runs
as a subprocess; the prompt values (AC3-r1..r3, r8) are read in-process
through gmap.links, since this slice checks the prompt but does not deliver
it."""
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from gmap import links, sessions
from tests.fixtures import Fixture

# Appends one JSON line {cwd, argv} per start, then stays up like a harness.
HARNESS = (
    "import json, os, sys\n"
    "with open({log!r}, 'a') as f:\n"
    "    f.write(json.dumps(dict(cwd=os.getcwd(), argv=sys.argv[1:])) + '\\n')\n"
    "for line in sys.stdin:\n"
    "    pass\n"
)
BASE_CONFIG = "[harness.claude]\n\n[harness.codex]\n\n[harness.spectre]\n"


def link(query="harness=claude", bead="work-a", alias="vault"):
    return f"gmap://start/{alias}/{bead}?{query}"


class LaunchFixture(Fixture):
    def setUp(self):
        super().setUp()
        temp = Path(self.temp.name)
        self.config_home = temp / "config"
        (self.config_home / "gmap").mkdir(parents=True)
        self.home = temp / "home"
        self.home.mkdir()
        self.outside = temp / "outside"  # No .beads here or above it.
        self.outside.mkdir()
        self.started = temp / "started.log"
        self.executable("claude", HARNESS.format(log=str(self.started)))
        for key, value in (("XDG_CONFIG_HOME", self.config_home), ("HOME", self.home)):
            os.environ[key] = self.env[key] = str(value)
        self.configure(f"[roots]\nvault = {json.dumps(str(self.root))}\n")

    def configure(self, extra=""):
        (self.config_home / "gmap" / "config.toml").write_text(BASE_CONFIG + extra)

    def prompt_file(self, directory, slug, data):
        directory.mkdir(parents=True, exist_ok=True)
        (directory / (slug + ".txt")).write_bytes(data if isinstance(data, bytes) else data.encode())

    def launch(self, *text, cwd=None):
        return subprocess.run([self.gmap, "launch", *text], cwd=cwd or self.outside,
                              env=self.env, capture_output=True, text=True, timeout=20)

    def snapshot(self):
        """Every path under the fixture temp dir with each file's bytes: a
        tracker call (reads.log), a lock file, a tmux socket or a started
        harness (started.log) each change it."""
        return {str(path): path.read_bytes() if path.is_file() else None
                for path in Path(self.temp.name).rglob("*")}

    def assert_no_effect(self, before, result):
        """AC1/AC3 rejection: exit 1, nothing on stdout, exactly one stderr
        line starting "gmap: ", and no tracker, file or tmux effect."""
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(result.stdout, "")
        lines = result.stderr.splitlines()
        self.assertEqual(len(lines), 1, result.stderr)
        self.assertTrue(lines[0].startswith("gmap: "), result.stderr)
        self.assertFalse((self.root / "reads.log").exists(), "tracker was called")
        self.assertNotEqual(subprocess.run(sessions.command("list-sessions"),
                                           capture_output=True).returncode, 0,
                            "a tmux server is running")
        self.assertEqual(self.snapshot(), before)

    def rejected(self, *text, cwd=None):
        """Run a launch that must fail with no effect; returns its stderr line."""
        before = self.snapshot()
        result = self.launch(*text, cwd=cwd)
        self.assert_no_effect(before, result)
        return result.stderr.strip()

    def starts(self, count):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            lines = self.started.read_text().splitlines() if self.started.exists() else []
            if len(lines) >= count:
                return [json.loads(line) for line in lines]
            time.sleep(.03)
        self.fail(f"expected {count} harness starts in {self.started}")

    def assert_launched(self, result, work="work-a"):
        """A successful launch: exit 0, one stdout line "gmap: ..." pointing at
        `gmap open <work>`, and an owned claude session under the alias root."""
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 1, result.stdout)
        self.assertTrue(lines[0].startswith("gmap: "), result.stdout)
        self.assertTrue(lines[0].endswith(f"open with: gmap open {work}"), result.stdout)
        session = sessions.inspect(self.root, work)
        self.assertIsNotNone(session)
        self.assertEqual(session["harness"], "claude")
        self.assertEqual(sessions.tmux("show-options", "-p", "-t", session["pane"], "-v",
                                       "@gmap-root"), json.dumps(str(self.root)))
        return session

    def twin_start(self):
        """`gmap start work-a --harness claude` run from a second tracker root
        holding the same records and folders: the reference launch."""
        twin = Path(self.temp.name) / "twin"
        shutil.copytree(self.root, twin, ignore=shutil.ignore_patterns("reads.log"))
        result = subprocess.run([self.gmap, "start", "work-a", "--harness", "claude"],
                                cwd=twin, env=self.env, capture_output=True, text=True,
                                timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return twin


class LinkGrammar(LaunchFixture):
    """AC1: parsing, rejection and cwd independence."""

    def assert_same_launch_as_start(self, result):
        self.assert_launched(result)
        launched = self.starts(1)[0]
        twin = self.twin_start()
        started = self.starts(2)[1]
        self.assertEqual(launched["cwd"], str(self.root / "a"))
        self.assertEqual(started["cwd"], str(twin / "a"))
        self.assertEqual(launched["argv"], started["argv"])
        # Warmup is on, as for gmap start: claude gets the work-a briefing.
        self.assertTrue(launched["argv"][-1].startswith("New gmap session for work-a"),
                        launched["argv"])

    def test_bare_link_launches_like_start(self):  # AC1-r1
        self.assert_same_launch_as_start(self.launch(link(), cwd=self.root))

    def test_first_link_in_surrounding_text(self):  # AC1-r2
        first = link()
        later = link("harness=codex", bead="work-b")
        text = f"Launch: [{first}]({first}) or !gmap launch '{later}'"
        self.assert_same_launch_as_start(self.launch(text))
        self.assertIsNone(sessions.inspect(self.root, "work-b"))

    def test_missing_harness_rejected(self):  # AC1-r3
        for text in ("gmap://start/vault/work-a", link("agent=liara"), link("harness=")):
            with self.subTest(text=text):
                self.assertIn("harness", self.rejected(text))

    def test_unknown_query_key_rejected(self):  # AC1-r4
        self.assertIn("color", self.rejected(link("harness=claude&color=red")))

    def test_prompt_with_text_rejected(self):  # AC1-r5
        # Each source alone is valid, so only the pairing can fail it.
        self.prompt_file(self.home / "artifacts" / "copy", "a", "hello")
        line = self.rejected(link("harness=claude&prompt=a&text=b"))
        self.assertIn("prompt", line)
        self.assertIn("text", line)

    def test_unknown_harness_uses_registry_message(self):  # AC1-r6
        self.assertEqual(self.rejected(link("harness=nope")),
                         "gmap: launch: unknown harness nope")

    def test_text_without_link_rejected(self):  # AC1-r7
        for args in (("Launch: nothing to start here",), ("gmap://open/vault/work-a?harness=claude",), ()):
            with self.subTest(args=args):
                self.rejected(*args)

    def test_cwd_outside_any_tracker(self):  # AC1-r8
        self.assertFalse((self.outside / ".beads").exists())
        self.assert_same_launch_as_start(self.launch(link(), cwd=self.outside))


class RootAliases(LaunchFixture):
    """AC2: [roots] alias resolution."""

    def test_known_alias_resolves_to_its_root(self):  # AC2-r1
        self.assertEqual(links.resolve_root("vault"), self.root)
        self.assert_launched(self.launch(link()))
        calls = [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]
        self.assertTrue(calls)
        for call in calls:
            self.assertEqual(call[call.index("--db") + 1], str(self.root / ".beads"))

    def test_tilde_is_expanded(self):  # AC2-r2
        self.prompt_file(self.home / "r" / ".beads", "keep", "")  # <HOME>/r/.beads exists.
        self.configure('[roots]\nvault = "~/r"\nfixture = "~/../root"\n')
        self.assertEqual(links.resolve_root("vault"), self.home / "r")
        # The fixture root reached through `~`: the launch reads that root.
        self.assertEqual(links.resolve_root("fixture"), self.root)
        self.assert_launched(self.launch(link(alias="fixture")))

    def test_unknown_alias_named(self):  # AC2-r3
        self.assertIn("other", self.rejected(link(alias="other")))

    def test_missing_roots_table_names_alias(self):  # AC2-r4
        self.configure()
        self.assertIn("vault", self.rejected(link()))

    def test_path_without_beads_names_alias(self):  # AC2-r5
        plain = Path(self.temp.name) / "plain"
        plain.mkdir()
        linked = Path(self.temp.name) / "linked"
        linked.mkdir()
        (linked / ".beads").symlink_to(self.root / ".beads", target_is_directory=True)
        self.configure(f"[roots]\nvault = {json.dumps(str(plain))}\n"
                       f"mirror = {json.dumps(str(linked))}\n")
        self.assertIn("vault", self.rejected(link()))
        # A symlinked .beads is not a real one.
        self.assertIn("mirror", self.rejected(link(alias="mirror")))


class PromptSources(LaunchFixture):
    """AC3: prompt=<slug> and text= sources, each checked before any effect."""

    def prompt(self, query):
        return links.read_prompt(links.parse(link(query)))

    def test_slug_reads_default_dir(self):  # AC3-r1
        self.prompt_file(self.home / "artifacts" / "copy", "s1", "hello")
        self.assertEqual(self.prompt("harness=claude&prompt=s1"), "hello")
        self.assertIsNone(self.prompt("harness=claude"))
        self.assert_launched(self.launch(link("harness=claude&prompt=s1")))

    def test_slug_reads_configured_dir(self):  # AC3-r2
        configured = Path(self.temp.name) / "p"
        self.prompt_file(configured, "s1", "from the configured dir")
        self.prompt_file(self.home / "artifacts" / "copy", "s1", "from the default dir")
        self.configure(f"[roots]\nvault = {json.dumps(str(self.root))}\n"
                       f"[launch]\nprompt_dir = {json.dumps(str(configured))}\n")
        self.assertEqual(self.prompt("harness=claude&prompt=s1"), "from the configured dir")

    def test_text_is_percent_decoded(self):  # AC3-r3
        self.assertEqual(links.parse(link("harness=claude&text=Finish%20the%20README")).text,
                         "Finish the README")
        self.assertEqual(self.prompt("harness=claude&text=Finish%20the%20README"),
                         "Finish the README")
        self.assertEqual(self.prompt("harness=claude&text=a+b%26c%3Dd"), "a+b&c=d")

    def test_invalid_slug_rejected(self):  # AC3-r4
        copy = self.home / "artifacts" / "copy"
        # (query value, the file it would name): each file exists, so only the
        # slug rule can reject it.
        for value, name in (("Bad_Slug", "Bad_Slug"), ("-lead", "-lead"),
                            ("a" * 65, "a" * 65), ("..%2Fescape", "../escape")):
            with self.subTest(value=value):
                self.prompt_file(copy, name, "hello")
                self.rejected(link("harness=claude&prompt=" + value))
        self.prompt_file(copy, "a" * 64, "hello")
        self.assertEqual(self.prompt("harness=claude&prompt=" + "a" * 64), "hello")

    def test_missing_slug_file_rejected(self):  # AC3-r5
        self.assertIn("missing", self.rejected(link("harness=claude&prompt=missing")))

    def test_invalid_utf8_rejected(self):  # AC3-r6
        self.prompt_file(self.home / "artifacts" / "copy", "s1", b"ok \xff\xfe bytes")
        self.rejected(link("harness=claude&prompt=s1"))
        self.rejected(link("harness=claude&text=%FF%FE"))

    def test_empty_after_trim_rejected(self):  # AC3-r7
        self.rejected(link("harness=claude&text=%20%20"))
        self.rejected(link("harness=claude&text="))
        self.prompt_file(self.home / "artifacts" / "copy", "blank", " \n\t\n")
        self.rejected(link("harness=claude&prompt=blank"))

    def test_4000_characters_accepted_4001_rejected(self):  # AC3-r8
        copy = self.home / "artifacts" / "copy"
        # Characters, not bytes: "é" is two bytes in UTF-8.
        self.prompt_file(copy, "max", "é" * 4000 + "\n")
        self.prompt_file(copy, "over", "é" * 4001)
        self.assertEqual(self.prompt("harness=claude&prompt=max"), "é" * 4000)
        self.assertEqual(self.prompt("harness=claude&text=" + "x" * 4000), "x" * 4000)
        self.rejected(link("harness=claude&prompt=over"))
        self.rejected(link("harness=claude&text=" + "x" * 4001))
        self.assert_launched(self.launch(link("harness=claude&prompt=max")))
