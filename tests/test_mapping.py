from pathlib import Path
from unittest.mock import patch
from fixtures import Fixture
from gmap import mapping, tracker


class Mapping(Fixture):
    def test_defaults_nesting_and_exact_conflicts(self):
        folders, warnings = mapping.discover(self.root)
        self.assertEqual(warnings, [])
        folder, reason = mapping.mapped(self.records[0], folders)
        self.assertEqual((folder["name"], reason), ("a", ""))
        child = self.root / "a" / "child"
        child.mkdir()
        (child / ".gmap.yaml").write_text("label: project:a\nname: Child\ndescription: Detail\n")
        folders, _ = mapping.discover(self.root)
        self.assertIn("conflicting", mapping.mapped(self.records[0], folders)[1])
        self.records[0]["labels"].append("project:b")
        self.assertIsNone(mapping.mapped(self.records[0], folders)[0])

    def test_invalid_manifests_do_not_hide_valid_descendants(self):
        child = self.root / "a" / "child"
        child.mkdir()
        (child / ".gmap.yaml").write_text("label: project:a\n")
        for content in ("label: project:a\nlabel: project:b\n", "version: true\nlabel: x",
                        "label: gmap:show", "label: 7", "label: x\nname: []",
                        "!!python/object/apply:os.system [false]", "[]"):
            with self.subTest(content=content):
                (self.root / "a" / ".gmap.yaml").write_text(content)
                folders, warnings = mapping.discover(self.root)
                self.assertTrue(warnings)
                self.assertEqual(mapping.mapped(self.records[0], folders)[0]["path"], child)

    def test_symlinks_nested_trackers_and_revalidation(self):
        (self.root / "a" / ".gmap.yaml").unlink()
        (self.root / "a" / ".gmap.yaml").symlink_to(self.root / "b" / ".gmap.yaml")
        (self.root / "linked").symlink_to(self.bin, target_is_directory=True)
        (self.root / "b" / ".beads").mkdir()
        folders, warnings = mapping.discover(self.root)
        self.assertEqual(folders, [])
        self.assertTrue(warnings)
        for folder in (self.bin, self.root / "linked", self.root / "b"):
            with self.assertRaises(ValueError):
                mapping.workspace(self.root, folder)
        with patch("gmap.mapping.os.walk", side_effect=ValueError("scan failed")):
            with self.assertRaises(ValueError):
                mapping.discover(self.root)

    def test_corrupt_live_payload_fails_closed(self):
        self.data["records"] = [dict(id="bad")]
        self.save()
        with self.assertRaisesRegex(ValueError, "malformed"):
            tracker.selected(self.root)

    def test_selected_omits_decision_records(self):
        self.records.append(dict(id="dec", title="dec", status="open", issue_type="decision",
                                 labels=["project:a", "gmap:show"]))
        self.save()
        found = {r["id"] for r in tracker.selected(self.root)}
        self.assertNotIn("dec", found)
        self.assertIn(self.records[0]["id"], found)
