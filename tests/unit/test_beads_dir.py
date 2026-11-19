"""fleet-100 / dec-815: BEADS_DIR selects the client directory, as for bd.

With BEADS_DIR set, every tracker call passes it as --db and verify requires
bd to report it as the effective directory; without it the root's own .beads
is used. No other BEADS_*/BD_* variable reaches bd either way."""
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.append(str(Path(__file__).resolve().parents[1]))
from fixtures import Fixture
from gmap import tracker


class BeadsDir(Fixture):
    def setUp(self):
        super().setUp()
        self.client = Path(self.temp.name) / "client" / "obsidian"
        self.client.mkdir(parents=True)

    def calls(self):
        return [json.loads(line) for line in (self.root / "reads.log").read_text().splitlines()]

    def databases(self):
        return {call[call.index("--db") + 1] for call in self.calls()}

    def test_beads_dir_is_the_database_for_reads_and_writes(self):
        self.data["context"] = str(self.client)
        self.save()
        with patch.dict(os.environ, {"BEADS_DIR": str(self.client)}):
            tracker.candidates(self.root, "project:a")
            tracker.select(self.root, "work-c")
        self.assertEqual(self.databases(), {str(self.client)})

    def test_beads_dir_and_other_overrides_never_reach_bd(self):
        self.data["context"] = str(self.client)
        self.save()
        observed = []
        real_run = tracker.subprocess.run
        def run(*args, **kwargs):
            observed.append(kwargs["env"])
            return real_run(*args, **kwargs)
        with patch.dict(os.environ, {"BEADS_DIR": str(self.client), "BEADS_DB": "/foreign",
                                     "BD_TEST": "foreign"}), \
                patch("gmap.tracker.subprocess.run", side_effect=run):
            tracker.select(self.root, "work-c")
        self.assertTrue(observed)
        self.assertTrue(all(not any(k.startswith(("BEADS_", "BD_")) for k in env)
                            for env in observed))

    def test_verify_rejects_the_root_tracker_when_beads_dir_names_another(self):
        with patch.dict(os.environ, {"BEADS_DIR": str(self.client)}):
            with self.assertRaisesRegex(ValueError, "effective database"):
                tracker.verify(self.root)

    def test_unset_or_empty_beads_dir_uses_the_root_tracker(self):
        os.environ.pop("BEADS_DIR", None)
        tracker.verify(self.root)
        with patch.dict(os.environ, {"BEADS_DIR": ""}):
            tracker.verify(self.root)
        self.assertEqual(self.databases(), {str(self.root / ".beads")})

    def test_beads_dir_must_be_a_real_directory(self):
        link = Path(self.temp.name) / "link"
        link.symlink_to(self.client)
        for value in (str(link), str(Path(self.temp.name) / "missing")):
            with self.subTest(value=value), patch.dict(os.environ, {"BEADS_DIR": value}):
                with self.assertRaisesRegex(ValueError, "direct real directory"):
                    tracker.verify(self.root)

    def test_fixture_ignores_the_callers_beads_dir(self):
        self.assertFalse("BEADS_DIR" in os.environ, "the caller's BEADS_DIR leaked into the fixture")
