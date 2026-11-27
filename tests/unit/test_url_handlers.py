"""gmap-118: the launch-link URL-handler installers and their README section
(launch-links spec increment 1, AC10, AC11; FR 15-17).

The installers run as real subprocesses of `contrib/url-handler/*.sh` with an
output-directory override (GMAP_HANDLER_DIR, XDG_DATA_HOME), HOME pointed at
an empty temp directory and a PATH that holds only a fixture bin (`gmap`,
`osacompile`, `lsregister`, `xdg-mime`, `update-desktop-database`,
`notify-send` and, off macOS, `plutil`: recorders) and a tools directory of
symlinks to the few POSIX tools the scripts use.  No handler is ever
registered on the test host.  On macOS the real `plutil` edits the fixture
app's Info.plist (a temp file, no system state), and the generated AppleScript
is syntax-checked by compiling it to a plain .scpt, never to an app.
"""
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, skipUnless

ROOT = Path(__file__).resolve().parents[2]
MACOS = ROOT / "contrib" / "url-handler" / "install-macos.sh"
LINUX = ROOT / "contrib" / "url-handler" / "install-linux.sh"
README = ROOT / "README.md"
URL = "gmap://start/vault/gmap-901?harness=devin&prompt=gmap-901-start"
STARTED = "gmap: started gmap-901 (devin); open with: gmap open gmap-901"
REAL_PLUTIL = sys.platform == "darwin" and shutil.which("plutil") == "/usr/bin/plutil"

# Records its argv, one JSON list per line, in <bin>/<name>.log.
RECORDER = (
    "import json, sys\nfrom pathlib import Path\n"
    "with open(Path(sys.argv[0]).with_suffix('.log'), 'a') as f:\n"
    "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
)
# osacompile -o <app> <source>: an app skeleton with the Info.plist keys real
# osacompile writes (no CFBundleIdentifier, no URL types); the source is kept
# beside the log so the test can read what the installer compiled.
OSACOMPILE = RECORDER + (
    "import plistlib, shutil\n"
    "_, app, source = sys.argv[1:]\n"
    "contents = Path(app) / 'Contents'\n"
    "(contents / 'Resources' / 'Scripts').mkdir(parents=True)\n"
    "(contents / 'Info.plist').write_bytes(plistlib.dumps({\n"
    "    'CFBundleExecutable': 'applet', 'CFBundleName': Path(app).stem,\n"
    "    'CFBundlePackageType': 'APPL', 'CFBundleSignature': 'aplt'}))\n"
    "shutil.copy(source, Path(sys.argv[0]).with_suffix('.source'))\n"
)
# Off macOS only: `plutil -replace <key> -string|-bool|-json <value> <file>`.
PLUTIL = RECORDER + (
    "import plistlib\n"
    "verb, key, kind, value, file = sys.argv[1:]\n"
    "assert verb == '-replace', verb\n"
    "data = plistlib.loads(Path(file).read_bytes())\n"
    "data[key] = {'-string': lambda v: v, '-bool': lambda v: v in ('YES', 'true'),\n"
    "             '-json': json.loads}[kind](value)\n"
    "Path(file).write_bytes(plistlib.dumps(data))\n"
)
# gmap launch <url>: records argv; GMAP_FIXTURE_STATUS 0 prints the started
# line on stdout, anything else prints a failure on stderr; exits with it.
GMAP = RECORDER + (
    "import os\n"
    "status = int(os.environ.get('GMAP_FIXTURE_STATUS', '0'))\n"
    "print('" + STARTED + "' if status == 0 else 'gmap: launch: boom',\n"
    "      file=sys.stdout if status == 0 else sys.stderr)\n"
    "sys.exit(status)\n"
)
TOOLS = ("bash", "cat", "chmod", "mkdir", "mktemp", "rm", "sed")


def applescript(path, gmap):
    """The handler source, written out by hand for the installer's PATH and
    gmap path (neither holds a quote or backslash here)."""
    return (
        "on open location theURL\n"
        "\ttry\n"
        f'\t\tset theResult to do shell script "PATH=" & quoted form of "{path}"'
        f' & " " & quoted form of "{gmap}" & " launch " & quoted form of theURL\n'
        '\t\tdisplay notification theResult with title "gmap"\n'
        "\ton error errorMessage\n"
        '\t\tdisplay notification errorMessage with title "gmap"\n'
        "\tend try\n"
        "end open location\n"
    )


