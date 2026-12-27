"""S-067 — Lovelace flow card, Home Assistant side: registration and the `flow_*` sensors.

Acceptance tests written before the feature exists (docs/design/S-067.md §8 D1; ADR-0052 §1, §3; ARCHITECTURE F9 failure modes
FM-F9-18, FM-F9-19, FM-F9-22). The card itself (adapter, texts, vendored modules) is tested in
`custom_components/energy_compass/frontend/test-*.mjs` (`node --test`); this file owns everything Python.

Criteria:
  c1  the card is in the picker without a manual resource: the integration registers the static path
      `/energy_compass_frontend` and the extra JS URL `/energy_compass_frontend/energy-compass-flow-card.js?v=<manifest version>`
      in `async_setup`; a registration that raises never breaks the integration (FM-F9-18); the URL changes with the version
      (FM-F9-19); `manifest.json` declares `http` and `frontend` (ADR-0052 §1)
  c2  node powers = the integration's entities in BOTH modes: six read-only sensors per entry (unique_id `<entry_id>_<key>`):
      `flow_pv_power`, `flow_grid_power` (> 0 import, < 0 export), `flow_battery_power` (> 0 discharge), `flow_load_power` (all W),
      `flow_battery_soc` (%), `flow_mode` (enum). HA control mode mirrors the configured source entities (kW converted to W);
      EMS device mode mirrors the device's readings (the Solarman entities are not updated there)
  c3  a change of a source shows in the sensor at once — no timer, no recalculation (HA mode); within one 10 s poll (EMS mode)
  c4  `flow_mode` states and attributes (ADR-0052 §3), with and without `HaState.control.active_row` (FM-F9-22)
      `control_by` says who the state speaks for (ADR-0010): `home_assistant` or `ems_device`
  c6  a source `unavailable` / `unknown` never reads as 0 W: the flow sensor is unavailable or unknown
  c10 nothing here changes an existing behaviour: the rest of the suite is the proof

Seams the tests pin (nothing else of the implementation is touched):
  * `custom_components.energy_compass.async_setup(hass, {})` — the registration is done there (ADR-0052 §1);
  * the static path is registered through `hass.http.async_register_static_paths([StaticPathConfig(...)])` and the extra JS URL
    through `homeassistant.components.frontend.add_extra_js_url(hass, url)` called as an attribute of that module at call time
    (`frontend.add_extra_js_url(...)`, or imported inside the function) — the tests replace both with mocks;
  * sensor entities by `unique_id` `<entry_id>_<key>` in domain `sensor`; units, `device_class`, `state_class` as in ADR-0052 §3;
  * `flow_mode` attributes `balance` (bool) and `failsafe_reason` (str | None) and `options` (enum device class);
  * HA mode sources: `config["measurements"]` `pv_power`, `grid_import_power`, `grid_export_power`, `battery_power`, `load_power` and
    `config["sources"]["soc"]` (the keys the Atlas contract tests use);
  * EMS mode: the `Device` fake of `test_ems_device.py` (`GET /api/ha/state`, 10 s poll), switch `ems_device`.
"""

import json
import logging
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from controller_support import controller_of, publication, publish
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from native_site import native_site, refresh_telemetry
from pytest_homeassistant_custom_component.common import MockConfigEntry
from test_ems_device import (
    HOST,
    TOKEN,
    advance,
    make_device,
    quarter_rows,
    set_switch,
    settle,
)

from custom_components.energy_compass import async_setup
from custom_components.energy_compass.config_models import EntityBinding, NumericSetting
from custom_components.energy_compass.coordinator import EnergyCompassCoordinator
from custom_components.energy_compass.settings import DOMAIN, default_configuration

# Red-first: until `flow_sensors.py` exists (ARCHITECTURE F9 "HA registration + sensors") the suite is an expected failure, so the
# PR carrying these tests keeps CI green. The moment the module lands the marker switches itself off and every check is
# enforced for real; do not remove it by hand (same pattern as tests/test_ems_device.py).
COMPONENT = Path(__file__).parents[1] / "custom_components/energy_compass"
_FEATURE_PRESENT = (COMPONENT / "flow_sensors.py").exists()

