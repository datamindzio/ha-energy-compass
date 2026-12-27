"""The `flow_*` sensors the Lovelace flow card reads (S-067, ADR-0052 §3).

Six read-only sensors per entry carry the live power picture in watts: PV, grid
(> 0 import, < 0 export), battery (> 0 discharge), home load, battery SOC and the
operating mode. In Home Assistant control mode they mirror the configured source
entities at once (state-change driven, no timer); with the EMS device mode on they
mirror the device's readings. A source without a value is no value, never 0 W.

The Home Assistant reads are the integration's own: `resolve_numeric` for a power source
(unit check, multiplier, age limit), the recorder load source and the battery
charge/discharge split as `atlas/mapping.py` reads them, `soc_options` for the SOC
(ADR-0052 §3: the sensors mirror the integration's source rows, no second normalisation).
"""

from collections.abc import Mapping
from typing import Any, ClassVar

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util

from .atlas.mapping import (
    _bound,
    _load_power_binding,
    _resolve_load_w,
    _resolve_soc_pct,
    bound_metric,
)
from .config_models import NumericSetting, resolve_numeric
from .ems_device import flow_mode as device_flow_mode
from .engine.models import InputError
from .entity import entry_device_info
from .flow_schema import entity_ids, snapshot

POWER_KEYS = (
    "flow_pv_power",
    "flow_grid_power",
    "flow_battery_power",
    "flow_load_power",
)
FLOW_KEYS = (*POWER_KEYS, "flow_battery_soc", "flow_mode")
MODES = (
    "grid_charge",
    "hold",
    "sell",
    "self_use",
    "control_off",
    "failsafe",
    "unknown",
)
# Source row of a power sensor -> the device reading row it mirrors in EMS device mode.
DEVICE_ROWS = {
    "flow_pv_power": "pv_power",
    "flow_grid_power": "grid_power",
    "flow_battery_power": "battery_power",
    "flow_load_power": "load_power",
}
# Measurement rows each sensor reads in Home Assistant control mode.
MEASUREMENTS = {
    "flow_pv_power": ("pv_power",),
    "flow_battery_power": (
        "battery_power",
        "battery_charge_power",
        "battery_discharge_power",
    ),
    "flow_load_power": ("load_power",),
    "flow_grid_power": ("grid_import_power", "grid_export_power"),
}
WATTS = {"": 1.0, "W": 1.0, "kW": 1000.0, "MW": 1_000_000.0, "mW": 0.001}
# Native controller row state -> flow mode. Rows of other kinds (BASE, BACKUP) say
# nothing about what the battery does, so they stay `unknown`.
ROW_MODES = {
    "CHARGE_GRID": "grid_charge",
    "HOLD": "hold",
    "CURTAIL": "hold",
    "DISCHARGE_GRID": "sell",
    "SELF_CONSUME": "self_use",
    "CHARGE_PV": "self_use",
}


def to_watts(value: float | None, unit: str | None) -> float | None:
    factor = WATTS.get(unit or "")
    return None if value is None or factor is None else value * factor


def read_config(configuration: Mapping[str, Any], key: str) -> dict[str, Any]:
    """The part of the configuration one flow sensor reads, so its snapshot and state
    tracking cover those entities only."""
    sources = configuration.get("sources") or {}
    config: dict[str, Any] = {"sources": {}}
    if key == "flow_battery_soc":
        if sources.get("soc"):
            config["sources"]["soc"] = sources["soc"]
        config["soc_options"] = configuration.get("soc_options") or {}
        config["settings"] = {
            "capacity_kwh": (configuration.get("settings") or {}).get("capacity_kwh")
        }
        return config
    config["measurements"] = {
        name: configuration["measurements"][name]
        for name in MEASUREMENTS.get(key, ())
        if _bound(configuration, name) is not None
    }
    # `load_power` shadows the recorder load source, so only one of them is read.
    if (
        key == "flow_load_power"
        and "load_power" not in config["measurements"]
        and _load_power_binding(configuration) is not None
    ):
        config["sources"]["load"] = {
            name: sources["load"][name]
            for name in ("mode", "power", "history_unit", "history_sign")
            if name in sources["load"]
        }
    return config


def _reading(
    config: Mapping[str, Any], states: Mapping[str, Any], now, name: str
) -> tuple[bool, float | None]:
    """(bound, watts) of one configured power source, read by `resolve_numeric`.

    The value comes out in the setting's own `unit` (kW from the config flow, which
    stores a W source as unit kW, source_unit W, multiplier +-0.001), not the entity's.
    """
    setting = _bound(config, name)
    if setting is None:
        return False, None
    if setting.get("_missing_registry"):
        # The registered entity was removed: the runtime reads it as unavailable too.
        return True, None
    try:
        value = resolve_numeric(NumericSetting.from_dict(setting), states, now)
    except InputError:
        return True, None
    return True, to_watts(value, setting.get("unit"))


