"""Mu3Lab test suite.

Run with `make test` (or `python -m unittest discover -s tests -t .`); the
`-t .` makes this package initializer run before any test module imports ctl.
"""

import os
import tempfile
from pathlib import Path

# Tests must never read or write the host's real /srv/mu3lab state. Point the
# runtime root at a path that does not exist, matching a fresh CI machine.
_TEST_HOME = Path(tempfile.mkdtemp(prefix="mu3lab-tests-"))
os.environ["MU3LAB_RUNTIME_ROOT"] = str(_TEST_HOME / "runtime-root")
# Mu3Lab's isolated Docker folder lives in the temp directory and shares its contexts with the
# person's own Docker folder: keep both inside the test directory, away from the live ones.
tempfile.tempdir = str(_TEST_HOME)
os.environ["DOCKER_CONFIG"] = str(_TEST_HOME / "docker-config")

from ctl.manifest import catalog  # noqa: E402  (only now: ctl reads the settings above)

# Tests edit an app's files and read them again at once.
catalog.LOOK_AGAIN_SECONDS = 0