pytestmark = [
    pytest.mark.usefixtures("recorder_mock", "enable_custom_integrations"),
    pytest.mark.xfail(
        not _FEATURE_PRESENT,
        reason="S-067 flow card registration + flow_* sensors not implemented yet (T-690)",
        strict=False,
    ),
]

MANIFEST = json.loads((COMPONENT / "manifest.json").read_text())
STATIC_URL = "/energy_compass_frontend"
CARD_URL = f"{STATIC_URL}/energy-compass-flow-card.js"
POWER_KEYS = (
    "flow_pv_power",
    "flow_grid_power",
    "flow_battery_power",
    "flow_load_power",
)
FLOW_KEYS = (*POWER_KEYS, "flow_battery_soc", "flow_mode")
MODE_OPTIONS = {
    "grid_charge",
    "hold",
    "sell",
    "self_use",
    "control_off",
    "failsafe",
    "unknown",
}
NO_VALUE = ("unavailable", "unknown")


@pytest.fixture
def expected_lingering_timers() -> bool:
    return True


# --------------------------------------------------------------------------- helpers


def unique(entry, key):
    return f"{entry.entry_id}_{key}"


def flow(hass, entry, key):
    """The state of the flow sensor `key` of this entry (found by unique_id, never by entity_id text)."""
    found = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, unique(entry, key))
    assert found, f"no sensor with unique_id {unique(entry, key)}"
    state = hass.states.get(found)
    assert state is not None, f"{found} has no state"
    return state


def watts(hass, entry, key):
    return float(flow(hass, entry, key).state)


# --------------------------------------------------------------------------- c1: registration (D1)


def logged_problem(caplog):
    return [
        record
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and record.name.startswith("custom_components.energy_compass")
    ]


@pytest.fixture
def frontend_seams(hass):
    """Replace the two registration calls; hand back the mocks."""
    http = SimpleNamespace(async_register_static_paths=AsyncMock())
    hass.http = http
    add_url = MagicMock()
    with patch("homeassistant.components.frontend.add_extra_js_url", add_url):
        yield SimpleNamespace(paths=http.async_register_static_paths, add_url=add_url)


async def test_s067_c1_async_setup_registers_the_static_path_to_the_frontend_directory(
    hass, frontend_seams
):
    assert await async_setup(hass, {}) is True
    frontend_seams.paths.assert_awaited_once()
    (configs,) = frontend_seams.paths.await_args.args
    mine = [c for c in configs if c.url_path == STATIC_URL]
    assert len(mine) == 1, [c.url_path for c in configs]
    directory = Path(mine[0].path)
    assert directory == COMPONENT / "frontend"
    assert (directory / "energy-compass-flow-card.js").is_file()


async def test_s067_c1_async_setup_adds_the_card_script_with_the_manifest_version(
    hass, frontend_seams
):
    assert await async_setup(hass, {}) is True
    frontend_seams.add_url.assert_called_once()
    args = frontend_seams.add_url.call_args.args
    assert args[0] is hass
    assert args[1] == f"{CARD_URL}?v={MANIFEST['version']}"


def test_s067_c1_the_manifest_declares_the_http_and_frontend_dependencies():
    dependencies = set(MANIFEST["dependencies"])
    assert {"http", "frontend"} <= dependencies
    assert "recorder" in dependencies  # unchanged


async def test_s067_c1_the_registration_happens_once_even_when_async_setup_runs_twice(
    hass, frontend_seams
):
    assert await async_setup(hass, {}) is True
    assert await async_setup(hass, {}) is True
    assert frontend_seams.paths.await_count == 1
    assert frontend_seams.add_url.call_count == 1


async def test_s067_fm_f9_18_a_failing_static_path_registration_still_sets_the_integration_up(
    hass, frontend_seams, caplog
):
    frontend_seams.paths.side_effect = RuntimeError("static path boom")
    assert await async_setup(hass, {}) is True
    assert logged_problem(caplog), "the failure is logged (warning or worse)"
    # the rest of async_setup ran: the domain services exist
    assert hass.services.async_services_for_domain(DOMAIN)


async def test_s067_fm_f9_18_a_failing_extra_js_url_still_sets_the_integration_up(
    hass, frontend_seams, caplog
):
    frontend_seams.add_url.side_effect = RuntimeError("extra js boom")
    assert await async_setup(hass, {}) is True
    assert logged_problem(caplog), "the failure is logged (warning or worse)"
    assert hass.services.async_services_for_domain(DOMAIN)