class Installer(TestCase):
    """A temp HOME, a fixture bin and a tools dir; self.env runs a script."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.tmp = Path(self.temp.name)
        self.bin = self.tmp / "bin"
        self.tools = self.tmp / "tools"
        self.home = self.tmp / "home"
        for directory in (self.bin, self.tools, self.home, self.tmp / "t"):
            directory.mkdir()
        tools = TOOLS + (("plutil",) if REAL_PLUTIL else ())
        for tool in tools:
            os.symlink(shutil.which(tool), self.tools / tool)
        self.fixture("gmap", GMAP)
        self.path = f"{self.bin}:{self.tools}"
        self.env = {"PATH": self.path, "HOME": str(self.home), "TMPDIR": str(self.tmp / "t")}

    def fixture(self, name, body=RECORDER):
        path = self.bin / name
        path.write_text(f"#!{sys.executable}\n{body}")
        path.chmod(0o755)

    def calls(self, name):
        log = self.bin / f"{name}.log"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def run_script(self, script, **env):
        result = subprocess.run([str(script)], env={**self.env, **env}, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def assert_only_fixtures(self, *names):
        """No real registration tool is reachable: each name resolves to the
        recorder, every other one to nothing."""
        for name in ("osacompile", "lsregister", "xdg-mime", "update-desktop-database",
                     "notify-send"):
            expected = str(self.bin / name) if name in names else None
            self.assertEqual(shutil.which(name, path=self.path), expected, name)


class MacosInstaller(Installer):

    def setUp(self):
        super().setUp()
        self.fixture("osacompile", OSACOMPILE)
        self.fixture("lsregister")
        if not REAL_PLUTIL:
            self.fixture("plutil", PLUTIL)
        self.dir = self.tmp / "apps"
        self.app = self.dir / "GmapLaunch.app"
        self.assert_only_fixtures("osacompile", "lsregister")

    def plist(self):
        return plistlib.loads((self.app / "Contents" / "Info.plist").read_bytes())

    def test_ac11_r1_app_claims_gmap_scheme_as_agent_app(self):  # AC11-r1
        self.run_script(MACOS, GMAP_HANDLER_DIR=str(self.dir))
        [argv] = self.calls("osacompile")
        self.assertEqual(argv[:2], ["-o", str(self.app)])
        plist = self.plist()
        self.assertEqual(plist["CFBundleURLTypes"],
                         [{"CFBundleURLName": "com.divante.gmap-launch",
                           "CFBundleURLSchemes": ["gmap"]}])
        self.assertIs(plist["LSUIElement"], True)
        self.assertEqual(plist["CFBundleIdentifier"], "com.divante.gmap-launch")
        self.assertEqual(plist["CFBundleExecutable"], "applet")  # osacompile's keys kept

    def test_ac11_r1_source_runs_gmap_launch_with_quoted_url_and_notifies(self):  # AC11-r1
        self.run_script(MACOS, GMAP_HANDLER_DIR=str(self.dir))
        source = (self.bin / "osacompile.source").read_text()
        self.assertEqual(source, applescript(self.path, str(self.bin / "gmap")))

    def test_ac11_r1_registers_the_app_with_lsregister(self):  # AC11-r1
        result = self.run_script(MACOS, GMAP_HANDLER_DIR=str(self.dir))
        self.assertEqual(self.calls("lsregister"), [["-f", str(self.app)]])
        self.assertEqual(result.stdout, f"install-macos: {self.app} handles gmap:// links\n")

    def test_ac11_r1_no_register_switch_builds_without_lsregister(self):  # AC11-r1
        result = self.run_script(MACOS, GMAP_HANDLER_DIR=str(self.dir),
                                 GMAP_HANDLER_NO_REGISTER="1")
        self.assertEqual(self.calls("lsregister"), [])
        self.assertEqual(self.plist()["CFBundleURLTypes"][0]["CFBundleURLSchemes"], ["gmap"])
        self.assertEqual(result.stdout, f"install-macos: built {self.app} (not registered)\n")

    def test_ac11_r1_default_dir_is_home_applications(self):  # AC11-r1
        self.run_script(MACOS, GMAP_HANDLER_NO_REGISTER="1")
        self.assertEqual(self.calls("osacompile")[0][:2],
                         ["-o", str(self.home / "Applications" / "GmapLaunch.app")])

    def test_ac11_r1_quote_and_backslash_in_paths_are_escaped(self):  # AC11-r1
        self.env["PATH"] = self.path = f'{self.bin}:{self.tools}:/x"y\\z'
        self.run_script(MACOS, GMAP_HANDLER_DIR=str(self.dir), GMAP_HANDLER_NO_REGISTER="1")
        source = (self.bin / "osacompile.source").read_text()
        self.assertIn(f'quoted form of "{self.bin}:{self.tools}:/x\\"y\\\\z" & " "', source)

    @skipUnless(sys.platform == "darwin" and Path("/usr/bin/osacompile").exists(),
                "needs the real macOS osacompile")
    def test_ac11_r1_source_compiles(self):  # AC11-r1
        self.run_script(MACOS, GMAP_HANDLER_DIR=str(self.dir), GMAP_HANDLER_NO_REGISTER="1")
        # A plain compiled script, not an app bundle: nothing LaunchServices reads.
        result = subprocess.run(["/usr/bin/osacompile", "-o", str(self.tmp / "check.scpt"),
                                 str(self.bin / "osacompile.source")],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)


class LinuxInstaller(Installer):

    def setUp(self):
        super().setUp()
        self.fixture("xdg-mime")
        self.fixture("update-desktop-database")
        self.data = self.tmp / "data"
        self.entry = self.data / "applications" / "gmap-launch.desktop"
        self.wrapper = self.data / "gmap" / "gmap-url-handler"

    def install(self, **env):
        return self.run_script(LINUX, XDG_DATA_HOME=str(self.data), **env)

    def desktop(self):
        lines = self.entry.read_text().splitlines()
        self.assertEqual(lines[0], "[Desktop Entry]")
        return dict(line.split("=", 1) for line in lines[1:])

    def handle(self, url, status):
        """Run the entry's Exec as a desktop launcher does: %u becomes the URL."""
        argv = [url if word == "%u" else word for word in shlex.split(self.desktop()["Exec"])]
        return subprocess.run(argv, env={**self.env, "GMAP_FIXTURE_STATUS": str(status)},
                              capture_output=True, text=True, timeout=30)

    def test_ac11_r2_entry_claims_scheme_and_execs_gmap_launch(self):  # AC11-r2
        self.assert_only_fixtures("xdg-mime", "update-desktop-database")
        result = self.install()
        entry = self.desktop()
        self.assertEqual(entry["MimeType"], "x-scheme-handler/gmap;")
        self.assertEqual(entry["Exec"], f"{self.wrapper} {self.bin / 'gmap'} launch %u")
        self.assertEqual(entry["Type"], "Application")
        self.assertEqual(self.calls("xdg-mime"),
                         [["default", "gmap-launch.desktop", "x-scheme-handler/gmap"]])
        self.assertEqual(self.calls("update-desktop-database"),
                         [[str(self.data / "applications")]])
        self.assertEqual(result.stdout, f"install-linux: {self.entry} handles gmap:// links\n")

    def test_ac11_r2_default_data_dir_and_no_register_switch(self):  # AC11-r2
        result = self.run_script(LINUX, GMAP_HANDLER_NO_REGISTER="1")
        entry = self.home / ".local" / "share" / "applications" / "gmap-launch.desktop"
        self.assertIn("MimeType=x-scheme-handler/gmap;\n", entry.read_text())
        self.assertEqual(self.calls("xdg-mime"), [])
        self.assertEqual(result.stdout, f"install-linux: wrote {entry} (not registered)\n")

    def test_ac11_r2_unsafe_exec_path_is_refused(self):  # AC11-r2
        spaced = self.tmp / "my bin"
        self.bin.rename(spaced)
        self.env["PATH"] = f"{spaced}:{self.tools}"
        result = subprocess.run([str(LINUX)], env={**self.env, "XDG_DATA_HOME": str(self.data)},
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 1)
        self.assertIn(f"install-linux: {spaced}/gmap: an Exec path", result.stderr)
        self.assertFalse(self.entry.exists())

    def test_ac11_r3_without_notify_send_runs_launch_and_keeps_status(self):  # AC11-r3
        self.assert_only_fixtures("xdg-mime", "update-desktop-database")
        self.install()
        for status, out in ((0, STARTED), (1, "gmap: launch: boom")):
            with self.subTest(status=status):
                (self.bin / "gmap.log").unlink(missing_ok=True)
                result = self.handle(URL, status)
                self.assertEqual(result.returncode, status)
                self.assertEqual(self.calls("gmap"), [["launch", URL]])
                self.assertEqual(result.stdout, out + "\n")
                self.assertEqual(result.stderr, "")
                self.assertNotIn("notify-send", result.stdout)

    def test_ac11_r3_with_notify_send_shows_the_result(self):  # AC11-r3 (FR 16)
        self.fixture("notify-send")
        self.install()
        result = self.handle(URL, 1)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.calls("notify-send"), [["gmap", "gmap: launch: boom"]])


