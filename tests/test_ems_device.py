"""S-023 — Home Assistant mode "EMS device" (ADR-0023, docs/design/S-023.md in the ems repo).

Acceptance tests written before the feature exists. They drive Home Assistant the way the owner
does (options flow, the `switch` entity, the clock) and observe only what the owner and the
inverter see: entity states, repair issues, service calls and the register bank of the fake
Solarman inverter (`native_site.Inverter`). The EMS device is faked on HA's aiohttp session
(`aioclient_mock`): `GET http://<host>/api/ha/state` with `Authorization: Bearer <token>`.

Criteria (story S-023):
  c1  switch "urządzenie EMS" (default off) + address/token fields; no reload, no restart
  c2  mode on: readings come from the device, panel shows the device's control state
  c3  mode on for 24 h: not one `number.set_value` / `select.select_option` and not one
      `solarman.read_holding_registers`
  c4  device unreachable for 5 min: repair issue, no takeover
  c5  switch off: back to Solarman in <= 60 s
  c6  mode off: behaves as before (the rest of the suite is the proof; the calibration cases here
      pin what "before" means so a gate that blocks too much is red as well)

Seams the tests pin (nothing else of the implementation is touched):
  * options-flow step id `ems_device` with fields `host` and `token`;
  * entities by `unique_id` `<entry_id>_<key>` (design §3.2): switch `ems_device`, sensors
    `ems_control_state`, `ems_active_slot`, `ems_loop_state`, `ems_writes_today`,
    `ems_write_limit`, binary sensor `ems_connection`;
  * repair issue `ems_device_unreachable_<entry_id>` in domain `energy_compass` (design §3.4);
  * runtime code `ems_device` of the Deye controller (design §3.5);
  * `custom_components.energy_compass.ems_device.source_rows(ha_state)` — the pure mapping of an
    `HaState` body to the source rows the coordinator reads (ADR-0023 §3).
"""

import asyncio
import json
import re
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import aiohttp
import pytest
from controller_support import controller_of, publication, publish
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from native_site import (
    native_site,
    refresh_telemetry,
)
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.energy_compass import controller as core
from custom_components.energy_compass import controller_texts as texts
from custom_components.energy_compass.coordinator import EnergyCompassCoordinator
from custom_components.energy_compass.settings import DOMAIN, default_configuration

# Red-first (T-164 implements the mode): until `custom_components/energy_compass/ems_device.py`
# exists the suite is an expected failure, so the PR carrying these tests keeps CI green. The
# moment the module lands the marker switches itself off and every check is enforced for real;
# do not remove it by hand.
_FEATURE_PRESENT = (
    Path(__file__).resolve().parent.parent
    / "custom_components"
    / "energy_compass"
    / "ems_device.py"
).exists()

pytestmark = [
    pytest.mark.usefixtures("recorder_mock", "enable_custom_integrations"),
    pytest.mark.xfail(
        not _FEATURE_PRESENT,
        reason="S-023 EMS device mode not implemented yet (T-164)",
        strict=False,
    ),
]

COMPONENT = Path(__file__).parents[1] / "custom_components/energy_compass"
EXAMPLE = json.loads(
    (Path(__file__).parent / "fixtures/ems_device/ha_state.json").read_text()
)
HOST = "192.168.1.50"
TOKEN = "AbCdEfGhIjKlMnOpQrStUvWxYz0123456789_-AbCdE"
OTHER_TOKEN = "ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210-_ZyXwV"
assert len(TOKEN) == 43 and len(OTHER_TOKEN) == 43
PAUSE = "switch.synthetic_pause_inverter_writes"
RUNTIME = "sensor.synthetic_deye_controller_runtime"
SENSORS = (
    "ems_control_state",
    "ems_active_slot",
    "ems_loop_state",
    "ems_writes_today",
    "ems_write_limit",
)
GUARDED = {
    ("number", "set_value"),
    ("select", "select_option"),
    ("solarman", "read_holding_registers"),
}
SINCE = re.compile(r"^\d{2}\.\d{2} \d{2}:\d{2}$")


@pytest.fixture
def expected_lingering_timers() -> bool:
    return True


# --------------------------------------------------------------------------- the fake device


class Device:
    """The EMS device on HA's aiohttp session: `GET /api/ha/state`."""

    def __init__(self, mocker):
        self.mocker = mocker
        self.state = deepcopy(EXAMPLE)
        self.mode = "ok"
        self.gate = None
        mocker.get(re.compile(r"^http://[^/]+/api/ha/state$"), side_effect=self._answer)

    async def _answer(self, method, url, data):
        if self.gate is not None:
            await self.gate.wait()
        make = lambda **kw: AiohttpClientMockResponse(method, url, **kw)
        match self.mode:
            case "ok":
                return make(json=self.state)
            case "401":
                return make(status=401, json={"error": "unauthorized"})
            case "404":
                return make(status=404, text="not found")
            case "500":
                return make(status=500, text="boom")
            case "html":
                return make(text="<html><body>router</body></html>")
            case "no_control":
                body = deepcopy(self.state)
                del body["control"]
                return make(json=body)
            case "timeout":
                return make(exc=TimeoutError())
            case "refused":
                return make(exc=aiohttp.ClientConnectionError("refused"))
        raise AssertionError(self.mode)

    @property
    def requests(self):
        return list(self.mocker.mock_calls)

    def hold(self):
        self.gate = asyncio.Event()

    def release(self):
        self.gate.set()
        self.gate = None

    def control(self, **fields):
        self.state["control"].update(fields)


def make_device(aioclient_mock):
    return Device(aioclient_mock)


async def settle(hass):
    for _ in range(25):
        await asyncio.sleep(0)


async def advance(hass, freezer, seconds, step=10):
    """Let `seconds` of fake time pass in `step` s jumps, firing the timers of each."""
    left = seconds
    while left > 0:
        jump = min(step, left)
        freezer.tick(timedelta(seconds=jump))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()
        left -= jump


def unique(entry, key):
    return f"{entry.entry_id}_{key}"


def entity_id(hass, entry, platform, key):
    found = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique(entry, key))
    assert found, f"no {platform} entity with unique_id {unique(entry, key)}"
    return found


def state_of(hass, entry, platform, key):
    return hass.states.get(entity_id(hass, entry, platform, key))


