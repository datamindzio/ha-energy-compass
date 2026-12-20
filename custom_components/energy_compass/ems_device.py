"""The "EMS device" mode: the device reads and writes the inverter, Home Assistant only watches.

S-023, ADR-0023 (docs/design/S-023.md in the ems repo). While the mode is on:

* nothing writes to the inverter and nothing reads the Solarman stick: the gate is
  `EmsDevice.enabled`, closed in the same event-loop turn the switch goes on and
  consulted at the choke points (`HassPort.write` / `read_registers`, the executor's
  first step, the blueprint runtime service);
* `EmsDeviceClient`-style polling reads `GET /api/ha/state` every 10 s and the
  configured source entities are answered from the device's readings (`overlay`);
* the device's control state is published as entities;
* no answer for 5 minutes raises a repair issue; Home Assistant never takes over.

The mode, host and token are runtime data of the entry: the switch state lives in its
own `Store`, host and token in `options["ems_device"]`. Toggling or saving never
reloads the entry.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .settings import DOMAIN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

OPTION = "ems_device"
POLL_SECONDS = 10
TIMEOUT_SECONDS = 5
LOST_SECONDS = 300
PATH = "/api/ha/state"

CONTROL_STATES = ("off", "hold", "plan", "failsafe", "stopping")
LOOP_STATES = ("no_data", "ok", "no_charge", "no_sell", "grid_charging")
LOOP_MAP = {"unknown": "no_data"}
FAILSAFE_REASONS = (
    "control_disabled",
    "write_ineffective",
    "no_plan",
    "no_time",
    "clock_skew",
    "plan_expired",
)
ERRORS = ("timeout", "cannot_connect", "bad_token", "bad_response")

_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_HOST = re.compile(
    r"[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?(\.[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?)*"
)
_BEARER = re.compile(r"^bearer\s+", re.IGNORECASE)

# Device reading key -> (source row, default unit). `grid_power` is split below.
READING_ROWS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "battery_soc": ("soc", "%"),
        "battery_power": ("battery_power", "W"),
        "pv_power": ("pv_power", "W"),
        "load_power": ("load_power", "W"),
        "grid_power": ("grid_power", "W"),
        "battery_voltage": ("battery_voltage", "V"),
        "battery_current": ("battery_current", "A"),
        "pv_energy_today": ("pv_energy_today", "kWh"),
        "grid_import_energy_today": ("grid_import_energy_today", "kWh"),
        "grid_export_energy_today": ("grid_export_energy_today", "kWh"),
        "battery_charge_energy_today": ("battery_charge_energy_today", "kWh"),
        "battery_discharge_energy_today": ("battery_discharge_energy_today", "kWh"),
        "battery_charge_energy_total": ("battery_charge_energy_total", "kWh"),
        "battery_discharge_energy_total": ("battery_discharge_energy_total", "kWh"),
    }
)
# Source row of the mapping above -> the measurement or estimator role it answers.
MEASUREMENT_ROWS = (
    "battery_power",
    "pv_power",
    "load_power",
    "grid_import_power",
    "grid_export_power",
    "pv_energy_today",
    "grid_export_energy_today",
)
ESTIMATOR_ROWS: Mapping[str, str] = MappingProxyType(
    {
        "charge_counter": "battery_charge_energy_total",
        "discharge_counter": "battery_discharge_energy_total",
        "voltage": "battery_voltage",
        "current": "battery_current",
        "power": "battery_power",
        "pv_power": "pv_power",
        "grid_power": "grid_power",
        "load_power": "load_power",
    }
)


# --------------------------------------------------------------------------- pure parts


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def valid_state(body: Any) -> bool:
    """The body is an `HaState` (contract: api/device-http.openapi.yaml)."""
    if not isinstance(body, dict):
        return False
    control = body.get("control")
    return (
        isinstance(body.get("firmware_version"), str)
        and isinstance(body.get("inverter"), dict)
        and isinstance(body.get("readings"), list)
        and isinstance(control, dict)
        and all(
            key in control
            for key in (
                "enabled",
                "state",
                "failsafe_reason",
                "active_slot",
                "loop_state",
                "writes_today",
                "write_limit",
            )
        )
    )


def readings(body: Mapping[str, Any]) -> dict[str, tuple[float | None, str]]:
    """Source row -> (value, unit) of one `HaState`; every row is present, None = no value."""
    found: dict[str, tuple[float | None, str]] = {}
    given: dict[str, tuple[float | None, str]] = {}
    for item in body.get("readings") or ():
        if isinstance(item, Mapping) and isinstance(item.get("key"), str):
            given[item["key"]] = (
                _number(item.get("value")),
                str(item.get("unit") or ""),
            )
    for key, (row, default_unit) in READING_ROWS.items():
        value, unit = given.get(key, (None, ""))
        found[row] = (value, unit or default_unit)
    grid, unit = found["grid_power"]
    found["grid_import_power"] = (None if grid is None else max(0.0, grid), unit)
    found["grid_export_power"] = (None if grid is None else max(0.0, -grid), unit)
    return found


def source_rows(ha_state: Mapping[str, Any]) -> dict[str, float | None]:
    """The source rows the coordinator reads, from one `HaState` body (ADR-0023 §3)."""
    return {row: value for row, (value, _unit) in readings(ha_state).items()}


def control_state(control: Mapping[str, Any]) -> str | None:
    state = control.get("state")
    if (
        state == "failsafe"
        and control.get("enabled") is False
        and control.get("failsafe_reason") == "control_disabled"
    ):
        return "stopping"
    return state if state in CONTROL_STATES and state != "stopping" else None


ACTIVE_ROW_MODES = MappingProxyType(
    {
        "GRID_CHARGE": "grid_charge",
        "HOLD": "hold",
        "SELL": "sell",
        "SELF_USE": "self_use",
    }
)


def flow_mode(control: Mapping[str, Any]) -> tuple[str, bool, str | None]:
    """(`flow_mode`, balance, failsafe_reason) of one `control` block (ADR-0052 §3).

    The row the device executes (`active_row`, firmware with S-067) gives the mode; a
    plan without one is `unknown`, never an error. A fail-safe program executes no
    plan row, so its row is ignored. A held device writes nothing and says nothing
    about what the battery does: `unknown`.
    """
    state = control_state(control)
    if state in ("off", "stopping"):
        return "control_off", False, None
    if state == "failsafe":
        reason = control.get("failsafe_reason")
        return "failsafe", False, reason if isinstance(reason, str) else None
    row = control.get("active_row") if state == "plan" else None
    if isinstance(row, Mapping) and row.get("mode") in ACTIVE_ROW_MODES:
        return ACTIVE_ROW_MODES[row["mode"]], row.get("balance") is True, None
    return "unknown", False, None


def loop_state(control: Mapping[str, Any]) -> str | None:
    value = LOOP_MAP.get(control.get("loop_state"), control.get("loop_state"))
    return value if value in LOOP_STATES else None


def normalize_host(raw: str) -> str:
    return (raw or "").strip()


def normalize_token(raw: str) -> str:
    token = _BEARER.sub("", (raw or "").strip())
    return token.strip()


def host_valid(host: str) -> bool:
    return len(host) <= 253 and _HOST.fullmatch(host) is not None


def token_valid(token: str) -> bool:
    return _TOKEN.fullmatch(token) is not None


def stored(options: Mapping[str, Any]) -> tuple[str, str] | None:
    """Host and token saved in the entry options, or None."""
    found = options.get(OPTION) or {}
    host, token = found.get("host"), found.get("token")
    if isinstance(host, str) and isinstance(token, str) and host and token:
        return host, token
    return None


def error_text(code: str | None, language: str) -> str:
    polish = language.startswith("pl")
    table = _ERRORS_PL if polish else _ERRORS_EN
    return table.get(code or "", code or "")


_ERRORS_PL = {
    "timeout": "brak odpowiedzi w 5 s",
    "cannot_connect": "brak połączenia",
    "bad_token": "urządzenie odrzuciło token",
    "bad_response": "niepoprawna odpowiedź urządzenia",
}
_ERRORS_EN = {
    "timeout": "no answer within 5 s",
    "cannot_connect": "no connection",
    "bad_token": "the device rejected the token",
    "bad_response": "invalid answer from the device",
}


async def async_fetch(
    hass: HomeAssistant, host: str, token: str
) -> tuple[dict[str, Any] | None, str | None]:
    """One `GET /api/ha/state`: (body, None) or (None, error code)."""
    session = async_get_clientsession(hass)
    try:
        async with session.request(
            "get",
            f"http://{host}{PATH}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
        ) as response:
            status = response.status
            text = await response.text() if status == 200 else ""
    except TimeoutError:
        return None, "timeout"
    except aiohttp.ClientError:
        return None, "cannot_connect"
    if status == 401:
        return None, "bad_token"
    if status != 200:
        return None, "bad_response"
    try:
        body = json.loads(text)
    except ValueError:
        return None, "bad_response"
    return (body, None) if valid_state(body) else (None, "bad_response")


# --------------------------------------------------------------------------- state overlay


@dataclass(frozen=True)
class DeviceState:
    """What a state of Home Assistant looks like to the readers of a source."""

    state: str
    attributes: Mapping[str, Any]
    last_updated: datetime
    last_reported: datetime
    last_changed: datetime


class _StateReader:
    """`hass.states` look-alike: the device's readings for the bound entities."""

    def __init__(self, get: Callable[[str], Any]) -> None:
        self.get = get