async def test_s067_fm_f9_18_a_missing_http_component_still_sets_the_integration_up(
    hass, frontend_seams
):
    del hass.http
    assert await async_setup(hass, {}) is True


# --------------------------------------------------------------------------- c2/c3/c6: HA control mode


def power(entity_id, unit="W"):
    return NumericSetting(
        entity=EntityBinding(entity_id), unit=unit, multiplier=1.0
    ).to_dict()


SOURCES = {
    "pv": "sensor.src_pv",
    "grid_in": "sensor.src_grid_in",
    "grid_out": "sensor.src_grid_out",
    "battery": "sensor.src_battery",
    "load": "sensor.src_load",
    "soc": "sensor.src_soc",
}


def put(hass, entity_id, value, unit="W"):
    attributes = {} if unit is None else {"unit_of_measurement": unit}
    hass.states.async_set(entity_id, str(value), attributes)


def put_sources(hass, *, pv, grid_in, grid_out, battery, load, soc=54, unit="W"):
    put(hass, SOURCES["pv"], pv, unit)
    put(hass, SOURCES["grid_in"], grid_in, unit)
    put(hass, SOURCES["grid_out"], grid_out, unit)
    put(hass, SOURCES["battery"], battery, unit)
    put(hass, SOURCES["load"], load, unit)
    put(hass, SOURCES["soc"], soc, "%")


async def ha_entry(hass, *, unit="W", options=None):
    """An entry in Home Assistant control mode with the five power sources and the SOC source bound."""
    config = default_configuration("EUR", "UTC")
    config["measurements"]["pv_power"] = power(SOURCES["pv"], unit)
    config["measurements"]["grid_import_power"] = power(SOURCES["grid_in"], unit)
    config["measurements"]["grid_export_power"] = power(SOURCES["grid_out"], unit)
    config["measurements"]["battery_power"] = power(SOURCES["battery"], unit)
    config["measurements"]["load_power"] = power(SOURCES["load"], unit)
    config["sources"]["soc"] = EntityBinding(SOURCES["soc"]).to_dict()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=config,
        options=options or {},
        title="Synthetic",
        version=3,
    )
    entry.add_to_hass(hass)
    with patch.object(EnergyCompassCoordinator, "async_recalculate", AsyncMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


@pytest.fixture
async def ha_site(hass):
    put_sources(hass, pv=3000, grid_in=0, grid_out=700, battery=-1500, load=800)
    entry = await ha_entry(hass)
    yield entry
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)


async def test_s067_c2_every_entry_has_the_six_flow_sensors_with_their_units_and_classes(
    hass, ha_site
):
    registry = er.async_get(hass)
    for key in FLOW_KEYS:
        assert registry.async_get_entity_id("sensor", DOMAIN, unique(ha_site, key)), key
    for key in POWER_KEYS:
        state = flow(hass, ha_site, key)
        assert state.attributes["unit_of_measurement"] == "W", key
        assert state.attributes["device_class"] == "power", key
        assert state.attributes["state_class"] == "measurement", key
    soc = flow(hass, ha_site, "flow_battery_soc")
    assert soc.attributes["unit_of_measurement"] == "%"
    assert soc.attributes["device_class"] == "battery"
    assert soc.attributes["state_class"] == "measurement"
    mode = flow(hass, ha_site, "flow_mode")
    assert mode.attributes["device_class"] == "enum"
    assert set(mode.attributes["options"]) == MODE_OPTIONS


async def test_s067_c2_the_flow_sensors_are_visible_not_diagnostic_or_disabled(
    hass, ha_site
):
    registry = er.async_get(hass)
    for key in FLOW_KEYS:
        found = registry.async_get(
            registry.async_get_entity_id("sensor", DOMAIN, unique(ha_site, key))
        )
        assert found.entity_category is None, key
        assert found.disabled_by is None, key
        assert found.hidden_by is None, key