def section(heading):
    """The README lines under `heading` up to the next heading of its level or
    higher outside a code fence, joined, with a leading newline."""
    lines = README.read_text().splitlines()
    level = len(heading.split(" ")[0])
    start = lines.index(heading)
    fenced, out = False, []
    for line in lines[start + 1:]:
        if line.lstrip().startswith(("~~~", "```")):
            fenced = not fenced
        elif not fenced and re.match(rf"#{{1,{level}}} ", line):
            break
        out.append(line)
    return "\n" + "\n".join(out) + "\n"


class ReadmeLaunchLinks(TestCase):
    """AC10: G reads the README; these pin the facts it must carry."""

    def test_ac10_r1_commands_list_gmap_launch(self):  # AC10-r1
        self.assertIn("\ngmap launch <text>", section("## Commands"))

    def test_ac10_r2_grammar_roots_prompt_dir_routing_and_existing_session(self):  # AC10-r2
        text = section("## Launch links")
        for fact in ("gmap://start/<alias>/<bead-id>?harness=<name>[&agent=<name>]"
                     "[&prompt=<slug>|&text=<url-encoded text>]",
                     "[roots]", 'prompt_dir = "~/artifacts/copy"',
                     "started <bead> (<harness>); open with: gmap open <bead>",
                     "sidebar did not take the request; nothing launched",
                     "already has a session (<state>, <harness>); open with: gmap open <bead>"):
            with self.subTest(fact=fact):
                self.assertIn(fact, text)

    def test_ac10_r3_tmux_binding_and_combined_form(self):  # AC10-r3
        text = section("### tmux double-click")
        here = ("\n%hidden GMAP_HERE='#{&&:#{m:*gmap://start/*,#{mouse_line}},"
                "#{!:#{m/r:^(tmux|ssh|mosh-client)$,#{pane_current_command}}}}'\n")
        launch = ("\n%hidden GMAP_LAUNCH='tmux display-message "
                  "\"$(gmap launch #{q:mouse_line} 2>&1 | tail -n 1)\"'\n")
        second = ('\nbind -n SecondClick1Pane if -F "$GMAP_HERE" '
                  "{ select-pane -t = } { send -M }\n")
        binding = ('\nbind -n DoubleClick1Pane if -F "$GMAP_HERE" '
                   '{ run-shell -b "$GMAP_LAUNCH" } { ')
        for fact in (here, launch, second):
            with self.subTest(fact=fact):
                self.assertEqual(text.count(fact), 1)
        self.assertEqual(text.count(binding), 2)  # alone, and wrapping another scheme's
        self.assertIn(binding + "if -F '#{m:*other://*,#{mouse_line}}'", text)
        self.assertNotIn("#{!:#{mouse_any_flag}}", text)

    def test_ac10_r4_both_installer_commands(self):  # AC10-r4
        text = section("### URL handlers")
        self.assertIn("\ncontrib/url-handler/install-macos.sh\n", text)
        self.assertIn("\ncontrib/url-handler/install-linux.sh\n", text)

    def test_ac10_r5_devin_example_injects_argv_after_double_dash(self):  # AC10-r5
        text = section("### Example: Devin")
        self.assertIn('\ncommand = ["devin", "--"]\n', text)
        self.assertIn('\ninject = "argv"\n', text)
