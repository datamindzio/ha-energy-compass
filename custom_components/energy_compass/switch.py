"""The night balancing switch, and the switch of the native Deye controller."""

from homeassistant.components.switch import SwitchEntity
from homeassistant.util import dt as dt_util

from .controller_entity import DeyeControllerEntity
from .entity import EnergyCompassEntity
from .settings import NIGHT_OFF_AT, NIGHT_WINDOW, merged_configuration

NIGHT_ATTRIBUTES = (
    "night_window_start",
    "night_window_end",
    "night_window_active",
    "night_completed",
    "last_completed",
    "completion_evidence",
)


async def async_setup_entry(hass, entry, async_add_entities):
    entities = [NightBalancingSwitch(entry.runtime_data, "night_balancing")]
    controller = entry.runtime_data.controller
    if controller is not None and controller.engine == "native":
        entities.append(DeyePauseSwitch(controller))
    async_add_entities(entities)


class NightBalancingSwitch(EnergyCompassEntity, SwitchEntity):
    """Balance the battery every night; stored with the entry's settings."""

    @property
    def available(self) -> bool:
        return bool(self.coordinator.configuration["sources"].get("battery_enabled"))

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.configuration["settings"].get(self.key, False))

    @property
    def extra_state_attributes(self):
        settings = self.coordinator.configuration["settings"]
        report = self.coordinator.balance_report() or {}
        return {
            **{
                key: settings.get(key, default) for key, default in NIGHT_WINDOW.items()
            },
            **{key: report.get(key) for key in NIGHT_ATTRIBUTES},
        }

    async def async_turn_on(self, **kwargs):
        await self._async_set(True)

    async def async_turn_off(self, **kwargs):
        await self._async_set(False)

    async def _async_set(self, on: bool) -> None:
        config = merged_configuration(self.coordinator.entry)
        if config["settings"].get(self.key, False) == on:
            return
        config["settings"][self.key] = on
        if not on:
            config[NIGHT_OFF_AT] = dt_util.utcnow().isoformat()
        # The solve takes minutes on small hosts: the switch answers at once.
        await self.coordinator.async_apply_configuration(config, wait=False)
        if (controller := self.coordinator.controller) is not None:
            controller.async_night_balancing_changed()
        self.async_write_ha_state()


class DeyePauseSwitch(DeyeControllerEntity, SwitchEntity):
    """Stops every inverter write while on; the decision is still computed."""

    def __init__(self, controller):
        super().__init__(controller, "deye_pause")

    @property
    def is_on(self):
        return self.controller.state.paused

    async def async_turn_on(self, **kwargs):
        self.controller.async_set_paused(True)
        await self.controller.async_save_now()

    async def async_turn_off(self, **kwargs):
        self.controller.async_set_paused(False)
        await self.controller.async_save_now()