async def test_s067_c2_E1_in_ha_mode_the_sensors_mirror_the_sources_with_the_contract_signs(
    hass, ha_site
):
    # E1: PV 3000, export 700, battery charging 1500 (source: -1500 = charge), load 800
    assert watts(hass, ha_site, "flow_pv_power") == 3000
    assert watts(hass, ha_site, "flow_grid_power") == -700  # export is negative
    assert watts(hass, ha_site, "flow_battery_power") == -1500  # + = discharge
    assert watts(hass, ha_site, "flow_load_power") == 800
    assert float(flow(hass, ha_site, "flow_battery_soc").state) == 54


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        # E2: night, battery 1200 discharge, grid import 300, load 1500
        (
            {"pv": 0, "grid_in": 300, "grid_out": 0, "battery": 1200, "load": 1500},
            (0, 300, 1200, 1500),
        ),
        # E3: PV 500, import 2500, grid charge 2000, load 1000
        (
            {"pv": 500, "grid_in": 2500, "grid_out": 0, "battery": -2000, "load": 1000},
            (500, 2500, -2000, 1000),
        ),
        # E4: tiny values stay as measured, the dead zone is the card's concern
        (
            {"pv": 15, "grid_in": 10, "grid_out": 0, "battery": 0, "load": 25},
            (15, 10, 0, 25),
        ),
    ],
)
async def test_s067_c2_E2_to_E4_the_sensors_follow_the_sources(
    hass, ha_site, sources, expected
):
    put_sources(hass, **sources)
    await hass.async_block_till_done()
    got = tuple(watts(hass, ha_site, key) for key in POWER_KEYS)
    assert got == tuple(float(v) for v in expected)


async def test_s067_c3_a_source_change_shows_in_the_sensor_at_once(hass, ha_site):
    # Whether the coordinator recalculates on a source change is its own
    # behaviour (c10: unchanged; the ha_site fixture has no price sources, so it
    # schedules an immediate recalculation anyway). This check only asserts that
    # the sensor follows the source with no wait for a timer or a poll.
    put(hass, SOURCES["load"], 1750, "W")
    await hass.async_block_till_done()
    assert watts(hass, ha_site, "flow_load_power") == 1750
    put(hass, SOURCES["pv"], 4200, "W")
    await hass.async_block_till_done()
    assert watts(hass, ha_site, "flow_pv_power") == 4200


async def test_s067_c3_the_grid_import_and_export_sources_combine_into_one_signed_value(
    hass, ha_site
):
    put(hass, SOURCES["grid_in"], 500)
    put(hass, SOURCES["grid_out"], 0)
    await hass.async_block_till_done()
    assert watts(hass, ha_site, "flow_grid_power") == 500
    put(hass, SOURCES["grid_in"], 0)
    put(hass, SOURCES["grid_out"], 1200)
    await hass.async_block_till_done()
    assert watts(hass, ha_site, "flow_grid_power") == -1200


async def test_s067_c2_a_kw_source_is_published_in_w(hass):
    put_sources(
        hass, pv=3.0, grid_in=0, grid_out=0.7, battery=-1.5, load=0.8, unit="kW"
    )
    entry = await ha_entry(hass, unit="kW")
    try:
        assert watts(hass, entry, "flow_pv_power") == 3000
        assert watts(hass, entry, "flow_grid_power") == -700
        assert watts(hass, entry, "flow_battery_power") == -1500
        assert watts(hass, entry, "flow_load_power") == 800
        for key in POWER_KEYS:
            assert flow(hass, entry, key).attributes["unit_of_measurement"] == "W"
    finally:
        await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("bad", NO_VALUE)
@pytest.mark.parametrize(
    ("source", "keys"),
    [
        ("pv", ("flow_pv_power",)),
        ("battery", ("flow_battery_power",)),
        ("load", ("flow_load_power",)),
    ],
)
async def test_s067_c6_a_source_without_a_value_is_never_zero_watts(
    hass, ha_site, source, keys, bad
):
    hass.states.async_set(SOURCES[source], bad)
    await hass.async_block_till_done()
    for key in keys:
        assert flow(hass, ha_site, key).state in NO_VALUE, key
    # the others keep their numbers
    others = [k for k in POWER_KEYS if k not in keys]
    for key in others:
        assert flow(hass, ha_site, key).state not in NO_VALUE, key


async def test_s067_c6_a_non_numeric_source_is_no_value_not_zero(hass, ha_site):
    hass.states.async_set(SOURCES["pv"], "abc", {"unit_of_measurement": "W"})
    await hass.async_block_till_done()
    assert flow(hass, ha_site, "flow_pv_power").state in NO_VALUE