class _HassView:
    """`hass` look-alike for readers that only call `hass.states.get`."""

    def __init__(self, get: Callable[[str], Any]) -> None:
        self.states = _StateReader(get)


def role_rows(configuration: Mapping[str, Any]) -> dict[str, str]:
    """Entity id -> source row, for every bound entity the device answers."""
    from .soc_estimator_config import ROLES, binding

    found: dict[str, str] = {}
    sources = configuration.get("sources") or {}
    soc = sources.get("soc")
    if isinstance(soc, Mapping) and soc.get("entity_id") and not soc.get("attribute"):
        found[soc["entity_id"]] = "soc"
    for name in MEASUREMENT_ROWS:
        chosen = (configuration.get("measurements") or {}).get(name)
        entity = (chosen or {}).get("entity") or {}
        if (
            entity.get("entity_id")
            and not entity.get("attribute")
            and not chosen.get("statistic_id")
        ):
            found[entity["entity_id"]] = name
    for role in ROLES:
        row = ESTIMATOR_ROWS.get(role)
        if row is None:
            continue
        bound = binding(configuration, role)
        if bound is not None and bound.attribute is None:
            found.setdefault(bound.entity_id, row)
    return found


# --------------------------------------------------------------------------- the device


class EmsDevice:
    """Mode switch, poller and published state of one entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.enabled = False
        self.data: dict[str, Any] | None = None
        self._readings: dict[str, tuple[float | None, str]] = {}
        self.polled_at: datetime | None = None
        self.last_ok: datetime | None = None
        self.last_error: str | None = None
        self.failing_since: datetime | None = None
        self.switched_on_at: datetime | None = None
        self.lost = False
        self._store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.ems_device")
        self._listeners: list[Callable[[], None]] = []
        self._unsub_timer: CALLBACK_TYPE | None = None
        self._task: asyncio.Task | None = None
        self._stopped = False
        self._map_for: Any = None
        self._map: dict[str, str] = {}

    # ------------------------------------------------------------------ lifecycle

    async def async_start(self) -> None:
        raw = await self._store.async_load()
        self.enabled = isinstance(raw, dict) and raw.get("enabled") is True
        if self.enabled:
            self._begin()

    async def async_stop(self) -> None:
        self._stopped = True
        self._end()

    @property
    def credentials(self) -> tuple[str, str] | None:
        return stored(self.entry.options)

    @property
    def configured(self) -> bool:
        return self.credentials is not None

    @callback
    def _begin(self) -> None:
        self._reset()
        self.switched_on_at = dt_util.utcnow()
        if self._unsub_timer is None:
            self._unsub_timer = async_track_time_interval(
                self.hass, self._tick, timedelta(seconds=POLL_SECONDS)
            )
        self._poll_now()

    @callback
    def _end(self) -> None:
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        if self._task is not None and not self._task.done():
            self._task.cancel()
        self._task = None
        self._clear_issue()
        self._reset()

    def _reset(self) -> None:
        self.data = None
        self._readings = {}
        self.polled_at = self.last_ok = self.last_error = None
        self.failing_since = self.switched_on_at = None
        self.lost = False

    async def async_set_enabled(self, on: bool) -> None:
        """Flip the mode. The gate changes before the first await."""
        if on == self.enabled:
            return
        if on and not self.configured:
            return
        self.enabled = on
        if on:
            self._begin()
        else:
            self._end()
        self._notify()
        self.coordinator.async_ems_device_changed()
        await self._store.async_save({"enabled": on})

    # ------------------------------------------------------------------ polling

    @callback
    def _tick(self, _now: datetime) -> None:
        self._poll_now()

    @callback
    def _poll_now(self) -> None:
        if not self.enabled or self._stopped:
            return
        if self._task is not None and not self._task.done():
            return
        self._task = self.hass.async_create_task(
            self._poll(), f"energy_compass ems_device poll {self.entry.entry_id}"
        )

    async def _poll(self) -> None:
        credentials = self.credentials
        if credentials is None:
            body, error = None, "bad_response"
        else:
            body, error = await async_fetch(self.hass, *credentials)
        if not self.enabled or self._stopped:
            return
        now = dt_util.utcnow()
        before = (self._readings, self.lost)
        self.polled_at = now
        if error is None and body is not None:
            self._succeeded(body, now)
        else:
            self._failed(error or "bad_response", now)
        self._notify()
        if (self._readings, self.lost) != before:
            self.coordinator.async_ems_device_changed()

    def _succeeded(self, body: dict[str, Any], now: datetime) -> None:
        self.data = body
        self._readings = readings(body)
        self.last_ok = now
        self.last_error = None
        self.failing_since = None
        if self.lost:
            self.lost = False
            self._clear_issue()
        self._check_values(body)

    def _failed(self, error: str, now: datetime) -> None:
        self.last_error = error
        if self.failing_since is None:
            self.failing_since = now
        if not self.lost and (now - self.failing_since).total_seconds() >= LOST_SECONDS:
            self.lost = True
            self._raise_issue(now)

    def _check_values(self, body: Mapping[str, Any]) -> None:
        control = body["control"]
        state = control.get("state")
        if state not in CONTROL_STATES and state != "failsafe":
            _LOGGER.warning("EMS device reports an unknown control state %r", state)
        value = control.get("loop_state")
        if LOOP_MAP.get(value, value) not in LOOP_STATES:
            _LOGGER.warning("EMS device reports an unknown loop state %r", value)

    # ------------------------------------------------------------------ issue

    @property
    def issue_id(self) -> str:
        return f"ems_device_unreachable_{self.entry.entry_id}"

    @property
    def _language(self) -> str:
        return self.hass.config.language

    def _raise_issue(self, now: datetime) -> None:
        credentials = self.credentials
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            self.issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key="ems_device_unreachable",
            translation_placeholders={
                "host": credentials[0] if credentials else "",
                "since": self.since_text(),
                "error": error_text(self.last_error, self._language),
            },
        )

    def _clear_issue(self) -> None:
        ir.async_delete_issue(self.hass, DOMAIN, self.issue_id)

    def since_text(self) -> str:
        if self.last_ok is None:
            return (
                "włączenia przełącznika"
                if self._language.startswith("pl")
                else ("the switch was turned on")
            )
        return dt_util.as_local(self.last_ok).strftime("%d.%m %H:%M")

    # ------------------------------------------------------------------ published state

    @property
    def available(self) -> bool:
        """The device's values exist: mode on and not lost for five minutes."""
        return self.enabled and not self.lost

    @property
    def awaiting_first_reading(self) -> bool:
        """The mode is on and the device has not answered yet (nor been lost)."""
        return self.enabled and self.last_ok is None and not self.lost

    @property
    def control(self) -> Mapping[str, Any] | None:
        return None if self.data is None else self.data["control"]

    def add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        self._listeners.append(listener)

        @callback
        def remove() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return remove

    @callback
    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()

    @callback
    def options_saved(self) -> None:
        """Saved host/token take effect on the next poll; availability follows at once.

        The options flow saves without a reload, and Home Assistant forbids update
        listeners next to that, so the flow calls this once the entry is stored.
        """
        self._notify()

    def clock_text(self, moment: datetime | None) -> str:
        if moment is None:
            return ""
        local = dt_util.as_local(moment)
        text = local.strftime("%H:%M:%S")
        if local.date() != dt_util.now().date():
            text = f"{local.strftime('%d.%m')} {text}"
        return text

    def status(self) -> str:
        """The `{status}` line of the options step."""
        polish = self._language.startswith("pl")
        credentials = self.credentials
        if credentials is None:
            return (
                "**Stan:** nie skonfigurowano — przełącznik „Urządzenie EMS” jest niedostępny."
                if polish
                else "**Status:** not configured — the “EMS device” switch is unavailable."
            )
        host = credentials[0]
        if not self.enabled:
            return (
                f"**Stan:** zapisano adres {host}. Przełącznik wyłączony: Energy Compass steruje przez Solarman."
                if polish
                else f"**Status:** address {host} saved. Switch off: Energy Compass controls through Solarman."
            )
        if self.last_ok is None and self.last_error is None:
            return (
                f"**Stan:** przełącznik włączony, czekam na pierwszy odczyt z {host}."
                if polish
                else f"**Status:** switch on, waiting for the first reading from {host}."
            )
        if self.failing_since is not None and self.last_error is not None:
            since = (
                self.clock_text(self.last_ok)
                if self.last_ok is not None
                else (
                    "włączenia przełącznika" if polish else "the switch was turned on"
                )
            )
            error = error_text(self.last_error, self._language)
            return (
                f"**Stan:** przełącznik włączony, brak odczytu z {host} od {since} ({error}). Energy Compass nadal nie pisze do falownika."
                if polish
                else f"**Status:** switch on, no reading from {host} since {since} ({error}). Energy Compass still does not write to the inverter."
            )
        firmware = (self.data or {}).get("firmware_version", "")
        time = self.clock_text(self.last_ok)
        return (
            f"**Stan:** przełącznik włączony, połączono z {host} (oprogramowanie {firmware}), ostatni odczyt {time}. Energy Compass nie pisze do falownika."
            if polish
            else f"**Status:** switch on, connected to {host} (firmware {firmware}), last reading {time}. Energy Compass does not write to the inverter."
        )

    # ------------------------------------------------------------------ readings for the sources

    def overlay(self, entity_id: str) -> DeviceState | None:
        """The device's reading for a bound source entity, or None when it is not one.

        With the mode on a bound entity is never answered by Solarman: until the
        first answer and while the device is lost it reads as unavailable.
        """
        if not self.enabled:
            return None
        configuration = self.coordinator.configuration
        if configuration is not self._map_for:
            self._map = role_rows(configuration)
            self._map_for = configuration
        row = self._map.get(entity_id)
        if row is None:
            return None
        at = self.last_ok or dt_util.utcnow()
        value, unit = self._readings.get(row, (None, ""))
        if self.lost or value is None:
            return DeviceState(STATE_UNAVAILABLE, MappingProxyType({}), at, at, at)
        return DeviceState(
            _format(value),
            MappingProxyType({"unit_of_measurement": unit} if unit else {}),
            at,
            at,
            at,
        )

    def reading(self, row: str) -> tuple[float | None, str] | None:
        """(value, unit) of one source row as the device last sent it; None while lost."""
        if not self.enabled or self.lost:
            return None
        return self._readings.get(row)

    def drives_sources(self) -> bool:
        """Some bound source entity is answered by the device."""
        return bool(role_rows(self.coordinator.configuration))

    def read_state(self, entity_id: str) -> Any:
        """The state a source reader sees: the device's, else Home Assistant's own."""
        found = self.overlay(entity_id)
        return found if found is not None else self.hass.states.get(entity_id)

    def hass_view(self) -> _HassView:
        return _HassView(self.read_state)


def _format(value: float) -> str:
    return str(int(value)) if value == int(value) else repr(value)