async def set_switch(hass, entry, on, *, blocking=True):
    await hass.services.async_call(
        "switch",
        "turn_on" if on else "turn_off",
        {"entity_id": entity_id(hass, entry, "switch", "ems_device")},
        blocking=blocking,
    )
    await settle(hass)
    if blocking:
        await hass.async_block_till_done()


def issue_id(entry):
    return f"ems_device_unreachable_{entry.entry_id}"


def issue_of(hass, entry):
    return ir.async_get(hass).async_get_issue(DOMAIN, issue_id(entry))


def guarded_calls(events):
    return [
        (event.data["domain"], event.data["service"], event.data.get("service_data"))
        for event in events
        if (event.data["domain"], event.data["service"]) in GUARDED
    ]


# --------------------------------------------------------------------------- sites


@pytest.fixture
async def site(hass, freezer, aioclient_mock):
    """A native-controller entry with a fake inverter, EMS device settings stored, switch off."""
    hass.config.language = "en"
    device = make_device(aioclient_mock)
    entry, inverter = await native_site(
        hass,
        freezer,
        extra_options={"ems_device": {"host": HOST, "token": TOKEN}},
    )
    yield SimpleNamespace(entry=entry, inverter=inverter, device=device)
    if entry.state is ConfigEntryState.LOADED:
        await hass.config_entries.async_unload(entry.entry_id)


async def plain_entry(hass, options=None):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data=default_configuration("EUR", "UTC"),
        options=options or {},
        title="Synthetic",
        version=3,
    )
    entry.add_to_hass(hass)
    from unittest.mock import AsyncMock, patch

    with patch.object(EnergyCompassCoordinator, "async_recalculate", AsyncMock()):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


def quarter_rows(now, count):
    """`count` quarter-hours from the quarter-hour that contains `now`, alternating the modes."""
    start = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    out = []
    for index in range(count):
        begin = start + timedelta(minutes=15 * index)
        values = {key: 0.5 for key in core.ROW_NUMBERS}
        values.update(
            start=begin.isoformat(),
            end=(begin + timedelta(minutes=15)).isoformat(),
            state=("CHARGE_PV", "HOLD", "SELF_CONSUME", "HOLD")[index % 4],
            balance_hold=False,
        )
        out.append(values)
    return out


def publish_plan(entry, now):
    publish(
        entry,
        publication(
            generated_at=now.isoformat(),
            valid_until=(now + timedelta(hours=3)).isoformat(),
            intervals=quarter_rows(now, 12),
        ),
    )


async def run_controller(entry, trigger="test"):
    host = controller_of(entry).host
    host.request(trigger)
    await host.async_wait_idle()


async def drive(hass, freezer, entry, minutes, *, run_every=10):
    """One simulated minute at a time: fresh telemetry, an hourly plan, a requested run."""
    controller_of(entry).async_set_mode("Auto")
    for minute in range(minutes):
        now = datetime.now(UTC)
        if minute % 60 == 0:
            publish_plan(entry, now)
        refresh_telemetry(hass)
        await advance(hass, freezer, 60, step=60)
        if minute % run_every == 0:
            await run_controller(entry)


# --------------------------------------------------------------------------- options flow helpers


async def open_menu(hass, entry):
    return await hass.config_entries.options.async_init(entry.entry_id)


async def open_step(hass, entry):
    menu = await open_menu(hass, entry)
    return await hass.config_entries.options.async_configure(
        menu["flow_id"], {"next_step_id": "ems_device"}
    )


async def submit(hass, form, data):
    return await hass.config_entries.options.async_configure(form["flow_id"], data)


def field_names(form):
    return {str(key) for key in form["data_schema"].schema}


def field(form, name):
    (found,) = [key for key in form["data_schema"].schema if key == name]
    return found


def suggested(form, name):
    return (field(form, name).description or {}).get("suggested_value")


# =========================================================================== c1: switch and fields


async def test_s023_c1_d1_the_options_menu_lists_ems_device_right_after_deye_controller(
    hass, aioclient_mock
):
    make_device(aioclient_mock)
    entry = await plain_entry(hass)
    menu = await open_menu(hass, entry)
    assert menu["type"] == "menu"
    options = list(menu["menu_options"])
    assert "ems_device" in options
    assert "deye_controller" in options
    assert options.index("ems_device") == options.index("deye_controller") + 1
    # not hidden behind the expert settings
    assert "show_expert" in options or "hide_expert" in options


