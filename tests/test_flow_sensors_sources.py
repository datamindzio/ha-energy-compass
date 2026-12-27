"""S-067 (T-690): the Home Assistant reads of the `flow_*` sensors are the integration's own.

The acceptance file (`test_flow_card_ha.py`) binds sources the way a hand-made fixture does (unit W, multiplier 1).
The config flow stores a W power source as `NumericSetting(unit="kW", source_unit="W", multiplier=sign * 0.001)`
(`source_flow.py`), so a sensor that skipped `resolve_numeric` read such a source 1000 times too small. These tests bind sources
as the config flow does and pin the rows `atlas/mapping.py` reads: the battery charge/discharge split, the recorder load
source and `soc_options`.
"""

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.energy_compass.config_models import EntityBinding, NumericSetting
from custom_components.energy_compass.coordinator import EnergyCompassCoordinator
from custom_components.energy_compass.settings import DOMAIN, default_configuration

pytestmark = pytest.mark.usefixtures("recorder_mock", "enable_custom_integrations")

NO_VALUE = ("unavailable", "unknown")


@pytest.fixture
def expected_lingering_timers() -> bool:
    return True


def flow_power(entity_id, sign=1):
    """A W source exactly as the config flow stores it."""
    return NumericSetting(
        entity=EntityBinding(entity_id),
        unit="kW",
        source_unit="W",
        multiplier=sign * 0.001,
    ).to_dict()


def put(hass, entity_id, value, unit="W"):
    hass.states.async_set(entity_id, str(value), {"unit_of_measurement": unit})


async def make_entry(hass, change):
    config = default_configuration("EUR", "UTC")
    change(config)
    entry = MockConfigEntry(
        domain=DOMAIN, data=config, options={}, title="Synthetic", version=3
    )
    entry.add_to_hass(hass)
    with patch.object(EnergyCompassCoordinator, "async_recalculate", AsyncMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def flow(hass, entry, key):
    found = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_{key}"
    )
    assert found, key
    return hass.states.get(found)


@pytest.fixture
async def unload(hass):
    entries = []
    yield entries
    for entry in entries:
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)


async def test_a_config_flow_w_source_reads_in_watts_not_a_thousandth(hass, unload):
    put(hass, "sensor.pv", 3000)
    put(hass, "sensor.grid_in", 400)
    put(hass, "sensor.grid_out", 0)
    put(hass, "sensor.battery", -1500)
    put(hass, "sensor.load", 800)

    def bind(config):
        measurements = config["measurements"]
        measurements["pv_power"] = flow_power("sensor.pv")
        measurements["grid_import_power"] = flow_power("sensor.grid_in")
        measurements["grid_export_power"] = flow_power("sensor.grid_out")
        measurements["battery_power"] = flow_power("sensor.battery")
        measurements["load_power"] = flow_power("sensor.load")

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert float(flow(hass, entry, "flow_pv_power").state) == 3000
    assert float(flow(hass, entry, "flow_grid_power").state) == 400
    assert float(flow(hass, entry, "flow_battery_power").state) == -1500
    assert float(flow(hass, entry, "flow_load_power").state) == 800


async def test_the_sign_of_a_config_flow_source_is_kept(hass, unload):
    put(hass, "sensor.battery", 1200)  # this inverter reports charging as +
    put(hass, "sensor.pv", 100)

    def bind(config):
        config["measurements"]["battery_power"] = flow_power("sensor.battery", -1)
        config["measurements"]["pv_power"] = flow_power("sensor.pv")

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert float(flow(hass, entry, "flow_battery_power").state) == -1200
    put(hass, "sensor.battery", -700)
    await hass.async_block_till_done()
    assert float(flow(hass, entry, "flow_battery_power").state) == 700


async def test_a_kw_entity_on_a_w_setting_is_a_unit_mismatch_not_a_number(hass, unload):
    put(hass, "sensor.pv", 3, "kW")

    def bind(config):
        config["measurements"]["pv_power"] = flow_power("sensor.pv")

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert flow(hass, entry, "flow_pv_power").state in NO_VALUE


async def test_a_split_battery_is_discharge_minus_charge(hass, unload):
    put(hass, "sensor.charge", 900)
    put(hass, "sensor.discharge", 0)

    def bind(config):
        config["measurements"]["battery_charge_power"] = flow_power("sensor.charge")
        config["measurements"]["battery_discharge_power"] = flow_power(
            "sensor.discharge"
        )

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert float(flow(hass, entry, "flow_battery_power").state) == -900
    put(hass, "sensor.charge", 0)
    put(hass, "sensor.discharge", 1100)
    await hass.async_block_till_done()
    assert float(flow(hass, entry, "flow_battery_power").state) == 1100
    # one half without a value is no value, not the other half alone
    hass.states.async_set("sensor.charge", "unavailable")
    await hass.async_block_till_done()
    assert flow(hass, entry, "flow_battery_power").state in NO_VALUE


