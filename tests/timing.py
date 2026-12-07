"""Scale for the sub-second UI bounds in the e2e tests.

Hosted CI runners, macOS ones above all, stall a process for longer than the
redraw and spinner bounds allow. On CI (the CI variable is set) the bounds are
doubled; local runs keep the specified bounds.
"""

import os

TIMING_SCALE = 2 if os.environ.get("CI") else 1
