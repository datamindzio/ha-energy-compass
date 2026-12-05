"""Where the pack voltage and the battery direction of this installation come from.

The SOC estimator's own bindings come first, then the Solarman device of the Deye
controller. An installation with neither has only its SOC, and the balance tracker
keeps judging by that.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from math import isfinite

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from . import soc_estimator_config as cfg
from .balance_evidence import (
    DISCHARGE_CURRENT_A,
    DISCHARGE_POWER_W,
    TAPER_CURRENT_A,
    TAPER_POWER_W,
)
from .controller_ha import resolve_device
from .controller_profile import Limits
from .sources.bindings import EntityBinding

_VOLTS = {"V": 1.0, "mV": 0.001}
_AMPS = {"A": 1.0, "mA": 0.001}
_WATTS = {"W": 1.0, "kW": 1000.0}


@dataclass(frozen=True)
class Direction:
    """A reading positive while the battery discharges, once `sign` is applied."""

    binding: EntityBinding
    sign: float
    units: Mapping[str, float]
    discharging_above: float
    tapered_within: float


@dataclass(frozen=True)
class EvidenceSources:
    voltage: EntityBinding
    top_voltage_v: float
    direction: Direction | None


def _device_sensor(hass: HomeAssistant, device_id: str, key: str) -> str | None:
    found = [
        item.entity_id
        for item in er.async_entries_for_device(er.async_get(hass), device_id)
        if item.platform == "solarman"
        and item.domain == "sensor"
        and item.translation_key == key
    ]
    return found[0] if len(found) == 1 else None


def evidence_sources(
    hass: HomeAssistant, controller: Mapping | None, config: Mapping
) -> EvidenceSources | None:
    """The sources of top-of-charge evidence; None when no pack voltage is known."""
    controller = controller or {}
    device_id = controller.get("device_id") if controller.get("enabled") else None
    voltage = cfg.binding(config, "voltage")
    estimator = cfg.block(config)
    top = float(config["settings"].get("balance_top_voltage") or 0)
    if not top:
        top = float(estimator.get("full_min_voltage") or 0)
    direction = None
    current = (_AMPS, DISCHARGE_CURRENT_A, TAPER_CURRENT_A)
    power = (_WATTS, DISCHARGE_POWER_W, TAPER_POWER_W)
    for role, limits, key in (
        ("current", current, "current_sign"),
        ("power", power, "power_sign"),
    ):
        if direction is None and (found := cfg.binding(config, role)) is not None:
            direction = Direction(found, cfg.sign(config, key), *limits)
    if device_id:
        if voltage is None:
            resolved = resolve_device(hass, device_id, controller.get("entities"))
            if entity := resolved.entities.get("voltage"):
                voltage = EntityBinding(entity)
        if not top:
            # The program voltage is in units of the 48 V scale; the pack reads x10.
            ceiling = (controller.get("limits") or {}).get(
                "voltage_grid_charge_ceiling", Limits.voltage_grid_charge_ceiling
            )
            top = float(ceiling) * 10
        if direction is None:
            for sensor, limits in (
                ("battery_current", current),
                ("battery_power", power),
            ):
                if entity := _device_sensor(hass, device_id, sensor):
                    direction = Direction(EntityBinding(entity), 1.0, *limits)
                    break
    if voltage is None or not top:
        return None
    return EvidenceSources(voltage, top, direction)


def _number(
    hass: HomeAssistant,
    binding: EntityBinding,
    units: Mapping[str, float],
    now: datetime,
    max_age: float,
) -> float | None:
    state = hass.states.get(binding.entity_id)
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return None
    if (now - state.last_reported).total_seconds() > max_age:
        return None
    raw = state.attributes.get(binding.attribute) if binding.attribute else state.state
    try:
        value = float(raw)
    except TypeError, ValueError:
        return None
    if binding.attribute is None:
        unit = state.attributes.get("unit_of_measurement")
        if unit is not None:
            if unit not in units:
                return None
            value *= units[unit]
    return value if isfinite(value) else None


def read(
    hass: HomeAssistant, sources: EvidenceSources, now: datetime, max_age: float
) -> tuple[float | None, bool | None, bool | None]:
    """The pack voltage, whether the battery discharges and whether its charge has
    tapered off (idle counts); None where unknown."""
    voltage = _number(hass, sources.voltage, _VOLTS, now, max_age)
    direction = sources.direction
    if direction is None:
        return voltage, None, None
    value = _number(hass, direction.binding, direction.units, now, max_age)
    if value is None:
        return voltage, None, None
    value *= direction.sign
    discharging = value > direction.discharging_above
    return voltage, discharging, not discharging and value >= -direction.tapered_within
