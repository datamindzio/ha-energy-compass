"""Configurable household energy advice; the optional Deye controller writes the inverter."""

import asyncio
import logging
from copy import deepcopy
from pathlib import Path

from homeassistant.const import Platform
from homeassistant.helpers import config_validation as cv

from .controller_ha import DeyeController, async_auto_enable, process_session
from .controller_services import async_register as async_register_controller_services
from .coordinator import EnergyCompassCoordinator
from .ems_device import EmsDevice
from .notifications_ha import STORE_KEY, WindowNotifier
from .notifications_ha import (
    async_register_services as async_register_notification_services,
)
from .settings import (
    BALANCE_DIRECTION_ISSUE,
    DOMAIN,
    ENGINE_LEGACY_ISSUE,
    default_configuration,
    explicit_strategy_fields,
)

PLATFORMS = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SELECT,
    Platform.SWITCH,
]

# hassfest requires CONFIG_SCHEMA once a domain defines async_setup; this integration is
# config-entry only (no YAML), same rule as e.g. `config_entry_only_config_schema` users.
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LOGGER = logging.getLogger(__name__)

FRONTEND_URL = "/energy_compass_frontend"
CARD_SCRIPT = "energy-compass-flow-card.js"
FRONTEND_KEY = f"{DOMAIN}_frontend"

GUIDE_URL = "https://github.com/datamindzio/ha-energy-compass/blob/main/docs/guide"


def _raise_legacy_notice(hass) -> None:
    """One dismissible notice per installation: the local engine is legacy.

    The issue is never deleted on unload or restart, which would forget that the
    user ignored it.
    """
    from homeassistant.helpers import issue_registry as ir

    language = "pl" if hass.config.language == "pl" else "en"
    ir.async_create_issue(
        hass,
        DOMAIN,
        ENGINE_LEGACY_ISSUE,
        is_fixable=False,
        severity=ir.IssueSeverity.WARNING,
        translation_key=ENGINE_LEGACY_ISSUE,
        learn_more_url=f"{GUIDE_URL}.{language}.md#migrating-to-1-0",
    )


async def _async_register_card(hass) -> None:
    """Serve the flow card and add it to every dashboard (ADR-0052 §1, once per start).

    A failure is logged and never stops the integration: the card is an extra.
    The `?v=` query follows the manifest version so a browser fetches a new card
    after an update; the card loads all its other files from `/<version>/` paths.
    """
    if hass.data.get(FRONTEND_KEY):
        return
    hass.data[FRONTEND_KEY] = True
    try:
        from homeassistant.components import frontend
        from homeassistant.components.http import StaticPathConfig
        from homeassistant.loader import async_get_integration

        http = getattr(hass, "http", None)
        if http is None:
            _LOGGER.debug("No http component: the flow card is not registered")
            return
        version = (await async_get_integration(hass, DOMAIN)).version
        directory = Path(__file__).parent / "frontend"
        # The same directory is also served under `<FRONTEND_URL>/<version>`: the card script
        # imports every module and stylesheet from there, so each release has new URLs for all
        # of them (FM-F9-19). Registered first so the longer prefix wins in any aiohttp version.
        await http.async_register_static_paths(
            [
                StaticPathConfig(f"{FRONTEND_URL}/{version}", str(directory), False),
                StaticPathConfig(FRONTEND_URL, str(directory), False),
            ]
        )
        frontend.add_extra_js_url(hass, f"{FRONTEND_URL}/{CARD_SCRIPT}?v={version}")
    except Exception:
        _LOGGER.warning(
            "Could not register the Energy Compass flow card", exc_info=True
        )


async def async_setup(hass, config) -> bool:
    """Register the domain-wide Atlas backfill service (ADR-0019 §8).

    HA rule: a service is registered once in `async_setup`, not per entry. Registered
    unconditionally so it exists on the off path too (ADR-0019 §3: "registered but
    inert" — the handler itself raises `ServiceValidationError` when no entry has
    Atlas enabled and registered). This does import the `atlas` package (and
    transitively `atlas_sink`, for its type definitions) even with Atlas disabled
    everywhere, same as opening the `energy_atlas` options step already does; it
    starts no thread, opens no file and makes no network call, which is what the
    off-path test actually asserts (ADR-0019 §3's "not imported" text is scoped to
    `async_setup_entry`, entry-per-entry overhead, not this domain-wide call).
    """
    from .atlas.backfill_service import async_register as async_register_backfill

    async_register_backfill(hass)
    async_register_controller_services(hass)
    async_register_notification_services(hass)
    process_session(hass)
    await _async_register_card(hass)
    return True


