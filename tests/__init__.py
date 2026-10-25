"""gmap-73 / FR 23: pin the suite's gmap config before any test module loads.

`discover -s tests` and `discover -s tests/unit` both resolve the top-level
package here with the repo root on sys.path (via -m), so the direct import of
tests.fixtures works; Fixture.setUp re-pins as a backstop for tests that pop
the variable."""
from tests.fixtures import pin_config_home

pin_config_home()
