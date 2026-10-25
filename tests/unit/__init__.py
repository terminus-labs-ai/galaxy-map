"""gmap-73 / FR 23: pin the suite's gmap config for `discover -s tests/unit`.

Under that command this package is imported after tests (both are imported
per the discovery facts) with the repo root on sys.path, so the direct import
works; Fixture.setUp re-pins as a backstop for tests that pop the variable."""
from tests.fixtures import pin_config_home

pin_config_home()