@pytest.mark.parametrize("watts", [8902, -3000, 0])
@pytest.mark.parametrize(
    ("plus", "minus", "key"),
    [
        ("grid_import_power", "grid_export_power", "flow_grid_power"),
        ("battery_discharge_power", "battery_charge_power", "flow_battery_power"),
    ],
)
async def test_one_signed_sensor_on_both_halves_counts_once(
    hass, unload, plus, minus, key, watts
):
    put(hass, "sensor.signed", watts)

    def bind(config):
        config["measurements"][plus] = flow_power("sensor.signed")
        config["measurements"][minus] = flow_power("sensor.signed", -1)

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert float(flow(hass, entry, key).state) == watts


@pytest.mark.parametrize(
    ("row", "sign", "key", "expected"),
    [
        ("grid_import_power", 1, "flow_grid_power", -3000),
        ("grid_export_power", -1, "flow_grid_power", -3000),
        ("battery_discharge_power", 1, "flow_battery_power", -3000),
        ("battery_charge_power", -1, "flow_battery_power", -3000),
    ],
)
async def test_one_signed_sensor_on_a_single_half_keeps_both_directions(
    hass, unload, row, sign, key, expected
):
    put(hass, "sensor.signed", -3000)

    def bind(config):
        config["measurements"][row] = flow_power("sensor.signed", sign)

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert float(flow(hass, entry, key).state) == expected


@pytest.mark.parametrize(
    ("row", "sign", "key"),
    [
        ("grid_import_power", -1, "flow_grid_power"),
        ("grid_export_power", 1, "flow_grid_power"),
        ("battery_discharge_power", -1, "flow_battery_power"),
        ("battery_charge_power", 1, "flow_battery_power"),
        ("battery_power", -1, "flow_battery_power"),
    ],
)
async def test_zero_watts_on_a_single_source_is_not_a_negative_zero(
    hass, unload, row, sign, key
):
    put(hass, "sensor.idle", 0)

    def bind(config):
        config["measurements"][row] = flow_power("sensor.idle", sign)

    entry = await make_entry(hass, bind)
    unload.append(entry)
    # the string: float("-0.0") == 0 would hide the sign
    assert flow(hass, entry, key).state == "0.0"


async def test_the_recorder_load_source_answers_without_a_load_measurement(
    hass, unload
):
    put(hass, "sensor.house", 1.5, "kW")

    def bind(config):
        load = config["sources"]["load"]
        load.update(
            mode="recorder",
            power=EntityBinding("sensor.house").to_dict(),
            history_unit="kW",
            history_sign=1.0,
        )

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert float(flow(hass, entry, "flow_load_power").state) == 1500
    put(hass, "sensor.house", 2.5, "kW")
    await hass.async_block_till_done()
    assert float(flow(hass, entry, "flow_load_power").state) == 2500


async def test_a_load_measurement_wins_over_the_recorder_load_source(hass, unload):
    put(hass, "sensor.house", 1.5, "kW")
    put(hass, "sensor.load", 800)

    def bind(config):
        config["sources"]["load"].update(
            mode="recorder",
            power=EntityBinding("sensor.house").to_dict(),
            history_unit="kW",
        )
        config["measurements"]["load_power"] = flow_power("sensor.load")

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert float(flow(hass, entry, "flow_load_power").state) == 800


@pytest.mark.parametrize(
    ("unit", "raw", "expected"),
    [
        ("kWh", 4.0, 40.0),
        ("fraction", 0.35, 35.0),
        ("%", 54, 54.0),
    ],
)
async def test_the_soc_follows_soc_options(hass, unload, unit, raw, expected):
    put(hass, "sensor.soc", raw, unit)

    def bind(config):
        config["sources"]["soc"] = EntityBinding("sensor.soc").to_dict()
        config["soc_options"]["unit"] = unit
        config["settings"]["capacity_kwh"] = 10

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert float(flow(hass, entry, "flow_battery_soc").state) == pytest.approx(expected)


async def test_a_soc_in_the_wrong_unit_is_no_value(hass, unload):
    put(hass, "sensor.soc", 54, "%")

    def bind(config):
        config["sources"]["soc"] = EntityBinding("sensor.soc").to_dict()
        config["soc_options"]["unit"] = "kWh"
        config["settings"]["capacity_kwh"] = 10

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert flow(hass, entry, "flow_battery_soc").state in NO_VALUE


async def test_a_source_whose_registry_entity_was_removed_is_no_value_not_a_crash(
    hass, unload
):
    put(hass, "sensor.pv", 3000)

    def bind(config):
        config["measurements"]["pv_power"] = flow_power("sensor.pv")
        removed = flow_power("sensor.meter")
        removed["entity"]["registry_id"] = "0123456789abcdef0123456789abcdef"
        removed["_missing_registry"] = True
        config["measurements"]["load_power"] = removed

    entry = await make_entry(hass, bind)
    unload.append(entry)
    assert flow(hass, entry, "flow_load_power").state in NO_VALUE
    assert float(flow(hass, entry, "flow_pv_power").state) == 3000
