"""Night balancing in Home Assistant: the switch, the plan and honest completion."""

from datetime import datetime, timedelta

from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.energy_compass.settings import default_configuration
from custom_components.energy_compass.sources.bindings import EntityBinding

# 23:00 UTC: inside the default 22:00-06:00 window.
START = "2026-12-05T23:00:00+00:00"
SWITCH = "switch.home_night_balancing"


def _config(*, evidence=True, **settings):
    config = default_configuration("EUR", "UTC")
    config["sources"].update(
        battery_enabled=True, soc=EntityBinding("sensor.soc").to_dict()
    )
    config["settings"].update(
        capacity_kwh=20,
        soc_ceiling=100,
        horizon_hours=3,
        display_horizon_hours=3,
        reference_horizon_hours=3,
        inverter_kw=5,
        grid_import_kw=7,
        minimum_mode_minutes=15,
        **settings,
    )
    if evidence:
        config["soc_estimator"] = {
            "bindings": {
                "voltage": {"entity_id": "sensor.pack_v"},
                "current": {"entity_id": "sensor.pack_a"},
            },
            "full_min_voltage": 551.5,
        }
    return config


def _sources(hass, *, volts=533, amps=0.5, soc=100):
    for entity, value, unit in (
        ("sensor.soc", soc, "%"),
        ("sensor.pack_v", volts, "V"),
        ("sensor.pack_a", amps, "A"),
    ):
        hass.states.async_set(
            entity, str(value), {"unit_of_measurement": unit}, force_update=True
        )


async def _setup(hass, config):
    entry = MockConfigEntry(
        domain="energy_compass", data=config, title="Home", version=3
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


async def _minutes(hass, freezer, count, **readings):
    for _ in range(count):
        freezer.tick(timedelta(minutes=1))
        _sources(hass, **readings)
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)


async def _switch(hass, service):
    await hass.services.async_call(
        "switch", service, {"entity_id": SWITCH}, blocking=True
    )
    await hass.async_block_till_done(wait_background_tasks=True)


def _night_rows(coordinator):
    return [row for row in coordinator.data["intervals"] if row.get("night_balance")]


async def test_the_switch_is_stored_and_forces_the_night_rows(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    _sources(hass, soc=50)
    entry = await _setup(hass, _config(evidence=False))
    state = hass.states.get(SWITCH)
    assert state.state == "off"
    assert state.attributes["night_balance_start"] == "22:00:00"
    assert state.attributes["night_balance_end"] == "06:00:00"
    assert not _night_rows(entry.runtime_data)

    await _switch(hass, "turn_on")
    assert hass.states.get(SWITCH).state == "on"
    assert entry.options["configuration"]["settings"]["night_balancing"] is True
    rows = _night_rows(entry.runtime_data)
    assert rows and len(rows) == len(entry.runtime_data.data["intervals"])
    assert {row["state"] for row in rows} == {"CHARGE_GRID"}
    assert all(row["balance_hold"] and row["discharge_kwh"] <= 1e-6 for row in rows)
    assert entry.runtime_data.balance_report()["state"] == "scheduled"

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert hass.states.get(SWITCH).state == "on"
    assert _night_rows(entry.runtime_data)

    await _switch(hass, "turn_off")
    assert hass.states.get(SWITCH).state == "off"
    await _minutes(hass, freezer, 2, soc=50)
    assert entry.runtime_data.data["status"] == "ready"
    assert not _night_rows(entry.runtime_data)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_pack_above_a_lower_ceiling_stays_plannable_after_switching_off(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    _sources(hass, soc=100)
    config = _config(evidence=False, night_balancing=True)
    config["settings"]["soc_ceiling"] = 95
    entry = await _setup(hass, config)
    assert entry.runtime_data.data["status"] == "ready", entry.runtime_data.data
    await _switch(hass, "turn_off")
    await _minutes(hass, freezer, 2, soc=100)
    assert entry.runtime_data.data["status"] == "ready", entry.runtime_data.data
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_full_soc_on_a_sagging_pack_does_not_complete(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    _sources(hass)
    entry = await _setup(hass, _config(night_balancing=True, lfp_balance=True))
    await _minutes(hass, freezer, 75, volts=533, amps=1.5)
    report = entry.runtime_data.balance_report()
    assert report["completion_evidence"] == "voltage"
    assert report["last_completed"] is None
    assert report["night_completed"] is False
    assert report["hold_progress_minutes"] == 0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_pack_held_at_the_top_completes_the_night_balance(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    _sources(hass)
    entry = await _setup(hass, _config(night_balancing=True, lfp_balance=True))
    await _minutes(hass, freezer, 65, volts=556, amps=-1.0)
    coordinator = entry.runtime_data
    report = coordinator.balance_report()
    assert report["night_completed"] is True
    assert report["phase"] == "ok"
    done = datetime.fromisoformat(report["last_completed"])
    assert done - datetime.fromisoformat(START) <= timedelta(minutes=63)
    assert hass.states.get(SWITCH).attributes["night_completed"] is True
    sensor = hass.states.get("sensor.home_battery_balance")
    assert sensor.attributes["night_balancing"] is True
    assert sensor.attributes["night_completed"] is True
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_top_without_a_balance_row_does_not_complete(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to("2026-12-05T12:00:00+00:00")
    _sources(hass)
    entry = await _setup(hass, _config(night_balancing=True))
    await _minutes(hass, freezer, 65, volts=556, amps=-1.0)
    assert entry.runtime_data.balance_report()["last_completed"] is None
    assert await hass.config_entries.async_unload(entry.entry_id)
