"""Shared clean-up for tests that save a flow and so start an entry setup."""

from homeassistant import config_entries


async def async_settle_and_unload(hass) -> None:
    """Let the setup or reload a flow save started finish, then unload it.

    The `hass` fixture unloads only LOADED entries: a setup still in progress at
    teardown finishes after the stop and leaves the WindowNotifier's per-minute timer.
    """
    await hass.async_block_till_done(wait_background_tasks=True)
    for entry in hass.config_entries.async_entries("energy_compass"):
        if entry.state is config_entries.ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