async def test_s067_c6_both_grid_sources_without_a_value_make_the_grid_sensor_no_value(
    hass, ha_site
):
    hass.states.async_set(SOURCES["grid_in"], "unavailable")
    hass.states.async_set(SOURCES["grid_out"], "unavailable")
    await hass.async_block_till_done()
    assert flow(hass, ha_site, "flow_grid_power").state in NO_VALUE


async def test_s067_c6_a_source_that_comes_back_shows_its_number_again(hass, ha_site):
    hass.states.async_set(SOURCES["battery"], "unavailable")
    await hass.async_block_till_done()
    assert flow(hass, ha_site, "flow_battery_power").state in NO_VALUE
    put(hass, SOURCES["battery"], 900)
    await hass.async_block_till_done()
    assert watts(hass, ha_site, "flow_battery_power") == 900


async def test_s067_c6_an_unbound_source_gives_a_flow_sensor_without_a_value_not_zero(
    hass,
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=default_configuration("EUR", "UTC"),
        options={},
        title="Synthetic",
        version=3,
    )
    entry.add_to_hass(hass)
    with patch.object(EnergyCompassCoordinator, "async_recalculate", AsyncMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    try:
        for key in (*POWER_KEYS, "flow_battery_soc"):
            assert flow(hass, entry, key).state in NO_VALUE, key
    finally:
        await hass.config_entries.async_unload(entry.entry_id)


# --------------------------------------------------------------------------- c4: flow_mode in HA control mode


async def test_s067_c4_ha_mode_without_the_controller_the_mode_is_control_off(
    hass, ha_site
):
    mode = flow(hass, ha_site, "flow_mode")
    assert mode.state == "control_off"
    assert mode.attributes["balance"] is False
    assert mode.attributes["failsafe_reason"] is None


def plan_rows(now, state, count=12):
    rows = quarter_rows(now, count)
    for row in rows:
        row["state"] = state
    return rows


@pytest.mark.parametrize(
    ("row_state", "expected"),
    [
        ("CHARGE_GRID", "grid_charge"),
        ("HOLD", "hold"),
        ("DISCHARGE_GRID", "sell"),
        ("SELF_CONSUME", "self_use"),
    ],
)
async def test_s067_c4_ha_mode_the_controller_row_it_executes_is_the_flow_mode(
    hass, freezer, aioclient_mock, row_state, expected
):
    entry, _inverter = await native_site(hass, freezer)
    try:
        now = datetime.now(UTC)
        controller_of(entry).async_set_mode("Auto")
        publish(
            entry,
            publication(
                generated_at=now.isoformat(),
                valid_until=(now + timedelta(hours=3)).isoformat(),
                intervals=plan_rows(now, row_state),
            ),
        )
        refresh_telemetry(hass)
        host = controller_of(entry).host
        host.request("test")
        await host.async_wait_idle()
        await settle(hass)
        await hass.async_block_till_done()
        assert flow(hass, entry, "flow_mode").state == expected
    finally:
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)


async def test_s067_c4_ha_mode_the_controller_in_mode_off_is_control_off(
    hass, freezer, aioclient_mock
):
    entry, _inverter = await native_site(hass, freezer)
    try:
        controller_of(entry).async_set_mode("Off")
        await settle(hass)
        await hass.async_block_till_done()
        assert flow(hass, entry, "flow_mode").state == "control_off"
    finally:
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)


# --------------------------------------------------------------------------- c4: `control_by` (ADR-0010), HA control mode

# Red-first (T-2256): expected to fail until `flow_sensors.py` publishes `control_by`; the marker then switches itself off.
control_by_red_first = pytest.mark.xfail(
    "control_by" not in (COMPONENT / "flow_sensors.py").read_text(),
    reason="ADR-0010 flow_mode control_by not implemented yet (T-2257)",
    strict=False,
)


def assert_flow_mode(hass, entry, state, control_by):
    """The state and `control_by`; the enum options and the other two attributes are what they were."""
    sensor = flow(hass, entry, "flow_mode")
    assert sensor.state == state
    assert sensor.attributes.get("control_by") == control_by
    assert set(sensor.attributes["options"]) == MODE_OPTIONS
    assert "balance" in sensor.attributes
    assert "failsafe_reason" in sensor.attributes


