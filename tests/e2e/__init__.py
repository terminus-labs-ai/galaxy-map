"""gmap-73 / FR 23: pin the suite's gmap config for `discover -s tests/e2e`.

The pin is eager.  Under that command the e2e package is imported when a test
module's `from tests.fixtures import ...` resolves tests first, but the eager
call here makes the pin independent of load order for any other entry point."""
import os
import sys


def _pin():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from tests.fixtures import pin_config_home

    pin_config_home()


_pin()
