"""Night balancing in Home Assistant: the switch, the plan and honest completion."""

from datetime import datetime, timedelta

import pytest
from homeassistant.config_entries import ConfigEntryDisabler
from homeassistant.helpers import issue_registry as ir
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


async def test_a_bms_cut_off_at_the_top_completes_on_the_relaxed_pack(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    _sources(hass)
    entry = await _setup(hass, _config(night_balancing=True, lfp_balance=True))
    await _minutes(hass, freezer, 5, volts=553, amps=-8.0)
    await _minutes(hass, freezer, 1, volts=553, amps=-0.8)
    await _minutes(hass, freezer, 60, volts=541, amps=0.0)
    assert entry.runtime_data.balance_report()["night_completed"] is True
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_pack_idle_after_the_top_outside_a_balance_row_does_not_complete(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to("2026-12-05T12:00:00+00:00")
    _sources(hass)
    entry = await _setup(hass, _config(night_balancing=True))
    await _minutes(hass, freezer, 5, volts=553, amps=-8.0)
    await _minutes(hass, freezer, 70, volts=541, amps=0.0)
    report = entry.runtime_data.balance_report()
    assert report["last_completed"] is None
    assert report["hold_progress_minutes"] == 0
    assert await hass.config_entries.async_unload(entry.entry_id)


async def _rest_after_cut_off(hass, freezer):
    """Reach the top in the night row, let the charge end, rest below the top."""
    _sources(hass)
    entry = await _setup(hass, _config(night_balancing=True, lfp_balance=True))
    await _minutes(hass, freezer, 5, volts=553, amps=-8.0)
    await _minutes(hass, freezer, 1, volts=553, amps=-0.8)
    await _minutes(hass, freezer, 20, volts=541, amps=0.0)
    return entry


async def test_a_restart_mid_rest_keeps_counting(
    recorder_mock, hass, hass_storage, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    entry = await _rest_after_cut_off(hass, freezer)
    before = entry.runtime_data
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data is not before
    await _minutes(hass, freezer, 40, volts=541, amps=0.0)
    report = entry.runtime_data.balance_report()
    assert report["night_completed"] is True
    done = datetime.fromisoformat(report["last_completed"])
    assert done - datetime.fromisoformat(START) <= timedelta(minutes=63)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_latch_is_stored_while_only_it_changes(
    recorder_mock, hass, hass_storage, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    _sources(hass)
    entry = await _setup(hass, _config(night_balancing=True, lfp_balance=True))
    key = f"energy_compass.{entry.entry_id}.balance"
    await _minutes(hass, freezer, 3, volts=553, amps=-8.0)
    # Still charging below the top: no minute counts, the top stays remembered.
    await _minutes(hass, freezer, 3, volts=545, amps=-8.0)
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    stored = hass_storage[key]["data"]
    assert stored["hold_started_at"] is None
    assert stored["top_latch"] == {
        "seen_at": entry.runtime_data._top_latch.seen_at.isoformat(),
        "cut_off": False,
    }
    # A discharge forgets the top, in the store too.
    await _minutes(hass, freezer, 1, volts=541, amps=8.0)
    freezer.tick(timedelta(seconds=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert "top_latch" not in hass_storage[key]["data"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_restart_after_the_max_gap_forgets_the_top(
    recorder_mock, hass, hass_storage, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    entry = await _rest_after_cut_off(hass, freezer)
    assert await hass.config_entries.async_unload(entry.entry_id)
    key = f"energy_compass.{entry.entry_id}.balance"
    assert "top_latch" in hass_storage[key]["data"]
    freezer.tick(timedelta(minutes=11))
    _sources(hass, volts=541, amps=0.0)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data._top_latch is None
    await _minutes(hass, freezer, 70, volts=541, amps=0.0)
    report = entry.runtime_data.balance_report()
    assert report["last_completed"] is None
    assert report["hold_progress_minutes"] == 0
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("how", ["unload", "disable"])
async def test_the_direction_issue_leaves_with_the_entry(
    recorder_mock, hass, enable_custom_integrations, freezer, how
):
    freezer.move_to(START)
    _sources(hass)
    config = _config(night_balancing=True)
    del config["soc_estimator"]["bindings"]["current"]
    entry = await _setup(hass, config)
    issue = f"{entry.entry_id}_balance_direction"
    registry = ir.async_get(hass)
    assert registry.async_get_issue("energy_compass", issue)
    if how == "unload":
        assert await hass.config_entries.async_unload(entry.entry_id)
    else:
        await hass.config_entries.async_set_disabled_by(
            entry.entry_id, ConfigEntryDisabler.USER
        )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not registry.async_get_issue("energy_compass", issue)


@pytest.mark.parametrize("wanted", ["night_balancing", "lfp_balance"])
async def test_a_missing_battery_direction_is_reported(
    recorder_mock, hass, enable_custom_integrations, freezer, wanted
):
    freezer.move_to(START)
    _sources(hass)
    config = _config(**{wanted: True})
    del config["soc_estimator"]["bindings"]["current"]
    entry = await _setup(hass, config)
    issue = f"{entry.entry_id}_balance_direction"
    registry = ir.async_get(hass)
    assert registry.async_get_issue("energy_compass", issue)
    report = entry.runtime_data.balance_report()
    assert report["completion_missing_source"] == "battery_direction"
    state = hass.states.get(SWITCH)
    assert state.attributes["completion_missing_source"] == "battery_direction"

    fixed = _config(**{wanted: True})
    await entry.runtime_data.async_apply_configuration(fixed)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert not registry.async_get_issue("energy_compass", issue)
    assert entry.runtime_data.balance_report()["completion_missing_source"] is None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_no_direction_issue_while_no_balance_is_wanted(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    _sources(hass)
    config = _config()
    del config["soc_estimator"]["bindings"]["current"]
    entry = await _setup(hass, config)
    issue = f"{entry.entry_id}_balance_direction"
    registry = ir.async_get(hass)
    assert not registry.async_get_issue("energy_compass", issue)
    await _switch(hass, "turn_on")
    assert registry.async_get_issue("energy_compass", issue)
    await _switch(hass, "turn_off")
    assert not registry.async_get_issue("energy_compass", issue)
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_switching_off_in_a_reloading_options_save_stamps_the_drain(
    recorder_mock, hass, enable_custom_integrations, freezer
):
    freezer.move_to(START)
    _sources(hass, soc=100)
    config = _config(evidence=False, night_balancing=True)
    config["name"] = "Home"
    config["settings"]["soc_ceiling"] = 95
    entry = await _setup(hass, config)
    before = entry.runtime_data
    flow = hass.config_entries.options
    fid = (await flow.async_init(entry.entry_id))["flow_id"]
    await flow.async_configure(fid, {"next_step_id": "battery"})
    await flow.async_configure(fid, {"night_balancing": False})
    # A new name needs the entry reloaded: the running coordinator never sees it.
    await flow.async_configure(fid, {"next_step_id": "installation"})
    await flow.async_configure(
        fid,
        {
            "name": "Renamed",
            "currency": "EUR",
            "timezone": "UTC",
            "preset": "generic",
            "pv_enabled": False,
            "battery_enabled": True,
        },
    )
    await flow.async_configure(fid, {"next_step_id": "preview"})
    result = await flow.async_configure(fid, {"confirm": True})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.runtime_data is not before
    saved = entry.options["configuration"]
    assert saved["settings"]["night_balancing"] is False
    assert saved["night_balancing_off_at"] == START
    await _minutes(hass, freezer, 2, soc=100)
    assert entry.runtime_data.data["status"] == "ready", entry.runtime_data.data
    assert await hass.config_entries.async_unload(entry.entry_id)