@control_by_red_first
async def test_s067_c4_control_by_without_a_controller_is_home_assistant(hass, ha_site):
    assert_flow_mode(hass, ha_site, "control_off", "home_assistant")
    assert flow(hass, ha_site, "flow_mode").attributes["balance"] is False
    assert flow(hass, ha_site, "flow_mode").attributes["failsafe_reason"] is None


async def run_controller(hass, entry, mode, row_state):
    """The controller in `mode` with a valid plan of `row_state` rows, after one decision."""
    now = datetime.now(UTC)
    controller_of(entry).async_set_mode(mode)
    publish(
        entry,
        publication(
            generated_at=now.isoformat(),
            valid_until=(now + timedelta(hours=3)).isoformat(),
            intervals=plan_rows(now, row_state),
        ),
    )
    refresh_telemetry(hass)
    host = controller_of(entry).host
    host.request("test")
    await host.async_wait_idle()
    await settle(hass)
    await hass.async_block_till_done()


@control_by_red_first
@pytest.mark.parametrize(
    ("controller_mode", "state"),
    [("Off", "control_off"), ("Simulation", "control_off"), ("Auto", "grid_charge")],
)
async def test_s067_c4_control_by_with_the_controller_is_home_assistant(
    hass, freezer, aioclient_mock, controller_mode, state
):
    entry, _inverter = await native_site(hass, freezer)
    try:
        await run_controller(hass, entry, controller_mode, "CHARGE_GRID")
        assert_flow_mode(hass, entry, state, "home_assistant")
    finally:
        if entry.state is ConfigEntryState.LOADED:
            await hass.config_entries.async_unload(entry.entry_id)


@control_by_red_first
def test_s067_c4_control_by_and_its_values_have_names_in_every_translation_file():
    expected = {
        "strings.json": ("Control source", "EMS device", "Control off"),
        "translations/en.json": ("Control source", "EMS device", "Control off"),
        "translations/pl.json": (
            "Źródło sterowania",
            "Urządzenie EMS",
            "Sterowanie wyłączone",
        ),
    }
    for file, (name, device, control_off) in expected.items():
        data = json.loads((COMPONENT / file).read_text(encoding="utf-8"))
        mode = data["entity"]["sensor"]["flow_mode"]
        attribute = mode["state_attributes"].get("control_by")
        assert attribute == {
            "name": name,
            "state": {"home_assistant": "Home Assistant", "ems_device": device},
        }, file
        assert mode["state"]["control_off"] == control_off, file


# --------------------------------------------------------------------------- c2/c3/c4: EMS device mode


def device_body(device, *, readings=None, **control):
    """The fake device's body: the shipped example with these readings and control members."""
    body = deepcopy(device.state)
    if readings is not None:
        body["readings"] = [
            {"key": key, "name": key, "unit": unit, "value": value}
            for key, (value, unit) in readings.items()
        ]
    body["control"].update(control)
    device.state = body


E1_READINGS = {
    "pv_power": (3000, "W"),
    "grid_power": (-700, "W"),
    "battery_power": (1500, "W"),
    "load_power": (800, "W"),
    "battery_soc": (54, "%"),
}


@pytest.fixture
async def ems_site(hass, freezer, aioclient_mock):
    """A native entry (no HA-side sources bound) with the EMS device mode available and the switch ON."""
    hass.config.language = "en"
    device = make_device(aioclient_mock)
    entry, inverter = await native_site(
        hass, freezer, extra_options={"ems_device": {"host": HOST, "token": TOKEN}}
    )
    device_body(device, readings=E1_READINGS)
    await set_switch(hass, entry, True)
    yield SimpleNamespace(entry=entry, inverter=inverter, device=device)
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)


async def test_s067_c2_ems_mode_the_flow_sensors_mirror_the_device_readings(
    hass, ems_site
):
    entry = ems_site.entry
    assert watts(hass, entry, "flow_pv_power") == 3000
    assert watts(hass, entry, "flow_grid_power") == -700
    assert watts(hass, entry, "flow_load_power") == 800
    assert float(flow(hass, entry, "flow_battery_soc").state) == 54
    # the device's battery sign is the integration's source-row sign (+ = discharge); the sensor keeps it
    assert abs(watts(hass, entry, "flow_battery_power")) == 1500


