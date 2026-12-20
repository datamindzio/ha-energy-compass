"""FM-F9-19 (T-757): the flow card loads every file under a per-release URL.

The card script keeps its D1 URL (`/energy_compass_frontend/energy-compass-flow-card.js?v=<version>`)
and imports everything else from `/energy_compass_frontend/<version>/…`; the integration serves the
same directory under both prefixes (the versioned one first, so the longer prefix wins).
The node side is `custom_components/energy_compass/frontend/test-card-versioned.mjs`.
"""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.energy_compass import async_setup

COMPONENT = Path(__file__).parent.parent / "custom_components" / "energy_compass"
VERSION = json.loads((COMPONENT / "manifest.json").read_text())["version"]


pytestmark = pytest.mark.usefixtures("enable_custom_integrations")


@pytest.fixture
def seams(hass):
    http = SimpleNamespace(async_register_static_paths=AsyncMock())
    hass.http = http
    add_url = MagicMock()
    with patch("homeassistant.components.frontend.add_extra_js_url", add_url):
        yield SimpleNamespace(paths=http.async_register_static_paths, add_url=add_url)


async def test_the_frontend_directory_is_also_served_under_the_manifest_version(
    hass, seams
):
    assert await async_setup(hass, {}) is True
    (configs,) = seams.paths.await_args.args
    urls = [c.url_path for c in configs]
    assert urls == [
        f"/energy_compass_frontend/{VERSION}",
        "/energy_compass_frontend",
    ], "versioned prefix first, plain prefix kept"
    assert {Path(c.path) for c in configs} == {COMPONENT / "frontend"}
    seams.add_url.assert_called_once()
    assert seams.add_url.call_args.args[1] == (
        f"/energy_compass_frontend/energy-compass-flow-card.js?v={VERSION}"
    )