async def async_setup_entry(hass, entry) -> bool:
    """Own all scheduling and source subscriptions through the config entry."""
    async_auto_enable(hass, entry)
    coordinator = EnergyCompassCoordinator(hass, entry)
    entry.runtime_data = coordinator
    try:
        # First: the controller's snapshot and the coordinator's first read need the mode.
        coordinator.ems_device = EmsDevice(hass, entry, coordinator)
        await coordinator.ems_device.async_start()
        if (entry.options.get("controller") or {}).get("enabled"):
            coordinator.controller = DeyeController(hass, entry, coordinator)
            await coordinator.controller.async_start()
        coordinator.notifier = WindowNotifier(hass, entry, coordinator)
        await coordinator.notifier.async_start()
        atlas_settings = entry.options.get("atlas", {})
        if atlas_settings.get("enabled"):
            # ADR-0019 §3: only imported/started when Atlas is enabled. Started before
            # the coordinator so the first solve (dispatched by async_start) carries
            # the payload builder.
            from .atlas import AtlasBridge

            coordinator.atlas = AtlasBridge(
                hass, entry, coordinator.configuration, atlas_settings
            )
            await coordinator.atlas.async_start()
        await coordinator.async_start()
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception, asyncio.CancelledError:
        # CancelledError is a BaseException: a setup cancelled mid-way (HA shutdown during
        # a reload) must still release the notifier timer, controller, atlas and device.
        if coordinator.notifier is not None:
            await coordinator.notifier.async_stop()
        if coordinator.controller is not None:
            await coordinator.controller.async_stop()
        if coordinator.atlas is not None:
            await coordinator.atlas.async_stop()
        await coordinator.async_stop()
        if coordinator.ems_device is not None:
            await coordinator.ems_device.async_stop()
        raise
    _raise_legacy_notice(hass)
    return True


async def async_unload_entry(hass, entry) -> bool:
    """Unload entities before releasing the entry's runtime ownership."""
    if await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        coordinator = entry.runtime_data
        if coordinator.notifier is not None:
            await coordinator.notifier.async_stop()
            coordinator.notifier = None
        if coordinator.controller is not None:
            await coordinator.controller.async_stop()
            coordinator.controller = None
        if coordinator.atlas is not None:
            await coordinator.atlas.async_stop()
        await coordinator.async_stop()
        if coordinator.ems_device is not None:
            await coordinator.ems_device.async_stop()
            coordinator.ems_device = None
        return True
    return False


async def async_remove_entry(hass, entry) -> None:
    """Delete every Atlas site key and the controller and notification stores of this entry.

    Orphaned Atlas sites stay in Atlas (ADR-0019 §4).
    """
    from homeassistant.helpers import issue_registry as ir
    from homeassistant.helpers.storage import Store

    from .atlas import forget_entry

    await hass.async_add_executor_job(forget_entry, hass, entry.entry_id)
    ir.async_delete_issue(
        hass, DOMAIN, BALANCE_DIRECTION_ISSUE.format(entry_id=entry.entry_id)
    )
    # The removed entry is still listed while this runs.
    if all(
        other.entry_id == entry.entry_id
        for other in hass.config_entries.async_entries(DOMAIN)
    ):
        ir.async_delete_issue(hass, DOMAIN, ENGINE_LEGACY_ISSUE)
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.controller").async_remove()
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.balance_top").async_remove()
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.ems_device").async_remove()
    ir.async_delete_issue(hass, DOMAIN, f"ems_device_unreachable_{entry.entry_id}")
    await Store(
        hass, 1, STORE_KEY.format(domain=DOMAIN, entry_id=entry.entry_id)
    ).async_remove()
    hass.data.get(DOMAIN, {}).get("controller_sessions", {}).pop(entry.entry_id, None)


async def async_migrate_entry(hass, entry) -> bool:
    """Fill absent configuration fields while retaining every existing choice."""
    if entry.version > 3:
        return False
    if entry.version < 3:
        current = deepcopy(dict(entry.data))
        defaults = default_configuration(
            current.get("currency", "EUR"),
            current.get("timezone", hass.config.time_zone),
        )

        def fill(target, fallback):
            for key, value in fallback.items():
                if key not in target:
                    target[key] = deepcopy(value)
                elif isinstance(value, dict) and isinstance(target[key], dict):
                    fill(target[key], value)

        fill(current, defaults)
        options = deepcopy(dict(entry.options))
        if "configuration" in options:
            fill(options["configuration"], defaults)
        for target in (
            current,
            *([options["configuration"]] if "configuration" in options else []),
        ):
            target["explicit_strategy_fields"] = explicit_strategy_fields(
                target["settings"]
            )
        hass.config_entries.async_update_entry(
            entry, data=current, options=options, version=3
        )
    return True