async def test_s067_c3_ems_mode_a_new_reading_shows_after_the_next_ten_second_poll(
    hass, freezer, ems_site
):
    entry = ems_site.entry
    device_body(ems_site.device, readings={**E1_READINGS, "load_power": (1750, "W")})
    await advance(hass, freezer, 10)
    assert watts(hass, entry, "flow_load_power") == 1750


async def test_s067_c2_ems_mode_the_vendor_entities_are_not_needed(hass, ems_site):
    # no Solarman power source is bound in this site; the numbers still arrive (the card must not know where they come from)
    for key in POWER_KEYS:
        assert flow(hass, ems_site.entry, key).state not in NO_VALUE, key


async def test_s067_c6_ems_mode_a_reading_the_device_does_not_send_is_no_value_not_zero(
    hass, freezer, ems_site
):
    readings = {k: v for k, v in E1_READINGS.items() if k != "pv_power"}
    device_body(ems_site.device, readings=readings)
    await advance(hass, freezer, 10)
    assert flow(hass, ems_site.entry, "flow_pv_power").state in NO_VALUE
    assert watts(hass, ems_site.entry, "flow_load_power") == 800


@pytest.mark.parametrize(
    ("row", "mode", "balance"),
    [
        ({"mode": "GRID_CHARGE", "balance": False}, "grid_charge", False),
        ({"mode": "HOLD", "balance": False}, "hold", False),
        ({"mode": "SELL", "balance": False}, "sell", False),
        ({"mode": "SELF_USE", "balance": False}, "self_use", False),
        ({"mode": "GRID_CHARGE", "balance": True}, "grid_charge", True),
        ({"mode": "SELF_USE", "balance": True}, "self_use", True),
    ],
)
async def test_s067_c4_ems_mode_the_active_row_gives_the_flow_mode_and_balance(
    hass, freezer, ems_site, row, mode, balance
):
    ems_site.device.control(state="plan", enabled=True, active_row=row)
    await advance(hass, freezer, 10)
    sensor = flow(hass, ems_site.entry, "flow_mode")
    assert sensor.state == mode
    assert sensor.attributes["balance"] is balance
    assert sensor.attributes["failsafe_reason"] is None


@pytest.mark.parametrize("variant", ["member_absent", "member_null"])
async def test_s067_fm_f9_22_ems_mode_a_plan_without_an_active_row_is_unknown(
    hass, freezer, ems_site, variant
):
    ems_site.device.control(state="plan", enabled=True)
    if variant == "member_absent":
        ems_site.device.state["control"].pop("active_row", None)
    else:
        ems_site.device.control(active_row=None)
    await advance(hass, freezer, 10)
    sensor = flow(hass, ems_site.entry, "flow_mode")
    assert sensor.state == "unknown"
    assert sensor.attributes["balance"] is False


async def test_s067_fm_f9_22_ems_mode_older_firmware_never_makes_the_sensor_unavailable(
    hass, freezer, ems_site
):
    ems_site.device.state["control"].pop("active_row", None)
    await advance(hass, freezer, 30)
    assert flow(hass, ems_site.entry, "flow_mode").state != "unavailable"
    assert ems_site.entry.state is ConfigEntryState.LOADED


async def test_s067_c4_ems_mode_control_off_is_control_off(hass, freezer, ems_site):
    ems_site.device.control(state="off", enabled=False, failsafe_reason=None)
    await advance(hass, freezer, 10)
    sensor = flow(hass, ems_site.entry, "flow_mode")
    assert sensor.state == "control_off"
    assert sensor.attributes["failsafe_reason"] is None


@pytest.mark.parametrize(
    "reason",
    ["no_plan", "plan_expired", "no_time", "write_ineffective", "clock_skew"],
)
async def test_s067_c4_ems_mode_failsafe_carries_its_reason(
    hass, freezer, ems_site, reason
):
    ems_site.device.control(state="failsafe", enabled=True, failsafe_reason=reason)
    await advance(hass, freezer, 10)
    sensor = flow(hass, ems_site.entry, "flow_mode")
    assert sensor.state == "failsafe"
    assert sensor.attributes["failsafe_reason"] == reason