async def test_s023_c1_d1_the_setup_flow_has_no_ems_device_step(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    shown = json.dumps(
        {k: str(v) for k, v in result.items() if k != "flow_id"}, default=str
    )
    assert "ems_device" not in shown


async def test_s023_c1_d2_the_step_has_a_host_and_a_password_token_field(
    hass, aioclient_mock
):
    make_device(aioclient_mock)
    entry = await plain_entry(hass, {"ems_device": {"host": HOST, "token": TOKEN}})
    form = await open_step(hass, entry)
    assert form["type"] == "form"
    assert form["step_id"] == "ems_device"
    assert field_names(form) == {"host", "token"}
    assert suggested(form, "host") == HOST
    assert not suggested(form, "token")
    assert TOKEN not in str(form["data_schema"].schema)
    selector = form["data_schema"].schema[field(form, "token")]
    assert selector.config["type"] == "password"


async def test_s023_c1_d2_a_fresh_form_is_empty(hass, aioclient_mock):
    make_device(aioclient_mock)
    entry = await plain_entry(hass)
    form = await open_step(hass, entry)
    assert not suggested(form, "host")
    assert not suggested(form, "token")


async def test_s023_c1_d3_a_valid_host_and_token_are_saved_without_reloading_the_entry(
    hass, aioclient_mock
):
    device = make_device(aioclient_mock)
    entry = await plain_entry(hass)
    runtime = entry.runtime_data
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": HOST, "token": TOKEN})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert entry.options["ems_device"] == {"host": HOST, "token": TOKEN}
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is runtime
    ((method, url, _data, headers),) = device.requests
    assert method == "get"
    assert str(url) == f"http://{HOST}/api/ha/state"
    assert headers["Authorization"] == f"Bearer {TOKEN}"


async def test_s023_c1_d4_a_rejected_token_is_a_field_error_and_nothing_is_stored(
    hass, aioclient_mock
):
    device = make_device(aioclient_mock)
    device.mode = "401"
    entry = await plain_entry(hass)
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": HOST, "token": TOKEN})
    assert result["type"] == "form"
    assert result["errors"] == {"token": "ems_bad_token"}
    assert suggested(result, "host") == HOST
    assert not suggested(result, "token")
    assert "ems_device" not in entry.options


@pytest.mark.parametrize("mode", ["timeout", "refused"])
async def test_s023_c1_d5_no_answer_is_a_host_error_and_nothing_is_stored(
    hass, aioclient_mock, mode
):
    device = make_device(aioclient_mock)
    device.mode = mode
    entry = await plain_entry(hass)
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": HOST, "token": TOKEN})
    assert result["type"] == "form"
    assert result["errors"] == {"host": "ems_cannot_connect"}
    assert "ems_device" not in entry.options


@pytest.mark.parametrize("mode", ["404", "500", "html", "no_control"])
async def test_s023_c1_d6_something_that_is_not_the_device_is_a_base_error(
    hass, aioclient_mock, mode
):
    device = make_device(aioclient_mock)
    device.mode = mode
    entry = await plain_entry(hass)
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": HOST, "token": TOKEN})
    assert result["type"] == "form"
    assert result["errors"] == {"base": "ems_bad_response"}
    assert "ems_device" not in entry.options


@pytest.mark.parametrize(
    "host",
    [
        "http://192.168.1.50/",
        "192.168.1.50:8080",
        "192.168.1.50/api",
        "ems_device.local",
        "ems local",
        "a" * 250 + ".local",
    ],
)
async def test_s023_c1_d7_a_host_that_is_not_an_address_is_refused_before_any_request(
    hass, aioclient_mock, host
):
    device = make_device(aioclient_mock)
    entry = await plain_entry(hass)
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": host, "token": TOKEN})
    assert result["errors"] == {"host": "ems_host_invalid"}
    assert suggested(result, "host") == host
    assert device.requests == []


async def test_s023_c1_d7_spaces_around_the_host_and_a_bearer_prefix_are_trimmed(
    hass, aioclient_mock
):
    device = make_device(aioclient_mock)
    entry = await plain_entry(hass)
    form = await open_step(hass, entry)
    result = await submit(
        hass, form, {"host": f"  {HOST} ", "token": f" Bearer {TOKEN} "}
    )
    assert result["type"] == "create_entry"
    assert entry.options["ems_device"] == {"host": HOST, "token": TOKEN}
    assert str(device.requests[0][1]) == f"http://{HOST}/api/ha/state"
    assert device.requests[0][3]["Authorization"] == f"Bearer {TOKEN}"


@pytest.mark.parametrize(
    "token", [TOKEN[:42], TOKEN + "x", TOKEN[:-1] + "!", "x y" * 14]
)
async def test_s023_c1_d7_a_token_that_is_not_43_url_safe_characters_is_refused(
    hass, aioclient_mock, token
):
    device = make_device(aioclient_mock)
    entry = await plain_entry(hass)
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": HOST, "token": token})
    assert result["errors"] == {"token": "ems_token_invalid"}
    assert device.requests == []


async def test_s023_c1_d7_a_host_is_required_when_a_token_is_typed(
    hass, aioclient_mock
):
    make_device(aioclient_mock)
    entry = await plain_entry(hass)
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": "", "token": TOKEN})
    assert result["errors"] == {"host": "ems_host_required"}


async def test_s023_c1_d8_an_empty_token_keeps_the_stored_one(hass, aioclient_mock):
    device = make_device(aioclient_mock)
    entry = await plain_entry(hass, {"ems_device": {"host": HOST, "token": TOKEN}})
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": "192.168.1.60", "token": ""})
    assert result["type"] == "create_entry"
    assert entry.options["ems_device"] == {"host": "192.168.1.60", "token": TOKEN}
    assert device.requests[0][3]["Authorization"] == f"Bearer {TOKEN}"


async def test_s023_c1_d8_an_empty_token_with_none_stored_is_required(
    hass, aioclient_mock
):
    make_device(aioclient_mock)
    entry = await plain_entry(hass)
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": HOST, "token": ""})
    assert result["errors"] == {"token": "ems_token_required"}


async def test_s023_c1_d9_both_fields_empty_with_nothing_stored_aborts_unchanged(
    hass, aioclient_mock
):
    make_device(aioclient_mock)
    entry = await plain_entry(hass)
    before = dict(entry.options)
    form = await open_step(hass, entry)
    result = await submit(hass, form, {"host": "", "token": ""})
    assert result["type"] == "abort"
    assert result["reason"] == "ems_nothing_to_save"
    assert dict(entry.options) == before


async def test_s023_c1_d9_clearing_is_refused_while_the_switch_is_on(hass, site):
    await set_switch(hass, site.entry, True)
    form = await open_step(hass, site.entry)
    result = await submit(hass, form, {"host": "", "token": ""})
    assert result["type"] == "form"
    assert result["errors"] == {"base": "ems_clear_while_on"}
    assert site.entry.options["ems_device"] == {"host": HOST, "token": TOKEN}


async def test_s023_c1_d9_clearing_with_the_switch_off_removes_the_settings(hass, site):
    form = await open_step(hass, site.entry)
    result = await submit(hass, form, {"host": "", "token": ""})
    assert result["type"] == "create_entry"
    await hass.async_block_till_done()
    assert not site.entry.options.get("ems_device")
    assert state_of(hass, site.entry, "switch", "ems_device").state == "unavailable"


async def test_s023_c1_d10_the_switch_exists_for_every_entry_unavailable_without_settings(
    hass, aioclient_mock
):
    make_device(aioclient_mock)
    entry = await plain_entry(hass)
    assert state_of(hass, entry, "switch", "ems_device").state == "unavailable"


async def test_s023_c1_d10_the_switch_is_off_by_default_once_settings_are_stored(
    hass, site
):
    assert state_of(hass, site.entry, "switch", "ems_device").state == "off"
    assert site.device.requests == []


async def test_s023_c1_d10_toggling_needs_no_reload_and_saving_options_does_not_reload(
    hass, site
):
    runtime = site.entry.runtime_data
    await set_switch(hass, site.entry, True)
    assert state_of(hass, site.entry, "switch", "ems_device").state == "on"
    await set_switch(hass, site.entry, False)
    assert state_of(hass, site.entry, "switch", "ems_device").state == "off"
    assert site.entry.state is ConfigEntryState.LOADED
    assert site.entry.runtime_data is runtime


async def test_s023_c1_d10_the_switch_survives_a_reload_and_no_write_slips_out_before_it(
    hass, freezer, site, hass_storage
):
    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    await set_switch(hass, site.entry, True)
    await advance(hass, freezer, 60)
    await hass.config_entries.async_reload(site.entry.entry_id)
    await hass.async_block_till_done()
    assert site.entry.state is ConfigEntryState.LOADED
    assert state_of(hass, site.entry, "switch", "ems_device").state == "on"
    controller_of(site.entry).async_set_mode("Auto")
    publish_plan(site.entry, datetime.now(UTC))
    refresh_telemetry(hass)
    await run_controller(site.entry, "after_reload")
    await advance(hass, freezer, 120)
    assert site.inverter.writes == []
    assert site.inverter.reads == 0
    assert guarded_calls(events) == []


# =========================================================================== c2: readings and panel


async def test_s023_c2_the_sensors_show_unknown_until_the_first_answer_then_the_device_values(
    hass, site
):
    site.device.hold()
    try:
        await set_switch(hass, site.entry, True, blocking=False)
        for key in SENSORS:
            assert state_of(hass, site.entry, "sensor", key).state == "unknown", key
    finally:
        site.device.release()
    await settle(hass)
    await hass.async_block_till_done()
    got = {key: state_of(hass, site.entry, "sensor", key).state for key in SENSORS}
    assert got == {
        "ems_control_state": "plan",
        "ems_active_slot": "2",
        "ems_loop_state": "ok",
        "ems_writes_today": "37",
        "ems_write_limit": "200",
    }
    assert state_of(hass, site.entry, "binary_sensor", "ems_connection").state == "on"


async def test_s023_c2_the_device_is_polled_with_the_token_at_once_and_every_ten_seconds(
    hass, freezer, site
):
    await set_switch(hass, site.entry, True)
    assert len(site.device.requests) >= 1
    first = len(site.device.requests)
    await advance(hass, freezer, 60, step=10)
    polled = len(site.device.requests) - first
    assert 5 <= polled <= 7
    for method, url, _data, headers in site.device.requests:
        assert method == "get"
        assert str(url) == f"http://{HOST}/api/ha/state"
        assert headers["Authorization"] == f"Bearer {TOKEN}"


async def test_s023_c2_the_connection_sensor_describes_the_link(hass, site):
    await set_switch(hass, site.entry, True)
    connection = state_of(hass, site.entry, "binary_sensor", "ems_connection")
    assert connection.state == "on"
    assert connection.attributes["host"] == HOST
    assert connection.attributes["firmware_version"] == "v0.2.0"
    assert connection.attributes["inverter_state"] == "ok"
    assert "last_ok" in connection.attributes
    assert "last_error" not in connection.attributes


@pytest.mark.parametrize(
    ("control", "expected", "attribute"),
    [
        ({"state": "off"}, "off", None),
        ({"state": "hold"}, "hold", None),
        ({"state": "plan"}, "plan", None),
        (
            {
                "state": "failsafe",
                "enabled": False,
                "failsafe_reason": "control_disabled",
            },
            "stopping",
            None,
        ),
        (
            {"state": "failsafe", "enabled": True, "failsafe_reason": "no_plan"},
            "failsafe",
            ("failsafe_reason", "no_plan"),
        ),
        (
            {"state": "failsafe", "enabled": True, "failsafe_reason": "clock_skew"},
            "failsafe",
            ("failsafe_reason", "clock_skew"),
        ),
        ({"state": "plan_b"}, "unknown", ("raw_state", "plan_b")),
    ],
)
async def test_s023_c2_d12_the_control_state_is_mapped_as_designed(
    hass, freezer, site, control, expected, attribute
):
    await set_switch(hass, site.entry, True)
    site.device.control(**control)
    await advance(hass, freezer, 10)
    sensor = state_of(hass, site.entry, "sensor", "ems_control_state")
    assert sensor.state == expected
    if attribute:
        assert sensor.attributes[attribute[0]] == attribute[1]


@pytest.mark.parametrize(
    ("device_value", "expected"),
    [
        ("unknown", "no_data"),
        ("ok", "ok"),
        ("no_charge", "no_charge"),
        ("no_sell", "no_sell"),
        ("grid_charging", "grid_charging"),
        ("sideways", "unknown"),
    ],
)
async def test_s023_c2_d12_the_loop_state_is_mapped_as_designed(
    hass, freezer, site, device_value, expected
):
    await set_switch(hass, site.entry, True)
    site.device.control(loop_state=device_value)
    await advance(hass, freezer, 10)
    assert state_of(hass, site.entry, "sensor", "ems_loop_state").state == expected


async def test_s023_c2_a_null_active_slot_is_unknown_not_zero(hass, freezer, site):
    await set_switch(hass, site.entry, True)
    site.device.control(active_slot=None)
    await advance(hass, freezer, 10)
    assert state_of(hass, site.entry, "sensor", "ems_active_slot").state == "unknown"


# =========================================================================== c2: contract mapping


FULL = {
    "battery_soc": 61.0,
    "battery_power": 1200.0,
    "pv_power": 2300.0,
    "load_power": 1500.0,
    "grid_power": 3400.0,
    "battery_voltage": 52.4,
    "battery_current": 22.9,
    "pv_energy_today": 11.1,
    "grid_import_energy_today": 4.4,
    "grid_export_energy_today": 2.2,
    "battery_charge_energy_today": 5.5,
    "battery_discharge_energy_today": 3.3,
    "battery_charge_energy_total": 1234.5,
    "battery_discharge_energy_total": 1111.5,
}


def ha_state(values, **override):
    body = deepcopy(EXAMPLE)
    body["readings"] = [
        {"key": key, "name": key, "unit": "", "value": value}
        for key, value in values.items()
    ]
    body.update(override)
    return body


def mapped(body):
    from custom_components.energy_compass.ems_device import source_rows

    return source_rows(body)


def numbers(rows):
    return {
        round(abs(value), 6)
        for value in rows.values()
        if isinstance(value, int | float) and not isinstance(value, bool)
    }


def test_s023_c2_the_client_maps_every_key_of_the_openapi_example():
    rows = mapped(EXAMPLE)
    assert rows["soc"] == 54
    assert abs(rows["battery_power"]) == 1200
    assert rows["grid_import_power"] == 3400
    assert rows["grid_export_power"] == 0
    assert 2100 not in numbers(rows)  # tou_1_time is not a source


def test_s023_c2_d11_every_key_the_adr_lists_reaches_a_source_row():
    rows = mapped(ha_state(FULL))
    assert rows["soc"] == 61
    assert rows["pv_power"] == 2300
    assert rows["load_power"] == 1500
    assert rows["pv_energy_today"] == 11.1
    assert rows["grid_export_energy_today"] == 2.2
    assert abs(rows["battery_power"]) == 1200
    missing = [
        key
        for key, value in FULL.items()
        if key != "grid_power" and round(abs(value), 6) not in numbers(rows)
    ]
    assert missing == []


@pytest.mark.parametrize(
    ("grid", "imported", "exported"), [(3400, 3400, 0), (-2800, 0, 2800), (0, 0, 0)]
)
def test_s023_c2_grid_power_is_split_into_import_and_export(grid, imported, exported):
    rows = mapped(ha_state({**FULL, "grid_power": float(grid)}))
    assert rows["grid_import_power"] == imported
    assert rows["grid_export_power"] == exported


def test_s023_c2_a_null_or_missing_reading_is_no_value_not_zero():
    values = {key: value for key, value in FULL.items() if key != "load_power"}
    values["battery_soc"] = None
    rows = mapped(ha_state(values))
    assert rows["soc"] is None
    assert rows.get("load_power") is None
    assert rows["pv_power"] == 2300


# =========================================================================== c3: 24 h, no writes


async def test_s023_c3_calibration_with_the_mode_off_the_controller_writes_and_reads(
    hass, freezer, site
):
    """The scenario of the 24 h case does move the inverter when the mode is off."""
    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    await drive(hass, freezer, site.entry, 180)
    assert site.inverter.writes, "the scenario must make the controller write"
    assert site.inverter.reads > 0
    assert guarded_calls(events)
    assert site.device.requests == []


@pytest.mark.timeout(900)
async def test_s023_c3_24_hours_in_ems_device_mode_not_one_write_and_not_one_stick_read(
    hass, freezer, site
):
    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    await set_switch(hass, site.entry, True)
    await drive(hass, freezer, site.entry, 24 * 60)
    assert guarded_calls(events) == []
    assert site.inverter.writes == []
    assert site.inverter.reads == 0
    # the device really was the source: it answered the whole day
    assert len(site.device.requests) >= 24 * 60 * 0.9
    assert state_of(hass, site.entry, "sensor", "ems_control_state").state == "plan"
    assert issue_of(hass, site.entry) is None


async def test_s023_c3_the_gate_closes_in_the_same_turn_the_switch_goes_on(
    hass, freezer, site
):
    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    controller_of(site.entry).async_set_mode("Auto")
    publish_plan(site.entry, datetime.now(UTC))
    refresh_telemetry(hass)
    await set_switch(hass, site.entry, True)
    await run_controller(site.entry, "right_after_on")
    assert site.inverter.writes == []
    assert site.inverter.reads == 0
    assert guarded_calls(events) == []


async def test_s023_c3_the_runtime_sensor_shows_ems_device_even_when_paused_by_hand(
    hass, freezer, site
):
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": PAUSE}, blocking=True
    )
    await set_switch(hass, site.entry, True)
    controller_of(site.entry).async_set_mode("Auto")
    publish_plan(site.entry, datetime.now(UTC))
    refresh_telemetry(hass)
    await run_controller(site.entry)
    assert controller_of(site.entry).state.runtime["code"] == "ems_device"
    assert hass.states.get(RUNTIME).attributes["runtime"]["code"] == "ems_device"
    assert hass.states.get(PAUSE).state == "on"


