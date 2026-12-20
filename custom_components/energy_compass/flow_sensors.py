"""The `flow_*` sensors the Lovelace flow card reads (S-067, ADR-0052 §3).

Six read-only sensors per entry carry the live power picture in watts: PV, grid
(> 0 import, < 0 export), battery (> 0 discharge), home load, battery SOC and the
operating mode. In Home Assistant control mode they mirror the configured source
entities at once (state-change driven, no timer); with the EMS device mode on they
mirror the device's readings. A source without a value is no value, never 0 W.
"""

import math
from collections.abc import Mapping
from typing import Any, ClassVar

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import callback
from homeassistant.helpers.event import async_track_state_change_event

from .ems_device import flow_mode as device_flow_mode
from .entity import entry_device_info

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
MEASUREMENTS = {
    "flow_pv_power": ("pv_power",),
    "flow_battery_power": ("battery_power",),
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


def number(raw: Any) -> float | None:
    """A finite number from a state, or None: unavailable, unknown and text are no value."""
    if raw in (None, STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        value = float(raw)
    except TypeError, ValueError:
        return None
    return value if math.isfinite(value) else None


def to_watts(value: float | None, unit: str | None) -> float | None:
    factor = WATTS.get(unit or "")
    return None if value is None or factor is None else value * factor


def _binding(setting: Any) -> tuple[str, str | None] | None:
    if not isinstance(setting, Mapping):
        return None
    entity = setting.get("entity") if "entity" in setting else setting
    if isinstance(entity, Mapping) and entity.get("entity_id"):
        return entity["entity_id"], entity.get("attribute")
    return None


def _entity_ids(configuration: Mapping[str, Any]) -> list[str]:
    found = []
    for names in MEASUREMENTS.values():
        for name in names:
            bound = _binding((configuration.get("measurements") or {}).get(name))
            if bound:
                found.append(bound[0])
    soc = _binding((configuration.get("sources") or {}).get("soc"))
    if soc:
        found.append(soc[0])
    return found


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
        if ids := _entity_ids(coordinator.configuration):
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

    def _state_number(self, binding) -> float | None:
        if binding is None:
            return None
        entity_id, attribute = binding
        state = self.hass.states.get(entity_id)
        if state is None:
            return None
        return number(state.attributes.get(attribute) if attribute else state.state)

    def _source_watts(self, name: str) -> tuple[bool, float | None]:
        """(bound, watts) of one configured power source."""
        setting = (self.coordinator.configuration.get("measurements") or {}).get(name)
        binding = _binding(setting)
        if binding is None:
            return False, None
        state = self.hass.states.get(binding[0])
        value = self._state_number(binding)
        if value is None or state is None:
            return True, None
        value *= float(setting.get("multiplier", 1.0) or 1.0)
        unit = state.attributes.get("unit_of_measurement") or setting.get("unit")
        return True, to_watts(value, unit)

    def _power(self):
        device = self._device
        if device is not None:
            reading = device.reading(DEVICE_ROWS[self.key])
            return None if reading is None else to_watts(*reading)
        names = MEASUREMENTS[self.key]
        found = [self._source_watts(name) for name in names]
        if len(names) == 1:
            return found[0][1]
        (in_bound, imported), (out_bound, exported) = found
        if not (in_bound or out_bound):
            return None
        if (in_bound and imported is None) or (out_bound and exported is None):
            return None
        return (imported or 0.0) - (exported or 0.0)

    def _soc(self):
        device = self._device
        if device is not None:
            reading = device.reading("soc")
            return None if reading is None else reading[0]
        return self._state_number(
            _binding((self.coordinator.configuration.get("sources") or {}).get("soc"))
        )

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
        return self._power()


class FlowModeSensor(FlowSensor):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = list(MODES)

    @property
    def extra_state_attributes(self):
        _mode, balance, reason = self._mode()
        return {"balance": balance, "failsafe_reason": reason}


def flow_sensors(coordinator) -> list[FlowSensor]:
    return [
        FlowModeSensor(coordinator, key)
        if key == "flow_mode"
        else FlowSensor(coordinator, key)
        for key in FLOW_KEYS
    ]