async def test_s067_c4_ems_mode_a_failsafe_never_shows_the_plan_row_it_does_not_execute(
    hass, freezer, ems_site
):
    ems_site.device.control(
        state="failsafe",
        enabled=True,
        failsafe_reason="no_plan",
        active_row={"mode": "SELL", "balance": True},
    )
    await advance(hass, freezer, 10)
    sensor = flow(hass, ems_site.entry, "flow_mode")
    assert sensor.state == "failsafe"
    assert sensor.attributes["balance"] is False


async def test_s067_c4_every_flow_mode_value_the_integration_publishes_is_an_enum_option(
    hass, freezer, ems_site
):
    options = set(flow(hass, ems_site.entry, "flow_mode").attributes["options"])
    seen = set()
    for control in (
        {"state": "plan", "active_row": {"mode": "GRID_CHARGE", "balance": False}},
        {"state": "plan", "active_row": {"mode": "HOLD", "balance": False}},
        {"state": "plan", "active_row": {"mode": "SELL", "balance": False}},
        {"state": "plan", "active_row": {"mode": "SELF_USE", "balance": False}},
        {"state": "plan", "active_row": None},
        {"state": "off", "enabled": False, "active_row": None},
        {
            "state": "failsafe",
            "enabled": True,
            "failsafe_reason": "no_plan",
            "active_row": None,
        },
    ):
        ems_site.device.control(**{"enabled": True, "failsafe_reason": None, **control})
        await advance(hass, freezer, 10)
        seen.add(flow(hass, ems_site.entry, "flow_mode").state)
    assert seen == MODE_OPTIONS
    assert seen <= options


async def test_s067_c4_ems_mode_the_device_going_silent_makes_the_flow_mode_unavailable_or_unknown(
    hass, freezer, ems_site
):
    ems_site.device.mode = "timeout"
    await advance(hass, freezer, 60)
    assert flow(hass, ems_site.entry, "flow_mode").state in (
        *NO_VALUE,
        "control_off",
        "failsafe",
    )


@control_by_red_first
@pytest.mark.parametrize(
    ("control", "state"),
    [
        ({"state": "off", "enabled": False}, "control_off"),
        # `stopping` is how the integration reads a fail-safe after control was disabled
        (
            {
                "state": "failsafe",
                "enabled": False,
                "failsafe_reason": "control_disabled",
            },
            "control_off",
        ),
        (
            {"state": "plan", "active_row": {"mode": "SELL", "balance": False}},
            "sell",
        ),
        (
            {"state": "failsafe", "enabled": True, "failsafe_reason": "no_plan"},
            "failsafe",
        ),
    ],
    ids=["off", "stopping", "plan", "failsafe"],
)
async def test_s067_c4_control_by_in_ems_mode_is_ems_device(
    hass, freezer, ems_site, control, state
):
    ems_site.device.control(**{"enabled": True, "failsafe_reason": None, **control})
    await advance(hass, freezer, 10)
    assert_flow_mode(hass, ems_site.entry, state, "ems_device")


@control_by_red_first
async def test_s067_c4_control_by_in_ems_mode_without_a_control_block_is_ems_device(
    hass, freezer, ems_site
):
    ems_site.device.state.pop("control")
    await advance(hass, freezer, 10)
    assert_flow_mode(hass, ems_site.entry, "unknown", "ems_device")


@control_by_red_first
async def test_s067_c4_control_by_follows_the_ems_device_switch(
    hass, freezer, ems_site
):
    ems_site.device.control(state="off", enabled=False, failsafe_reason=None)
    await advance(hass, freezer, 10)
    assert_flow_mode(hass, ems_site.entry, "control_off", "ems_device")
    await set_switch(hass, ems_site.entry, False)
    assert_flow_mode(hass, ems_site.entry, "control_off", "home_assistant")


async def test_s067_c10_the_ems_device_sensors_of_s023_are_unchanged(hass, ems_site):
    registry = er.async_get(hass)
    for key in (
        "ems_control_state",
        "ems_active_slot",
        "ems_loop_state",
        "ems_writes_today",
        "ems_write_limit",
    ):
        assert registry.async_get_entity_id(
            "sensor", DOMAIN, unique(ems_site.entry, key)
        ), key