def test_s023_c3_the_runtime_code_has_text_in_both_languages():
    pl = texts.text("ems_device", "pl")
    en = texts.text("ems_device", "en")
    assert pl == (
        "Sterowanie przejęło urządzenie EMS: Energy Compass nie zapisuje falownika "
        "i nie odpytuje sticka"
    )
    assert en == (
        "The EMS device has taken over control: Energy Compass does not write to the "
        "inverter or poll the stick"
    )


# =========================================================================== c4: device lost


async def test_s023_c4_d13_one_lost_packet_flips_the_connection_not_the_values(
    hass, freezer, site
):
    await set_switch(hass, site.entry, True)
    site.device.mode = "timeout"
    await advance(hass, freezer, 10)
    connection = state_of(hass, site.entry, "binary_sensor", "ems_connection")
    assert connection.state == "off"
    assert connection.attributes["last_error"] == "timeout"
    assert state_of(hass, site.entry, "sensor", "ems_control_state").state == "plan"
    assert state_of(hass, site.entry, "sensor", "ems_writes_today").state == "37"
    assert issue_of(hass, site.entry) is None


@pytest.mark.parametrize(
    ("mode", "error"),
    [
        ("timeout", "timeout"),
        ("refused", "cannot_connect"),
        ("401", "bad_token"),
        ("html", "bad_response"),
    ],
)
async def test_s023_c4_the_last_error_is_named(hass, freezer, site, mode, error):
    await set_switch(hass, site.entry, True)
    site.device.mode = mode
    await advance(hass, freezer, 10)
    connection = state_of(hass, site.entry, "binary_sensor", "ems_connection")
    assert connection.attributes["last_error"] == error


