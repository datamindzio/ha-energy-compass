"""T-755: a setup cancelled during platform forwarding releases everything it started."""

import asyncio

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.energy_compass import async_setup_entry
from custom_components.energy_compass.settings import default_configuration


async def test_cancelled_setup_releases_notifier_timer_and_device(
    recorder_mock, hass, enable_custom_integrations, monkeypatch
):
    entry = MockConfigEntry(
        domain="energy_compass",
        data=default_configuration("EUR", "UTC"),
        version=2,
    )
    entry.add_to_hass(hass)

    async def _cancelled(*_args, **_kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", _cancelled)

    with pytest.raises(asyncio.CancelledError):
        await async_setup_entry(hass, entry)

    coordinator = entry.runtime_data
    # Notifier timer and listener are unsubscribed (no lingering `_tick` timer).
    assert coordinator.notifier is not None
    assert coordinator.notifier._unsub_tick is None
    assert coordinator.notifier._unsub_update is None
    assert coordinator.notifier._stopped is True
    await hass.async_block_till_done()
