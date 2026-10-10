import hashlib
from pathlib import Path
import unittest
from gmap import sessions


class Identity(unittest.TestCase):
    def test_work_name_is_readable_and_workspace_scoped(self):
        root = Path("/data/obsidian")
        expected = hashlib.sha256(str(root).encode()).hexdigest()[:12]
        self.assertEqual(sessions.identity(root, "nsr2-57"), f"gmap-nsr2-57-{expected}")
        self.assertNotEqual(sessions.identity(root, "nsr2-57"),
                            sessions.identity(Path("/other/vault"), "nsr2-57"))

    def test_tmux_unsafe_characters_are_escaped_without_aliasing(self):
        names = [sessions.identity("/vault", bead)
                 for bead in ("task.1", "task:1", "task%2E1", "task-1")]
        self.assertEqual(len(set(names)), 4)
        self.assertTrue(all("." not in name and ":" not in name for name in names))
        self.assertIn("task%2E1", names[0])

    def test_internal_frontend_and_controller_names_stay_stable(self):
        for key in ("controller", "\0sidebar"):
            old = "gmap-" + hashlib.sha256(("/vault\0" + key).encode()).hexdigest()
            self.assertEqual(sessions.identity("/vault", key), old)