def _difference(
    plus: tuple[bool, float | None], minus: tuple[bool, float | None]
) -> float | None:
    """plus - minus of two optional sources; a bound one without a value is no value.

    With both halves bound each counts only its positive part: one signed sensor bound
    to both (multiplier +1 and -1) would otherwise count twice. A single bound half keeps
    its sign, so a signed sensor bound once still shows both directions.
    """
    if not (plus[0] or minus[0]):
        return None
    if (plus[0] and plus[1] is None) or (minus[0] and minus[1] is None):
        return None
    if plus[0] and minus[0]:
        return max(0.0, plus[1]) - max(0.0, minus[1])
    return plus[1] if plus[0] else -minus[1]


class FlowSensor(SensorEntity):
    """One flow value; the entry's device or its Home Assistant sources answer."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, coordinator, key):
        self.coordinator = coordinator
        self.key = key
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = entry_device_info(coordinator.entry)
        if key in POWER_KEYS:
            self._attr_device_class = SensorDeviceClass.POWER
            self._attr_native_unit_of_measurement = "W"
            self._attr_state_class = SensorStateClass.MEASUREMENT
        elif key == "flow_battery_soc":
            self._attr_device_class = SensorDeviceClass.BATTERY
            self._attr_native_unit_of_measurement = "%"
            self._attr_state_class = SensorStateClass.MEASUREMENT

    @callback
    def _changed(self, *_args):
        self.async_write_ha_state()

    async def async_added_to_hass(self):
        coordinator = self.coordinator
        if (device := coordinator.ems_device) is not None:
            self.async_on_remove(device.add_listener(self._changed))
        if (controller := coordinator.controller) is not None:
            self.async_on_remove(
                controller.async_add_listener(self._changed, runtime=True)
            )
        if ids := entity_ids(read_config(coordinator.configuration, self.key)):
            self.async_on_remove(
                async_track_state_change_event(self.hass, ids, self._changed)
            )

    @property
    def _device(self):
        device = self.coordinator.ems_device
        return device if device is not None and device.enabled else None

    @property
    def available(self) -> bool:
        device = self._device
        return device is None or not device.lost

    def _ha_power(self) -> float | None:
        config = read_config(self.coordinator.configuration, self.key)
        states = snapshot(self.hass, config)
        now = dt_util.utcnow()

        def read(name):
            return _reading(config, states, now, name)

        match self.key:
            case "flow_pv_power":
                return read("pv_power")[1]
            case "flow_load_power":
                if _bound(config, "load_power") is not None:
                    return read("load_power")[1]
                return _resolve_load_w(config, states)
            case "flow_battery_power":
                bound, discharge = read("battery_power")
                if bound:
                    return discharge
                # + = discharge: the charge half counts against it.
                return _difference(
                    read("battery_discharge_power"), read("battery_charge_power")
                )
            case _:
                return _difference(read("grid_import_power"), read("grid_export_power"))

    def _power(self):
        device = self._device
        if device is None:
            return self._ha_power()
        reading = device.reading(DEVICE_ROWS[self.key])
        return None if reading is None else to_watts(*reading)

    def _soc(self):
        device = self._device
        if device is not None:
            reading = device.reading("soc")
            return None if reading is None else reading[0]
        config = read_config(self.coordinator.configuration, self.key)
        percent = _resolve_soc_pct(config, snapshot(self.hass, config))
        return None if percent is None else bound_metric("soc_pct", percent)

    def _mode(self) -> tuple[str | None, bool, str | None]:
        device = self._device
        if device is not None:
            control = device.control
            return (None, False, None) if control is None else device_flow_mode(control)
        controller = self.coordinator.controller
        if controller is None or controller.state.mode != "Auto":
            return "control_off", False, None
        runtime = controller.state.runtime
        mode = (
            ROW_MODES.get(runtime.get("state")) if runtime.get("code") == "ok" else None
        )
        return mode or "unknown", False, None

    @property
    def native_value(self):
        if self.key == "flow_mode":
            return self._mode()[0]
        if self.key == "flow_battery_soc":
            return self._soc()
        power = self._power()
        # A negated 0 W source is -0.0, whose state is "-0.0"; adding 0.0 clears the sign.
        return None if power is None else power + 0.0


class FlowModeSensor(FlowSensor):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = list(MODES)

    @property
    def extra_state_attributes(self):
        _mode, balance, reason = self._mode()
        # ADR-0010: who the state speaks for; `control_off` alone does not say it.
        control_by = "home_assistant" if self._device is None else "ems_device"
        return {
            "balance": balance,
            "failsafe_reason": reason,
            "control_by": control_by,
        }


def flow_sensors(coordinator) -> list[FlowSensor]:
    return [
        FlowModeSensor(coordinator, key)
        if key == "flow_mode"
        else FlowSensor(coordinator, key)
        for key in FLOW_KEYS
    ]
