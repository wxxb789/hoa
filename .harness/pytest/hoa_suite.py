"""Suite-wide pytest settings. `pytest.ini` loads this with `-p`, before any conftest or test module.

It turns off `gh` telemetry and, on Windows, puts the test process and every Python child it launches
under the no-window guard in `nowindow/`.
"""

import os
import runpy
from pathlib import Path

# gh otherwise spawns a detached telemetry child that recreates its state folder inside a test root during cleanup.
os.environ["GH_TELEMETRY"] = "false"

if os.name == "nt":
    guard_dir = Path(__file__).resolve().parent / "nowindow"
    runpy.run_path(str(guard_dir / "sitecustomize.py"))
    guard = str(guard_dir)
    paths = [path for path in os.environ.get("PYTHONPATH", "").split(os.pathsep) if path]
    # Keep an explicit host guard first, but make our entry survive child cwd changes.
    paths = [guard if os.path.normcase(os.path.abspath(path)) == os.path.normcase(guard) else path for path in paths]
    if guard not in paths:
        paths.append(guard)
    os.environ["PYTHONPATH"] = os.pathsep.join(paths)
