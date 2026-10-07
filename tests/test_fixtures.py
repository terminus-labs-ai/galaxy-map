from fixtures import Fixture
import os
from pathlib import Path
import tempfile
from gmap import sessions


class FixtureTempdirIsolation(Fixture):
    def test_locks_land_inside_the_test_own_temporary_directory(self):
        self.assertEqual(tempfile.gettempdir(), self.temp.name)
        self.assertEqual(self.env["TMPDIR"], self.temp.name)
        with sessions.controller(self.root):
            lock = (Path(self.temp.name) / f"gmap-{os.getuid()}"
                    / sessions.identity(self.root, "controller"))
            self.assertTrue(lock.exists())