async def test_s023_c4_d13_five_minutes_without_an_answer_raise_a_repair_issue_and_no_takeover(
    hass, freezer, site
):
    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    await set_switch(hass, site.entry, True)
    controller_of(site.entry).async_set_mode("Auto")
    site.device.mode = "timeout"
    await advance(hass, freezer, 240)
    assert issue_of(hass, site.entry) is None, "not before five minutes"
    await advance(hass, freezer, 100)
    issue = issue_of(hass, site.entry)
    assert issue is not None
    assert issue.translation_key == "ems_device_unreachable"
    assert issue.is_fixable is False
    assert issue.severity == ir.IssueSeverity.ERROR
    assert issue.translation_placeholders["host"] == HOST
    assert issue.translation_placeholders["error"] == "no answer within 5 s"
    assert SINCE.match(issue.translation_placeholders["since"])
    # the switch stays on, the sensors are gone, nobody took over
    assert state_of(hass, site.entry, "switch", "ems_device").state == "on"
    for key in SENSORS:
        assert state_of(hass, site.entry, "sensor", key).state == "unavailable", key
    assert state_of(hass, site.entry, "binary_sensor", "ems_connection").state == "off"
    publish_plan(site.entry, datetime.now(UTC))
    refresh_telemetry(hass)
    await run_controller(site.entry, "while_lost")
    await advance(hass, freezer, 120)
    assert site.inverter.writes == []
    assert site.inverter.reads == 0
    assert guarded_calls(events) == []
    assert controller_of(site.entry).state.runtime["code"] == "ems_device"


