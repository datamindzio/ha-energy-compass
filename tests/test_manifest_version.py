"""The manifest is read once, while Home Assistant imports the integration off the loop.

The `atlas` package is imported lazily and the Atlas attributes are built on the event loop,
so neither may open `manifest.json` (Home Assistant reports it as a blocking call).
"""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# A fresh interpreter: the modules under test must not be imported already.
SCRIPT = """
import builtins
import io
import json
from pathlib import Path

manifest = Path("custom_components/energy_compass/manifest.json")
expected = json.loads(manifest.read_text())["version"]

# What Home Assistant imports in its import executor.
import custom_components.energy_compass

real_open = io.open


def guarded_open(file, *args, **kwargs):
    if str(file).endswith("manifest.json"):
        raise AssertionError("manifest.json opened after the integration import")
    return real_open(file, *args, **kwargs)


builtins.open = io.open = guarded_open

# What runs on the event loop later.
from custom_components.energy_compass.atlas import build_attrs

attrs = build_attrs({}, {"pv_kwp": 5.0})
assert attrs["compass_version"] == expected, attrs["compass_version"]
"""


def test_atlas_attrs_do_not_read_the_manifest_on_the_event_loop():
    result = subprocess.run(
        [sys.executable, "-c", SCRIPT],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stderr
