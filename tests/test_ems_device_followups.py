"""T-204: follow-ups of the EMS device mode (S-023), pinned at the seam they touch."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from custom_components.energy_compass import controller_native as native
from custom_components.energy_compass import controller_profile as profile
from custom_components.energy_compass.controller_run import EmsDeviceTookOver
from custom_components.energy_compass.coordinator import (
    EnergyCompassCoordinator,
    InputError,
)
from custom_components.energy_compass.ems_device import EmsDevice


class _Services:
    def __init__(self):
        self.calls = []

    async def async_call(self, *args, **kwargs):
        self.calls.append(args)


def _port(enabled):
    controller = SimpleNamespace(
        coordinator=SimpleNamespace(ems_device=SimpleNamespace(enabled=enabled))
    )
    hass = SimpleNamespace(services=_Services())
    port = native.HassPort.__new__(native.HassPort)
    port.hass, port.controller = hass, controller
    return port, hass


COMMAND = profile.Command("number.x", 5, "charge")


async def test_a_write_after_the_mode_went_on_is_refused_not_dropped_silently():
    port, hass = _port(True)
    with pytest.raises(EmsDeviceTookOver):
        await port.write(COMMAND)
    assert hass.services.calls == []


async def test_a_write_with_the_mode_off_reaches_the_service():
    port, hass = _port(False)
    await port.write(COMMAND)
    assert hass.services.calls == [
        ("number", "set_value", {"entity_id": "number.x", "value": 5})
    ]


# --- (4) the first reading after switch-on ---------------------------------------------


def _device(**fields):
    device = EmsDevice.__new__(EmsDevice)
    device.enabled, device.last_ok, device.lost = True, None, False
    for key, value in fields.items():
        setattr(device, key, value)
    return device


def test_the_device_awaits_its_first_reading_until_one_arrives_or_it_is_lost():
    assert _device().awaiting_first_reading is True
    assert _device(last_ok=datetime.now(UTC)).awaiting_first_reading is False
    assert _device(lost=True).awaiting_first_reading is False
    assert _device(enabled=False).awaiting_first_reading is False


class _Coordinator(EnergyCompassCoordinator):
    def __init__(self, device):
        self.ems_device = device
        self._closed = False
        self.controller = None
        self._generation = 0
        self._epoch = 0
        self._fingerprint = None
        self._soc_recovery = None
        self._previous_soc = None
        self.invalidated = []

    def _inputs(self):
        raise InputError("source unavailable")

    def _invalidate(self, status, reason):
        self.invalidated.append((status, reason))

    def _schedule(self, delay):
        pass


def test_unavailable_sources_before_the_first_reading_keep_the_plan_not_invalid_input():
    coordinator = _Coordinator(_device())
    coordinator._source_changed(None)
    assert coordinator.invalidated == [("calculating", "ems_device_pending")]


@pytest.mark.parametrize("fields", [{"lost": True}, {"enabled": False}])
def test_unavailable_sources_after_the_loss_or_with_the_mode_off_are_invalid_input(
    fields,
):
    coordinator = _Coordinator(_device(**fields))
    coordinator._source_changed(None)
    assert coordinator.invalidated == [("invalid_input", "source unavailable")]