async def test_s023_c4_d13_the_issue_says_since_the_switch_was_turned_on_when_there_was_no_answer_ever(
    hass, freezer, site
):
    site.device.mode = "refused"
    await set_switch(hass, site.entry, True)
    await advance(hass, freezer, 330)
    issue = issue_of(hass, site.entry)
    assert issue is not None
    assert issue.translation_placeholders["since"] == "the switch was turned on"
    assert issue.translation_placeholders["error"] == "no connection"


async def test_s023_c4_d13_the_next_good_answer_deletes_the_issue_and_brings_the_values_back(
    hass, freezer, site
):
    await set_switch(hass, site.entry, True)
    site.device.mode = "timeout"
    await advance(hass, freezer, 330)
    assert issue_of(hass, site.entry) is not None
    site.device.mode = "ok"
    await advance(hass, freezer, 10)
    assert issue_of(hass, site.entry) is None
    assert state_of(hass, site.entry, "sensor", "ems_control_state").state == "plan"
    assert state_of(hass, site.entry, "binary_sensor", "ems_connection").state == "on"


# =========================================================================== c5: switch off


async def test_s023_c5_d14_switching_off_hands_the_inverter_back_within_a_minute(
    hass, freezer, site
):
    await set_switch(hass, site.entry, True)
    site.device.mode = "timeout"
    await advance(hass, freezer, 330)
    assert issue_of(hass, site.entry) is not None
    controller_of(site.entry).async_set_mode("Auto")
    publish_plan(site.entry, datetime.now(UTC))
    refresh_telemetry(hass)
    await advance(hass, freezer, 60, step=10)
    assert site.inverter.writes == []

    await set_switch(hass, site.entry, False)
    # the issue goes and the device description is unavailable at once
    assert issue_of(hass, site.entry) is None
    for key in SENSORS:
        assert state_of(hass, site.entry, "sensor", key).state == "unavailable", key
    assert state_of(hass, site.entry, "binary_sensor", "ems_connection").state == (
        "unavailable"
    )
    publish_plan(site.entry, datetime.now(UTC))
    refresh_telemetry(hass)
    for _ in range(6):  # 60 s in 10 s steps
        refresh_telemetry(hass)
        await advance(hass, freezer, 10)
    await run_controller(site.entry, "within_a_minute")
    assert site.inverter.writes, "the controller must write again within 60 s"
    assert site.inverter.reads > 0
    assert controller_of(site.entry).state.runtime["code"] != "ems_device"


async def test_s023_c5_the_client_stops_polling_when_the_switch_goes_off(
    hass, freezer, site
):
    await set_switch(hass, site.entry, True)
    await advance(hass, freezer, 30)
    await set_switch(hass, site.entry, False)
    count = len(site.device.requests)
    await advance(hass, freezer, 120)
    assert len(site.device.requests) == count


# =========================================================================== c6: mode off


async def test_s023_c6_with_the_mode_off_stored_settings_cost_nothing(
    hass, freezer, site
):
    """Settings alone neither poll the device nor change what the controller does."""
    events = async_capture_events(hass, EVENT_CALL_SERVICE)
    await drive(hass, freezer, site.entry, 60)
    assert site.device.requests == []
    assert site.inverter.writes
    assert guarded_calls(events)
    for key in SENSORS:
        assert state_of(hass, site.entry, "sensor", key).state == "unavailable", key
    assert controller_of(site.entry).state.runtime["code"] != "ems_device"
    assert issue_of(hass, site.entry) is None


async def test_s023_c6_a_failing_device_with_the_mode_off_raises_nothing(
    hass, freezer, site
):
    assert state_of(hass, site.entry, "switch", "ems_device").state == "off"
    site.device.mode = "timeout"
    await advance(hass, freezer, 600)
    assert issue_of(hass, site.entry) is None
    assert site.device.requests == []


# =========================================================================== secrets


async def test_s023_d16_the_token_appears_nowhere(hass, freezer, site, caplog):
    caplog.set_level("DEBUG")
    await set_switch(hass, site.entry, True)
    await advance(hass, freezer, 20)
    site.device.mode = "401"
    await advance(hass, freezer, 330)
    site.device.mode = "timeout"
    await advance(hass, freezer, 30)
    assert issue_of(hass, site.entry) is not None

    dumped = json.dumps(
        [[s.entity_id, s.state, dict(s.attributes)] for s in hass.states.async_all()],
        default=str,
    )
    assert TOKEN not in dumped
    issue = issue_of(hass, site.entry)
    assert TOKEN not in json.dumps(issue.translation_placeholders, default=str)
    from custom_components.energy_compass import diagnostics

    report = await diagnostics.async_get_config_entry_diagnostics(hass, site.entry)
    assert TOKEN not in json.dumps(report, default=str)
    assert TOKEN not in caplog.text


# =========================================================================== copy (D17)


