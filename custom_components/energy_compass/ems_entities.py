"""Entities of the "EMS device" mode (S-023): the switch, the control sensors, the link."""

from typing import ClassVar

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import callback

from .ems_device import CONTROL_STATES, LOOP_STATES, control_state, loop_state
from .entity import entry_device_info

WRITES_NEAR = 180  # the S-021 `ctl.writes_near` threshold


class EmsEntity:
    """Shared identity: one entity per entry on the Energy Compass device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, device, key):
        self.device = device
        self._attr_unique_id = f"{device.entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = entry_device_info(device.entry)

    @callback
    def _changed(self):
        self.async_write_ha_state()

    async def async_added_to_hass(self):
        self.async_on_remove(self.device.add_listener(self._changed))


class EmsDeviceSwitch(EmsEntity, SwitchEntity):
    """The mode itself; unavailable until a host and token are saved."""

    _attr_icon = "mdi:chip"

    def __init__(self, device):
        super().__init__(device, "ems_device")

    @property
    def available(self) -> bool:
        return self.device.configured

    @property
    def is_on(self) -> bool:
        return self.device.enabled

    async def async_turn_on(self, **kwargs):
        await self.device.async_set_enabled(True)

    async def async_turn_off(self, **kwargs):
        await self.device.async_set_enabled(False)


class EmsSensor(EmsEntity, SensorEntity):
    """A value of the device's `control` block; unavailable while off or lost."""

    @property
    def available(self) -> bool:
        return self.device.available

    def _control(self):
        return self.device.control or {}


class EmsControlState(EmsSensor):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = list(CONTROL_STATES)
    _attr_icon = "mdi:cog-transfer"

    def __init__(self, device):
        super().__init__(device, "ems_control_state")

    @property
    def native_value(self):
        control = self.device.control
        return None if control is None else control_state(control)

    @property
    def extra_state_attributes(self):
        control = self.device.control
        if control is None:
            return None
        attributes = {}
        if control.get("failsafe_reason") is not None:
            attributes["failsafe_reason"] = control["failsafe_reason"]
        if isinstance(control.get("enabled"), bool):
            attributes["control_enabled"] = control["enabled"]
        if control_state(control) is None and control.get("state") is not None:
            attributes["raw_state"] = control["state"]
        return attributes


class EmsActiveSlot(EmsSensor):
    _attr_icon = "mdi:timeline-clock-outline"

    def __init__(self, device):
        super().__init__(device, "ems_active_slot")

    @property
    def native_value(self):
        slot = self._control().get("active_slot")
        return slot if isinstance(slot, int) and not isinstance(slot, bool) else None


class EmsLoopState(EmsSensor):
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options: ClassVar[list[str]] = list(LOOP_STATES)

    def __init__(self, device):
        super().__init__(device, "ems_loop_state")

    @property
    def native_value(self):
        control = self.device.control
        return None if control is None else loop_state(control)

    @property
    def icon(self):
        return (
            "mdi:sync"
            if self.native_value in (None, "ok", "no_data")
            else ("mdi:sync-alert")
        )


class EmsCount(EmsSensor):
    _attr_suggested_display_precision = 0

    def __init__(self, device, key, field):
        super().__init__(device, key)
        self._field = field

    @property
    def native_value(self):
        value = self._control().get(self._field)
        if isinstance(value, bool) or not isinstance(value, int | float):
            return None
        return value


class EmsWritesToday(EmsCount):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, device):
        super().__init__(device, "ems_writes_today", "writes_today")

    @property
    def icon(self):
        value = self.native_value
        if value is not None and value >= WRITES_NEAR:
            return "mdi:alert-circle-outline"
        return "mdi:counter"


class EmsWriteLimit(EmsCount):
    _attr_icon = "mdi:gauge"

    def __init__(self, device):
        super().__init__(device, "ems_write_limit", "write_limit")


class EmsConnection(EmsEntity, BinarySensorEntity):
    """The link: on after a good poll, off after a failed one. The token is never shown."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, device):
        super().__init__(device, "ems_connection")

    @property
    def available(self) -> bool:
        return self.device.enabled

    @property
    def is_on(self):
        if self.device.last_error is not None:
            return False
        return True if self.device.last_ok is not None else None

    @property
    def extra_state_attributes(self):
        device = self.device
        credentials = device.credentials
        data = device.data or {}
        attributes = {}
        if credentials is not None:
            attributes["host"] = credentials[0]
        if data.get("firmware_version"):
            attributes["firmware_version"] = data["firmware_version"]
        if device.last_ok is not None:
            attributes["last_ok"] = device.last_ok.isoformat()
        if device.last_error is not None:
            attributes["last_error"] = device.last_error
        if (inverter := data.get("inverter")) and inverter.get("state") is not None:
            attributes["inverter_state"] = inverter["state"]
        return attributes