PL = {
    "options.step.menu.menu_options.ems_device": "Urządzenie EMS",
    "options.step.ems_device.title": "Urządzenie EMS",
    "options.step.ems_device.description": (
        "Gdy przełącznik „Urządzenie EMS” jest włączony, Energy Compass nie zapisuje nic do "
        "falownika i nie odpytuje sticka Solarman: odczyty bierze z urządzenia EMS, a "
        "falownikiem steruje samo urządzenie. Do czasu zapisu przez urządzenie falownik "
        "zachowuje ostatnie nastawy.\n\nPodaj adres urządzenia w sieci domowej i jego token "
        "API (43 znaki, generowany na urządzeniu). Zapis sprawdza połączenie raz.\n\nSam "
        "przełącznik jest na urządzeniu Energy Compass, w sekcji Sterowanie; jego zmiana nie "
        "wymaga tego formularza ani restartu.\n\n{status}"
    ),
    "options.step.ems_device.data.host": "Adres urządzenia",
    "options.step.ems_device.data.token": "Token API",
    "options.step.ems_device.data_description.host": (
        "Adres IP albo nazwa hosta, np. 192.168.1.50 lub ems.local — bez http:// i bez "
        "ścieżki. Puste oba pola: usuwa zapisane ustawienia."
    ),
    "options.step.ems_device.data_description.token": (
        "Zostaw puste, aby zachować zapisany token."
    ),
    "options.abort.ems_nothing_to_save": "Nic nie zapisano: oba pola są puste.",
    "options.error.ems_host_required": "Wpisz adres urządzenia.",
    "options.error.ems_host_invalid": (
        "To nie jest adres IP ani nazwa hosta. Wpisz sam adres, np. 192.168.1.50 — bez "
        "http://, portu i ścieżki."
    ),
    "options.error.ems_token_required": "Wpisz token API urządzenia.",
    "options.error.ems_token_invalid": (
        "Token ma 43 znaki: litery, cyfry, „-” i „_”. Skopiuj go w całości."
    ),
    "options.error.ems_bad_token": (
        "Zły token — urządzenie go odrzuciło. Wygeneruj nowy token na urządzeniu i wklej "
        "go tutaj."
    ),
    "options.error.ems_cannot_connect": (
        "Brak połączenia z urządzeniem pod tym adresem (czekano 5 s). Sprawdź adres i czy "
        "urządzenie jest włączone i w tej samej sieci."
    ),
    "options.error.ems_bad_response": (
        "Pod tym adresem odpowiada coś innego niż urządzenie EMS albo jego oprogramowanie "
        "nie ma API dla Home Assistant. Sprawdź adres lub zaktualizuj urządzenie."
    ),
    "options.error.ems_clear_while_on": (
        "Najpierw wyłącz przełącznik „Urządzenie EMS”, potem usuń ustawienia."
    ),
    "entity.switch.ems_device.name": "Urządzenie EMS",
    "entity.sensor.ems_control_state.name": "Urządzenie EMS: sterowanie",
    "entity.sensor.ems_control_state.state.off": "Wyłączone",
    "entity.sensor.ems_control_state.state.hold": "Wstrzymane — bez zapisów",
    "entity.sensor.ems_control_state.state.plan": "Wykonuje plan",
    "entity.sensor.ems_control_state.state.failsafe": "Program bezpieczny",
    "entity.sensor.ems_control_state.state.stopping": "Wyłączanie…",
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.name": (
        "Przyczyna programu bezpiecznego"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.control_disabled": (
        "sterowanie wyłączone"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.write_ineffective": (
        "zapis nieskuteczny"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.no_plan": (
        "brak planu"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.no_time": (
        "brak czasu z NTP"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.clock_skew": (
        "zegar falownika się rozjechał"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.plan_expired": (
        "plan wygasł"
    ),
    "entity.sensor.ems_control_state.state_attributes.control_enabled.name": (
        "Sterowanie włączone na urządzeniu"
    ),
    "entity.sensor.ems_control_state.state_attributes.raw_state.name": (
        "Nieznany stan z urządzenia"
    ),
    "entity.sensor.ems_active_slot.name": "Urządzenie EMS: aktywny slot",
    "entity.sensor.ems_loop_state.name": "Urządzenie EMS: kontrola pętli",
    "entity.sensor.ems_loop_state.state.no_data": "Brak danych",
    "entity.sensor.ems_loop_state.state.ok": "OK",
    "entity.sensor.ems_loop_state.state.no_charge": "Rozbieżność: brak ładowania",
    "entity.sensor.ems_loop_state.state.no_sell": "Rozbieżność: brak sprzedaży",
    "entity.sensor.ems_loop_state.state.grid_charging": (
        "Rozbieżność: ładowanie z sieci"
    ),
    "entity.sensor.ems_writes_today.name": "Urządzenie EMS: zapisy dziś",
    "entity.sensor.ems_write_limit.name": "Urządzenie EMS: dzienny limit zapisów",
    "entity.binary_sensor.ems_connection.name": "Urządzenie EMS: połączenie",
    "entity.binary_sensor.ems_connection.state_attributes.host.name": "Adres",
    "entity.binary_sensor.ems_connection.state_attributes.firmware_version.name": (
        "Oprogramowanie"
    ),
    "entity.binary_sensor.ems_connection.state_attributes.last_ok.name": (
        "Ostatni udany odczyt"
    ),
    "entity.binary_sensor.ems_connection.state_attributes.last_error.name": (
        "Ostatni błąd"
    ),
    "entity.binary_sensor.ems_connection.state_attributes.inverter_state.name": (
        "Stan odczytu falownika"
    ),
    "issues.ems_device_unreachable.title": "Urządzenie EMS nie odpowiada",
    "issues.ems_device_unreachable.description": (
        "Energy Compass nie dostał odczytu z urządzenia EMS ({host}) od {since}: {error}. "
        "Odczyty z urządzenia są niedostępne.\n\nEnergy Compass nadal nie pisze do "
        "falownika i nie odpytuje sticka — nie przejmuje sterowania samodzielnie. Jeśli "
        "urządzenie działa, dalej steruje falownikiem.\n\nSprawdź zasilanie i Wi-Fi "
        "urządzenia, adres i token (Konfiguruj → Urządzenie EMS). Zgłoszenie zniknie po "
        "pierwszym udanym odczycie.\n\nUwaga: wyłączenie przełącznika „Urządzenie EMS” "
        "oddaje sterowanie Energy Compass w ciągu 60 s. Zrób to tylko, gdy sterowanie na "
        "urządzeniu jest wyłączone albo urządzenie jest odłączone od falownika — inaczej "
        "dwa systemy będą zapisywać do falownika."
    ),
}
EN = {
    "options.step.menu.menu_options.ems_device": "EMS device",
    "options.step.ems_device.title": "EMS device",
    "options.step.ems_device.description": (
        "When the “EMS device” switch is on, Energy Compass writes nothing to the inverter "
        "and does not poll the Solarman stick: it reads from the EMS device, and the device "
        "itself controls the inverter. Until the device writes, the inverter keeps its last "
        "settings.\n\nEnter the device's address on your home network and its API token (43 "
        "characters, generated on the device). Saving checks the connection once.\n\nThe "
        "switch itself is on the Energy Compass device, in the Controls section; changing "
        "it needs neither this form nor a restart.\n\n{status}"
    ),
    "options.step.ems_device.data.host": "Device address",
    "options.step.ems_device.data.token": "API token",
    "options.step.ems_device.data_description.host": (
        "IP address or host name, e.g. 192.168.1.50 or ems.local — no http:// and no path. "
        "Both fields empty: removes the stored settings."
    ),
    "options.step.ems_device.data_description.token": (
        "Leave empty to keep the stored token."
    ),
    "options.abort.ems_nothing_to_save": "Nothing saved: both fields are empty.",
    "options.error.ems_host_required": "Enter the device address.",
    "options.error.ems_host_invalid": (
        "This is not an IP address or host name. Enter the address only, e.g. "
        "192.168.1.50 — no http://, port or path."
    ),
    "options.error.ems_token_required": "Enter the device's API token.",
    "options.error.ems_token_invalid": (
        "The token is 43 characters: letters, digits, “-” and “_”. Copy all of it."
    ),
    "options.error.ems_bad_token": (
        "Wrong token — the device rejected it. Generate a new token on the device and "
        "paste it here."
    ),
    "options.error.ems_cannot_connect": (
        "No connection to the device at this address (waited 5 s). Check the address and "
        "that the device is on and on the same network."
    ),
    "options.error.ems_bad_response": (
        "Something other than the EMS device answers at this address, or its firmware has "
        "no Home Assistant API. Check the address or update the device."
    ),
    "options.error.ems_clear_while_on": (
        "Turn the “EMS device” switch off first, then remove the settings."
    ),
    "entity.switch.ems_device.name": "EMS device",
    "entity.sensor.ems_control_state.name": "EMS device: control",
    "entity.sensor.ems_control_state.state.off": "Off",
    "entity.sensor.ems_control_state.state.hold": "Held — no writes",
    "entity.sensor.ems_control_state.state.plan": "Running the plan",
    "entity.sensor.ems_control_state.state.failsafe": "Fail-safe program",
    "entity.sensor.ems_control_state.state.stopping": "Stopping…",
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.name": (
        "Fail-safe reason"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.control_disabled": (
        "control disabled"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.write_ineffective": (
        "write ineffective"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.no_plan": (
        "no plan"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.no_time": (
        "no NTP time"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.clock_skew": (
        "inverter clock drifted"
    ),
    "entity.sensor.ems_control_state.state_attributes.failsafe_reason.state.plan_expired": (
        "plan expired"
    ),
    "entity.sensor.ems_control_state.state_attributes.control_enabled.name": (
        "Control enabled on the device"
    ),
    "entity.sensor.ems_control_state.state_attributes.raw_state.name": (
        "Unknown state from the device"
    ),
    "entity.sensor.ems_active_slot.name": "EMS device: active slot",
    "entity.sensor.ems_loop_state.name": "EMS device: loop check",
    "entity.sensor.ems_loop_state.state.no_data": "No data",
    "entity.sensor.ems_loop_state.state.ok": "OK",
    "entity.sensor.ems_loop_state.state.no_charge": "Mismatch: not charging",
    "entity.sensor.ems_loop_state.state.no_sell": "Mismatch: not selling",
    "entity.sensor.ems_loop_state.state.grid_charging": (
        "Mismatch: charging from the grid"
    ),
    "entity.sensor.ems_writes_today.name": "EMS device: writes today",
    "entity.sensor.ems_write_limit.name": "EMS device: daily write limit",
    "entity.binary_sensor.ems_connection.name": "EMS device: connection",
    "entity.binary_sensor.ems_connection.state_attributes.host.name": "Address",
    "entity.binary_sensor.ems_connection.state_attributes.firmware_version.name": (
        "Firmware"
    ),
    "entity.binary_sensor.ems_connection.state_attributes.last_ok.name": (
        "Last successful reading"
    ),
    "entity.binary_sensor.ems_connection.state_attributes.last_error.name": (
        "Last error"
    ),
    "entity.binary_sensor.ems_connection.state_attributes.inverter_state.name": (
        "Inverter reading state"
    ),
    "issues.ems_device_unreachable.title": "The EMS device does not answer",
    "issues.ems_device_unreachable.description": (
        "Energy Compass has had no reading from the EMS device ({host}) since {since}: "
        "{error}. Readings from the device are unavailable.\n\nEnergy Compass still does "
        "not write to the inverter or poll the stick — it does not take over control by "
        "itself. If the device is running, it keeps controlling the inverter.\n\nCheck the "
        "device's power and Wi-Fi, the address and the token (Configure → EMS device). "
        "This issue clears after the first successful reading.\n\nNote: turning the “EMS "
        "device” switch off hands control back to Energy Compass within 60 s. Do it only "
        "when control on the device is off or the device is disconnected from the inverter "
        "— otherwise two systems will write to the inverter."
    ),
}


def dig(tree, path):
    node = tree
    for part in path.split("."):
        node = node[part]
    return node


@pytest.mark.parametrize("path", sorted(EN))
def test_s023_d17_english_copy_is_in_strings_and_en_json(path):
    strings = json.loads((COMPONENT / "strings.json").read_text())
    english = json.loads((COMPONENT / "translations/en.json").read_text())
    assert dig(strings, path) == EN[path]
    assert dig(english, path) == EN[path]


@pytest.mark.parametrize("path", sorted(PL))
def test_s023_d17_polish_copy_is_in_pl_json(path):
    polish = json.loads((COMPONENT / "translations/pl.json").read_text())
    assert dig(polish, path) == PL[path]


def test_s023_d17_both_languages_carry_the_same_keys():
    assert set(PL) == set(EN)


def test_s023_d17_the_control_state_and_loop_states_are_enum_options():
    strings = json.loads((COMPONENT / "strings.json").read_text())
    sensors = strings["entity"]["sensor"]
    assert set(sensors["ems_control_state"]["state"]) == {
        "off",
        "hold",
        "plan",
        "failsafe",
        "stopping",
    }
    assert set(sensors["ems_loop_state"]["state"]) == {
        "no_data",
        "ok",
        "no_charge",
        "no_sell",
        "grid_charging",
    }
