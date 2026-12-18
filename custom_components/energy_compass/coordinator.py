"""Entry-owned scheduling, input generations and coherent result publication."""

import asyncio
import json
import logging
from collections import deque
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from functools import partial
from zoneinfo import ZoneInfo

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from . import calibration
from .balance_evidence import (
    balance_row_active,
    balance_run_end,
    follow_top,
    latch_from_store,
    latch_to_store,
    night_report,
)
from .balance_evidence_ha import evidence_sources
from .balance_evidence_ha import read as read_evidence
from .balance_tracker import (
    balance_settings,
    confirmed_percent,
    empty_state,
    observe,
    planned_window,
    seed_from_history,
    sensor_state,
    valid_state,
)
from .balance_tracker import (
    status as balance_status,
)
from .config_models import SourceConfig
from .daily_export import (
    DAILY_EXPORT_MEASUREMENTS,
    daily_export_active,
    daily_export_observations,
)
from .engine.dispatch_policy import dwell_group, mode_run_start
from .engine.models import InputError, SolveError
from .flow_schema import entity_ids, rebind_configuration, snapshot
from .runtime import (
    _coverage,
    _soc,
    async_balance_history,
    async_history,
    available_forecasts,
    compute,
    effective_settings,
    freshness_deadline,
    measurement_diagnostics,
    restore_commitment,
    restore_export_commitment,
    restore_grid_charge_commitment,
)
from .settings import (
    BALANCE_DIRECTION_ISSUE,
    DOMAIN,
    NUMBERS,
    merged_configuration,
    night_window,
    stamp_night_off,
)
from .snapshot_dump import DIRNAME as SNAPSHOT_DIRNAME
from .soc_estimator_config import ESTIMATE_KEY, counter_mode
from .soc_estimator_config import entity_ids as estimator_entity_ids
from .soc_estimator_ha import SocEstimator
from .sources.bindings import merge_continuations, parse_intervals, parse_timestamp

_LOGGER = logging.getLogger(__name__)
# An upward SOC jump (BMS recalibration near full) keeps the retained plan for
# this long while fresh reports confirm the new level; beyond it, it is an error.
SOC_REBASE_GRACE_SECONDS = 300


class EnergyCompassCoordinator(DataUpdateCoordinator):
    """Keep one worker per entry and discard superseded or unloaded generations."""

    def __init__(self, hass, entry):
        super().__init__(hass, _LOGGER, name=DOMAIN, config_entry=entry)
        self.entry = entry
        self.configuration = merged_configuration(entry)
        self.data = {"status": "calculating", "valid": False}
        self._closed = False
        self._generation = 0
        # Bumped with _generation only when a running result becomes wrong
        # (configuration, registry or invalid input), not when it is merely old.
        self._epoch = 0
        self._pending = False
        self._runner = None
        self._worker = None
        self._debounce = None
        self._boundary = None
        self._refresh_due = None
        self._inputs_valid_until = None
        self._source_unsub = None
        self._registry_unsub = None
        self._fingerprint = None
        self._soc_reference = None
        self._previous_soc = None
        self._soc_recovery = None
        self._soc_recovery_last = None
        self._soc_rebase_since = None
        self._published_at = None
        # The rate limit measures starts, not publications: a solve that fails
        # or times out consumed the same budget as one that published.
        self._calculation_started_at = None
        self._calculation_starts = deque()
        self._calculations = 0
        self.last_successful_plan_at = None
        self._anchors = {}
        self._store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.anchors")
        self._battery_commitment = None
        self._dispatch_store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.dispatch")
        self._export_commitment = None
        self._export_store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.export")
        self._grid_charge_commitment = None
        self._grid_charge_store = Store(
            hass, 1, f"{DOMAIN}.{entry.entry_id}.grid_charge"
        )
        self._balance = None
        # False while the state is only a failed seed: nothing worth persisting,
        # so the next start retries the recorder.
        self._balance_persist = True
        self._balance_store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.balance")
        self._balance_unsub = None
        # The top of charge the balance row in force has reached.
        self._top_latch = None
        self._top_latch_changed = False
        self._top_store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.balance_top")
        self._calibration = calibration.empty_state()
        self._calibration_store = Store(
            hass, 1, f"{DOMAIN}.{entry.entry_id}.calibration"
        )
        self.soc_estimator = SocEstimator(hass, entry, self)
        self.previous_plan = None
        # Set by async_setup_entry only when options["atlas"]["enabled"] (ADR-0019 §3).
        self.atlas = None
        # Set by async_setup_entry only when options["controller"]["enabled"].
        self.controller = None
        # Set by async_setup_entry for every entry (window notifications, DD-5).
        self.notifier = None
        # Set by async_setup_entry for every entry ("EMS device" mode, S-023).
        self.ems_device = None
        # Serializes async_apply_atlas against itself (ADR-0019 §B3, amendment T-411):
        # a save that starts a new bridge must fully stop the old one first.
        self._atlas_lock = asyncio.Lock()

    async def async_start(self):
        """Restore small observation anchors and attach only this entry's listeners."""
        self._anchors = await self._store.async_load() or {}
        self._battery_commitment = restore_commitment(
            await self._dispatch_store.async_load(), dt_util.utcnow()
        )
        self._export_commitment = restore_export_commitment(
            await self._export_store.async_load(), dt_util.utcnow()
        )
        self._grid_charge_commitment = restore_grid_charge_commitment(
            await self._grid_charge_store.async_load(), dt_util.utcnow()
        )
        self._balance = await self._balance_store.async_load()
        if self._balance is not None and not valid_state(self._balance):
            _LOGGER.warning(
                "Invalid stored balance state %r; reseeding from history",
                self._balance,
            )
            self._balance = None
        if self._balance is None:
            self._balance = await self._seed_balance()
        self._top_latch = latch_from_store(await self._top_store.async_load())
        stored = await self._calibration_store.async_load()
        if stored is not None and not calibration.valid_state(stored):
            _LOGGER.warning("Invalid stored calibration state; starting empty")
            stored = None
        self._calibration = stored or calibration.empty_state()
        await self.soc_estimator.async_start(self.configuration)
        self._registry_unsub = self.hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed
        )
        self._subscribe()
        self._balance_unsub = async_track_time_interval(
            self.hass, self._balance_tick, timedelta(minutes=1)
        )
        # ADR-0019 §B4 (amendment T-411): the first solve is backgrounded so
        # `async_setup_entry` returns at once (entities come up with the initial
        # `status: calculating` data) instead of blocking on the MILP (3.5 min on
        # the Pi). `async_stop` still waits for `self._worker` if unload lands
        # while this solve is in flight, and publishes nothing (`self._closed`).
        self.entry.async_create_background_task(
            self.hass, self.async_recalculate(), "energy_compass first solve"
        )
        self.soc_estimator.start_notifying()

    async def async_apply_atlas(self, new_settings: dict) -> None:
        """Apply Atlas settings live: start/stop the sink thread, no entry reload.

        ADR-0019 §B3 (amendment T-411). Runs under a lock: stop the current bridge
        if any (idempotent), detach it, then start a new one only if `new_settings`
        enables Atlas and that environment is already registered. A start failure
        is re-raised (the options step rejects the save, form error `unknown`) and
        `self.atlas` stays `None` either way — a later save or an HA restart retries.
        """
        async with self._atlas_lock:
            if self.atlas is not None:
                await self.atlas.async_stop()
                self.atlas = None
            if not new_settings.get("enabled"):
                return
            from .atlas.storage import is_registered

            environment = new_settings["environment"]
            if not is_registered(self.hass, self.entry.entry_id, environment):
                return
            from .atlas import AtlasBridge

            bridge = AtlasBridge(
                self.hass, self.entry, self.configuration, new_settings
            )
            try:
                await bridge.async_start()
            except Exception:
                _LOGGER.warning(
                    "Energy Atlas failed to start on %s after a settings change",
                    environment,
                    exc_info=True,
                )
                raise
            self.atlas = bridge

    async def async_apply_configuration(
        self, config: dict, *, wait: bool = True
    ) -> None:
        """Adopt a configuration written outside the flows and supersede any run.

        An unusable binding raises `InputError` before anything is persisted or
        unsubscribed, so a rejected save leaves the running state untouched.

        Order is load-bearing: persist, then replace the cached snapshot and move
        the source listeners, then bump the generation, then ask for a
        recalculation. `wait=False` leaves that recalculation running in the
        background so a caller on the UI path returns at once; the published plan
        stays retained until its replacement arrives.
        """
        rebind_configuration(self.hass, deepcopy(config))
        night_was = self.configuration["settings"].get("night_balancing", False)
        night_is = config["settings"].get("night_balancing", False)
        config = dict(config)
        stamp_night_off(config, self.configuration, dt_util.utcnow())
        if counter_mode(config) != counter_mode(self.configuration):
            # Another source is another series: the old reading is no reference
            # for the jump check of the new one.
            self._previous_soc = None
            self._soc_reference = None
            self._soc_recovery = self._soc_recovery_last = None
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, "configuration": config}
        )
        self._subscribe()
        self.soc_estimator.configure(self.configuration)
        self._generation += 1
        self._epoch += 1
        self._fingerprint = None
        self._pending = True
        if night_was != night_is and self.controller is not None:
            # Night rows of the retained plan stop or start counting at once.
            self.controller.async_night_balancing_changed()
        if wait:
            await self.async_recalculate()
        else:
            self.entry.async_create_background_task(
                self.hass, self.async_recalculate(), "energy_compass options apply"
            )

    async def _seed_balance(self):
        """First start: replay recorder SOC; no qualifying hold means due now."""
        if self._evidence_sources() is not None:
            # SOC history cannot prove the pack was ever at the top.
            return empty_state()
        now = dt_util.utcnow()
        try:
            samples = await async_balance_history(self.hass, self.configuration, now)
        except Exception:
            _LOGGER.warning(
                "Balance history unavailable; balance is due now", exc_info=True
            )
            self._balance_persist = False
            return empty_state()
        # Recorder history stores changes only: a pinned SOC leaves no samples,
        # so the seed replays it gap-tolerant.
        settings = replace(
            balance_settings(self.configuration["settings"]), max_gap_seconds=None
        )
        state = seed_from_history(samples, settings)
        self._balance_store.async_delay_save(lambda: self._balance, 1)
        return state

    def _observe_balance(self, values, percent, at):
        if self._balance is None:
            return
        updated = observe(self._balance, percent, at, balance_settings(values))
        if updated != self._balance:
            self._balance = updated
            self._balance_persist = True
            self._balance_store.async_delay_save(lambda: self._balance, 1)

    def _evidence_sources(self):
        if not self.configuration["sources"].get("battery_enabled"):
            return None
        return evidence_sources(
            self.hass, self.entry.options.get("controller"), self.configuration
        )

    def _observe_balance_evidence(self, sources, values, now):
        """One reading of the top-of-charge evidence for the balance hold."""
        max_age = values.get("soc_max_age_seconds", 600)
        voltage, discharging, tapered = read_evidence(
            self._state_reader(), sources, now, max_age
        )
        data = self.data or {}
        active = run_end = None
        if data.get("intervals") and (data.get("valid") or data.get("refreshing")):
            night = values.get("night_balancing", False)
            active = balance_row_active(data["intervals"], now, night_balancing=night)
            run_end = balance_run_end(data["intervals"], now, night_balancing=night)
        max_gap = timedelta(seconds=max_age)
        rest = values.get(
            "balance_rest_voltage_percent", NUMBERS["balance_rest_voltage_percent"][1]
        )
        # A plan may be missing for as long as a published one stays valid.
        plan_gap = timedelta(minutes=2 * values.get("refresh_minutes", 15))
        reading, latch = follow_top(
            self._top_latch,
            now,
            active,
            voltage,
            discharging,
            tapered,
            sources.top_voltage_v,
            max_gap,
            rest_fraction=rest / 100,
            max_plan_gap=max(max_gap, plan_gap),
            run_end=run_end,
        )
        if latch != self._top_latch:
            self._top_latch = latch
            self._top_latch_changed = True
            self._top_store.async_delay_save(lambda: latch_to_store(self._top_latch), 1)
        if reading == 100 and counter_mode(self.configuration):
            # The estimator must have proven the pack full as well.
            view = self.soc_estimator.view()
            reading = (
                None
                if view is None
                else confirmed_percent(
                    reading, view["top_confirmed"], view.get("full_qualified", False)
                )
            )
        self._observe_balance(values, reading, now)

    def _update_balance_issue(self, sources):
        """A repair while a wanted balance can never complete: no battery direction."""
        settings = self.configuration["settings"]
        issue = BALANCE_DIRECTION_ISSUE.format(entry_id=self.entry.entry_id)
        wanted = settings.get("night_balancing") or settings.get("lfp_balance")
        if wanted and sources is not None and sources.direction is None:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="balance_direction_missing",
                translation_placeholders={"name": self.entry.title},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, issue)

    @callback
    def _balance_tick(self, now):
        """Voltage and current move without a recalculation: watch them each minute."""
        if self._closed:
            return
        sources = self._evidence_sources()
        self._update_balance_issue(sources)
        if sources is None:
            return
        before = self._balance
        self._observe_balance_evidence(
            sources, self.configuration["settings"], dt_util.utcnow()
        )
        if self._balance is not before:
            self.async_update_listeners()

    def balance_report(self, now=None):
        """Tracker phase joined with the published plan's hold window."""
        if self._balance is None:
            return None
        now = now or dt_util.utcnow()
        report = balance_status(
            self._balance, now, balance_settings(self.configuration["settings"])
        )
        window = (
            planned_window(self.data.get("intervals", []))
            if self.data.get("valid")
            else None
        )
        sources = self._evidence_sources()
        return {
            **report,
            "state": sensor_state(report["phase"], window is not None),
            "planned_start": window["start"] if window else None,
            "planned_end": window["end"] if window else None,
            "planned_mode": window["mode"] if window else None,
            "pv_series": self.data.get("balance_pv_series"),
            "completion_evidence": "soc" if sources is None else "voltage",
            "completion_missing_source": "battery_direction"
            if sources is not None and sources.direction is None
            else None,
            **night_report(
                now,
                ZoneInfo(self.configuration["timezone"]),
                night_window(self.configuration["settings"]),
                enabled=self.configuration["settings"].get("night_balancing", False),
                last_completed=report["last_completed"],
            ),
        }

    def _observe_calibration(self, config, states, now):
        """Fold counter readings into the calibration store; never raises."""
        try:
            if not any(calibration.configured_blocks(config)):
                return
            readings = calibration.read_counters(config, states, now)
            if calibration.observe(self._calibration, readings, now):
                self._calibration_store.async_delay_save(lambda: self._calibration, 30)
        except Exception:
            _LOGGER.debug("Calibration observation failed", exc_info=True)

    def _record_pv_forecast(self, result, now):
        try:
            if calibration.record_forecast(
                self._calibration, result.get("pv_forecast_hours"), now
            ):
                self._calibration_store.async_delay_save(lambda: self._calibration, 30)
        except Exception:
            _LOGGER.debug("PV forecast recording failed", exc_info=True)

    def calibration_report(self, now=None):
        """Measured round trip and PV forecast accuracy; None without sources."""
        round_trip, pv = calibration.configured_blocks(self.configuration)
        if not (round_trip or pv):
            return None
        now = now or dt_util.utcnow()
        report = {}
        if round_trip:
            params = self.data.get("controller_parameters") or {}
            settings = self.configuration["settings"]
            charge = params.get("eta_charge", settings.get("eta_charge"))
            discharge = params.get("eta_discharge", settings.get("eta_discharge"))
            configured = (
                charge * discharge
                if isinstance(charge, int | float)
                and isinstance(discharge, int | float)
                else None
            )
            report["battery_round_trip"] = calibration.round_trip_report(
                self._calibration, now, configured
            )
        if pv:
            report["pv_forecast_accuracy"] = calibration.pv_accuracy_report(
                self._calibration, now, self.configuration["timezone"]
            )
        return report

    def _subscribe(self):
        if self._source_unsub:
            self._source_unsub()
            self._source_unsub = None
        try:
            self.configuration = rebind_configuration(
                self.hass, merged_configuration(self.entry)
            )
            ids = entity_ids(self.configuration)
            if ids:
                self._source_unsub = async_track_state_change_event(
                    self.hass, ids, self._source_changed
                )
            self._refresh_atlas()
            ir.async_delete_issue(self.hass, DOMAIN, self.entry.entry_id)
        except InputError as err:
            self._invalidate("invalid_input", str(err))
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                self.entry.entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR,
                translation_key="source_removed",
                translation_placeholders={"name": self.entry.title},
            )
        self._update_balance_issue(self._evidence_sources())

    def _refresh_atlas(self):
        if self.atlas is None or self.atlas.sink is None:
            return
        self.atlas.update(self.configuration)

    @callback
    def _registry_changed(self, event):
        tracked = entity_ids(self.configuration) | estimator_entity_ids(
            self.configuration
        )
        if (
            event.data.get("entity_id") in tracked
            or event.data.get("old_entity_id") in tracked
        ):
            self._generation += 1
            self._epoch += 1
            self._fingerprint = None
            self._subscribe()
            self._schedule(0)

    def _content(self, states, values):
        source, missing = available_forecasts(
            SourceConfig.from_dict(self.configuration["sources"]), states
        )
        selected = [missing]

        def visit(value):
            if isinstance(value, dict):
                if "entity_id" in value:
                    state = states.get(value["entity_id"], {})
                    raw = (
                        state.get("attributes", {}).get(value.get("attribute"))
                        if value.get("attribute")
                        else state.get("state")
                    )
                    try:
                        raw = float(raw)
                    except TypeError, ValueError:
                        pass
                    if (
                        source.soc
                        and value["entity_id"] == source.soc.entity_id
                        and value.get("attribute") == source.soc.attribute
                    ):
                        energy, _ = _soc(
                            self.configuration,
                            source,
                            values,
                            states,
                            dt_util.utcnow(),
                            self._previous_soc,
                        )
                        raw = self._soc_trigger_value(
                            energy / values["capacity_kwh"] * 100, values
                        )
                    selected.append((value["entity_id"], value.get("attribute"), raw))
                for child in value.values():
                    visit(child)
            elif isinstance(value, list):
                for child in value:
                    visit(child)

        planning_inputs = {"helpers": self.configuration["helpers"]}
        if source.soc:
            planning_inputs["soc"] = source.soc.to_dict()
        if daily_export_active(values):
            for name in DAILY_EXPORT_MEASUREMENTS:
                planning_inputs[name] = self.configuration.get("measurements", {}).get(
                    name
                )
        if source.battery_enabled and values["daily_cycles"]:
            planning_inputs["throughput_today"] = self.configuration.get(
                "measurements", {}
            ).get("throughput_today")
        visit(planning_inputs)
        if counter_mode(self.configuration) and ESTIMATE_KEY in states:
            energy, _ = _soc(
                self.configuration,
                source,
                values,
                states,
                dt_util.utcnow(),
                self._previous_soc,
            )
            selected.append(
                (
                    ESTIMATE_KEY,
                    None,
                    self._soc_trigger_value(
                        energy / values["capacity_kwh"] * 100, values
                    ),
                )
            )
        groups = [
            price.forecast
            for price in (source.buy, source.sell)
            if price.mode == "forecast"
        ]
        groups.extend(source.pv.arrays)
        if source.load.forecast:
            groups.append((source.load.forecast,))
        for group in groups:
            rows = merge_continuations(
                tuple(
                    parse_intervals(states, binding, dt_util.utcnow())
                    for binding in group
                )
            )
            selected.append(
                [
                    (row.start.isoformat(), row.end.isoformat(), row.value)
                    for row in rows
                ]
            )
        if source.pv.pessimistic:
            # Optional input: a stale or malformed series is a distinct
            # fingerprint (the plan falls back to the median series), never an
            # invalid input.
            try:
                rows = merge_continuations(
                    tuple(
                        parse_intervals(states, binding, dt_util.utcnow())
                        for binding in source.pv.pessimistic
                    )
                )
            except InputError:
                selected.append("pessimistic_pv_unavailable")
            else:
                selected.append(
                    [
                        (row.start.isoformat(), row.end.isoformat(), row.value)
                        for row in rows
                    ]
                )
        return json.dumps(selected, sort_keys=True, default=str)

    def _soc_trigger_value(self, percent, values):
        """The SOC the fingerprint sees: unchanged until it moves by the trigger."""
        if (
            self._soc_reference is not None
            and abs(percent - self._soc_reference) < values["soc_trigger_percent"]
        ):
            return self._soc_reference
        self._soc_reference = percent
        return percent

    @callback
    def soc_estimate_changed(self):
        """Treat a moved estimate like a changed SOC source."""
        self._source_changed(None)

    def _inputs(self):
        # A failed health check consumes the previous deadline; recovery keeps
        # using source events and health polling, never a past 100 ms timer.
        self._inputs_valid_until = None
        config = rebind_configuration(self.hass, merged_configuration(self.entry))
        self.configuration = config
        states = snapshot(self.hass, config, self.read_state)
        now = dt_util.utcnow()
        if (view := self.soc_estimator.view()) is not None and counter_mode(config):
            states[ESTIMATE_KEY] = view
        self._observe_calibration(config, states, now)
        values = effective_settings(config, states, now)
        daily_export_observations(config, states, values, now)
        source, _ = available_forecasts(
            SourceConfig.from_dict(config["sources"]), states
        )
        required = entity_ids(
            {"sources": source.to_dict(), "helpers": config["helpers"]}
        )
        for entity_id in required:
            if entity_id not in states or states[entity_id]["state"] in (
                "unknown",
                "unavailable",
            ):
                if source.soc and entity_id == source.soc.entity_id:
                    self._soc_recovery = self._soc_recovery_last = None
                raise InputError(f"missing or unavailable source: {entity_id}")
        groups = [
            price.forecast
            for price in (source.buy, source.sell)
            if price.mode == "forecast"
        ]
        groups.extend(source.pv.arrays)
        if source.load.forecast:
            groups.append((source.load.forecast,))
        for group in groups:
            rows = merge_continuations(
                tuple(parse_intervals(states, binding, now) for binding in group)
            )
            _coverage(rows, now)
        if source.battery_enabled:
            self._validate_soc(config, source, values, states, now)
            energy, (stamp, _) = _soc(
                config, source, values, states, now, self._previous_soc
            )
            if (sources := self._evidence_sources()) is not None:
                self._observe_balance_evidence(sources, values, now)
            else:
                percent = energy / values["capacity_kwh"] * 100
                self._observe_balance(values, percent, stamp)
        deadline = freshness_deadline(config, states, values, now)
        if deadline is not None and deadline <= now:
            raise InputError("expired_inputs")
        self._inputs_valid_until = deadline
        return config, states, now, values

    def _validate_soc(self, config, source, values, states, now):
        """Rebase a corrected SOC only after fresh plausible reports span a minute."""
        try:
            _soc(config, source, values, states, now, self._previous_soc)
        except InputError as err:
            if str(err) != "SOC measurement jump":
                self._soc_recovery = self._soc_recovery_last = None
                raise
            # Range, age, unit and optional BMS agreement still apply independently.
            try:
                _, observation = _soc(config, source, values, states, now)
            except InputError:
                self._soc_recovery = self._soc_recovery_last = None
                raise
            if observation[0] <= self._previous_soc[0]:
                self._soc_recovery = self._soc_recovery_last = None
                raise
            candidate = self._soc_recovery
            if candidate:
                try:
                    _soc(config, source, values, states, now, candidate)
                    _soc(config, source, values, states, now, self._soc_recovery_last)
                except InputError:
                    candidate = None
                else:
                    if (observation[0] - candidate[0]).total_seconds() >= 60:
                        self._previous_soc = observation
                        self._soc_reference = None
                        self._soc_recovery = self._soc_recovery_last = None
                        self._soc_rebase_since = None
                        return
            if candidate is None:
                self._soc_recovery = observation
            self._soc_recovery_last = observation
            raise
        self._soc_recovery = self._soc_recovery_last = None
        self._soc_rebase_since = None

    def _input_deferred(self, err):
        """A source error that keeps the retained plan instead of `invalid_input`."""
        return self._soc_rebase_deferred(err) or self._ems_device_deferred()

    def _ems_device_deferred(self):
        """Wait for the EMS device's first reading after the mode went on.

        Until that reading (or five minutes of silence, which marks the device
        lost) every bound source reads unavailable. That is not bad data: keep the
        retained plan and report `calculating`; the first reading, or the loss,
        reads the sources again.
        """
        device = self.ems_device
        if device is None or not device.awaiting_first_reading:
            return False
        self._invalidate("calculating", "ems_device_pending")
        return True

    def _soc_rebase_deferred(self, err):
        """Keep the retained plan while an upward SOC jump awaits confirmation.

        Near full charge the BMS may correct SOC upward by several percent in a
        minute. The retained plan then only underestimates stored energy, so
        reporting invalid_input (which makes a controller drop the plan) costs
        more than it protects. Downward jumps, and upward ones that are not
        confirmed within SOC_REBASE_GRACE_SECONDS, still fail.
        """
        if (
            str(err) != "SOC measurement jump"
            or self._soc_recovery is None
            or self._previous_soc is None
            or self._soc_recovery[1] <= self._previous_soc[1]
        ):
            return False
        now = dt_util.utcnow()
        if self._soc_rebase_since is None:
            self._soc_rebase_since = now
        if (now - self._soc_rebase_since).total_seconds() > SOC_REBASE_GRACE_SECONDS:
            return False
        self._invalidate("calculating", "soc_rebase_pending")
        waited = (now - self._soc_recovery[0]).total_seconds()
        self._schedule(max(1, 61 - waited))
        return True

    def _replan_wait(self, values):
        """Seconds before an input-only change may start another calculation.

        Measured from the previous start, so the setting is the shortest
        interval between calculations rather than a pause that only applies
        while the optimizer happens to sit in 'ready'. Gating on 'ready' left
        the busiest states ungated: a solve that ended in timeout or error, or
        one still running behind a retained plan, accepted every input change
        immediately. The gate needs a usable plan to fall back on, so it lifts
        as soon as no valid plan is retained.
        """
        if not self.data.get("valid") or self._calculation_started_at is None:
            return 0
        elapsed = (dt_util.utcnow() - self._calculation_started_at).total_seconds()
        return max(0, values.get("minimum_replan_seconds", 0) - elapsed)

    def _count_calculation(self, now):
        """Record one calculation start for the rate limit and diagnostics."""
        self._calculation_started_at = now
        self._calculations += 1
        self._calculation_starts.append(now)
        horizon = now - timedelta(hours=24)
        while self._calculation_starts and self._calculation_starts[0] < horizon:
            self._calculation_starts.popleft()

    def calculation_counts(self):
        """Calculation starts observed in the last hour and the last 24 hours."""
        now = dt_util.utcnow()
        hour = now - timedelta(hours=1)
        return {
            "last_calculation_started_at": self._calculation_started_at.isoformat()
            if self._calculation_started_at
            else None,
            "calculations_last_hour": sum(
                1 for start in self._calculation_starts if start >= hour
            ),
            "calculations_last_24h": len(self._calculation_starts),
            "calculations_since_load": self._calculations,
            "grid_outage_hold": self.grid_outage,
        }

    def _state_reader(self):
        """`hass` as far as source readers use it: only `states.get`."""
        device = self.ems_device
        return (
            device.hass_view() if device is not None and device.enabled else self.hass
        )

    def read_state(self, entity_id):
        """The state of a source entity: the EMS device's reading while that mode is on."""
        device = self.ems_device
        if device is not None and device.enabled:
            return device.read_state(entity_id)
        return self.hass.states.get(entity_id)

    @callback
    def async_ems_device_changed(self):
        """The device's readings or the mode changed: read the sources again."""
        device = self.ems_device
        if self._closed or device is None or not device.drives_sources():
            return
        self._source_changed(None)
        self.soc_estimator.tick()

    @callback
    def _source_changed(self, event):
        if self._closed or self.grid_outage:
            return
        try:
            _, states, _, values = self._inputs()
            content = self._content(states, values)
        except (InputError, KeyError, ValueError) as err:
            self._generation += 1
            self._fingerprint = None
            if isinstance(err, InputError) and self._input_deferred(err):
                return
            self._epoch += 1
            self._invalidate("invalid_input", str(err))
            self._schedule(0)
            return
        if content == self._fingerprint and self.data.get("status") != "invalid_input":
            if self.data.get("valid"):
                self._publish_current(self.data, states, values, dt_util.utcnow())
                self._next_boundary(values)
            return
        self._fingerprint = content
        self._generation += 1
        self._pending = True
        # Every solve uses its full time budget, so restarting on each input
        # change kept the optimizer permanently calculating and 'ready' lasted
        # milliseconds. The retained plan stays published until the limit ends.
        wait = self._replan_wait(values)
        if wait > 0:
            self._schedule(max(wait, values["debounce_seconds"]))
            return
        self._invalidate("calculating", "inputs_changed")
        self._schedule(values["debounce_seconds"])

    def _schedule(self, delay):
        """Run a recalculation after delay; an earlier request replaces a later one."""
        if self._closed:
            return
        if self._debounce is not None:
            if self._debounce.when() <= self.hass.loop.time() + delay:
                return
            self._debounce.cancel()
            self._debounce = None

        @callback
        def run():
            self._debounce = None
            if not self._closed:
                self.hass.async_create_task(self.async_recalculate())

        if delay == 0:
            run()
        else:
            self._debounce = self.hass.loop.call_later(delay, run)

    def _next_boundary(self, values):
        if self._boundary:
            self._boundary.cancel()
        now = dt_util.utcnow()
        # During an outage nothing is solved or re-read, so the refresh and input
        # deadlines stay in the past; honouring them would re-arm every 0.1 s.
        held = self.grid_outage
        delay = (
            max(0.1, (self._refresh_due - now).total_seconds())
            if self._refresh_due and self._runner is None and not held
            else 300
        )
        if self.data.get("valid") and self.data.get("valid_until"):
            delay = min(
                delay,
                max(
                    0.1,
                    (parse_timestamp(self.data["valid_until"]) - now).total_seconds(),
                ),
            )
        if self._inputs_valid_until is not None and not held:
            delay = min(
                delay, max(0.1, (self._inputs_valid_until - now).total_seconds())
            )
        for key in ("intervals", "outlook"):
            for row in self.data.get(key, []):
                end = parse_timestamp(row["end"])
                if end > now:
                    delay = min(delay, (end - now).total_seconds())
                    break
        source = SourceConfig.from_dict(self.configuration["sources"])
        freshness = (
            [values.get("soc_max_age_seconds", 600)] if source.battery_enabled else []
        )
        freshness.extend(
            item.get("max_age_seconds")
            for item in self.configuration.get("helpers", {}).values()
            if item.get("max_age_seconds")
        )
        if freshness:
            delay = min(delay, max(1, min(freshness) / 2))

        @callback
        def refresh():
            self._boundary = None
            if self.grid_outage:
                self._invalidate("calculating", "grid_outage")
                self._next_boundary(values)
                return
            now = dt_util.utcnow()
            if self._refresh_due and now >= self._refresh_due and self._runner is None:
                self._generation += 1
                self._invalidate("calculating", "interval_boundary")
                self._schedule(0)
                return
            try:
                _, states, now, current_values = self._inputs()
                if (
                    self.data.get("alert")
                    or self.data.get("reason")
                    in ("soc_rebase_pending", "ems_device_pending")
                ) and self._runner is None:
                    # Identical SOC reports refresh last_reported without emitting
                    # state_changed. A health tick must recover those inputs too.
                    self._generation += 1
                    self._fingerprint = None
                    self._invalidate("calculating", "inputs_recovered")
                    self._schedule(0)
                    return
                if self.data.get("valid"):
                    self._publish_current(self.data, states, current_values, now)
            except (InputError, KeyError, ValueError) as err:
                self._generation += 1
                self._fingerprint = None
                if isinstance(err, InputError) and self._input_deferred(err):
                    return
                self._epoch += 1
                self._invalidate("invalid_input", str(err))
            self._next_boundary(values)

        self._boundary = self.hass.loop.call_later(delay, refresh)

    def _publish_current(self, result, states, values, now):
        """Advance an existing plan and its clocks without invoking the solver."""
        rows = result.get("intervals", [])
        current = next(
            (
                i
                for i, row in enumerate(rows)
                if parse_timestamp(row["start"]) <= now < parse_timestamp(row["end"])
            ),
            None,
        )
        if current is None:
            self._invalidate("invalid_input", "no_current_interval")
            return
        retained = result.get("plan_retained", False)
        deadline = parse_timestamp(rows[-1]["end"])
        if not retained:
            deadline = min(
                parse_timestamp(result["valid_until"]),
                deadline,
            )
        if deadline <= now:
            self._invalidate("invalid_input", "expired_inputs")
            return
        policy = dict(result.get("dispatch_policy", {}))
        # A HOLD row with nothing for the carried PV-follow commitment to follow, or
        # with too little PV for a CURTAIL run to go on, is not a new mode: the
        # commitment and its clock stay as they are, and a HOLD run that follows such a
        # row starts its clock after it.
        bridges = policy.get("carried_idle_starts", ())
        mode_start = mode_run_start(rows, current, bridges)
        exception = policy.get("safety_exception")
        if exception and now >= parse_timestamp(exception["deadline"]):
            policy["safety_exception"] = None
        if rows[current].get("night_balance"):
            # A forced interval is not the plan's choice: nothing to carry past the
            # window or the switch.
            self._battery_commitment = None
            self._dispatch_store.async_delay_save(lambda: self._battery_commitment, 1)
        else:
            self._commit_battery_direction(
                {
                    **result,
                    "dispatch_policy": policy,
                    "intervals": rows[mode_start:],
                    "generated_at": rows[mode_start]["start"],
                },
                carried_idle=rows[current]["start"] in bridges,
            )
        export_start = current
        if min(rows[current]["discharge_kwh"], rows[current]["grid_export_kwh"]) > 1e-6:
            while (
                export_start
                and min(
                    rows[export_start - 1]["discharge_kwh"],
                    rows[export_start - 1]["grid_export_kwh"],
                )
                > 1e-6
            ):
                export_start -= 1
        self._commit_current_export(
            {
                **result,
                "intervals": rows[export_start:],
                "generated_at": rows[export_start]["start"],
            }
        )
        grid_charge_start = current
        if rows[current].get("dispatch_mode") == "CHARGE_GRID":
            while (
                grid_charge_start
                and rows[grid_charge_start - 1].get("dispatch_mode") == "CHARGE_GRID"
            ):
                grid_charge_start -= 1
        self._commit_current_grid_charge(
            {
                **result,
                "intervals": rows[grid_charge_start:],
                "generated_at": rows[grid_charge_start]["start"],
            }
        )
        outlook = [
            row
            for row in result.get("outlook", [])
            if parse_timestamp(row["end"]) > now
        ]
        guidance = bool(
            outlook
            and parse_timestamp(outlook[0]["start"]) <= now
            and outlook[0]["level"] is not None
        )
        quality = dict(result.get("quality", {}))
        quality["warnings"] = [
            warning
            for warning in quality.get("warnings", [])
            if warning != "current_guidance_unavailable"
        ] + ([] if guidance else ["current_guidance_unavailable"])
        current_result = {
            **result,
            "valid": True,
            "plan_retained": retained,
            "alert": result.get("alert"),
            "intervals": rows[current:],
            "outlook": outlook,
            "guidance_valid": guidance,
            "quality": quality,
            "valid_until": deadline.isoformat(),
            "inputs_valid_until": (
                self._inputs_valid_until.isoformat()
                if self._inputs_valid_until
                else None
            )
            if states is not None
            else result.get("inputs_valid_until"),
            "dispatch_policy": policy,
            "measurements": result.get("measurements", {})
            if retained
            else measurement_diagnostics(self.configuration, states, now),
        }
        if not retained:
            self.last_successful_plan_at = result["generated_at"]
        self._record_pv_forecast(result, now)
        self._anchor_windows({**current_result, "generated_at": now.isoformat()})
        self.async_set_updated_data(current_result)

    def _invalidate(self, status, reason):
        """Report a refresh problem and keep advancing the last covered plan."""
        now = dt_util.utcnow()
        alert = self.data.get("alert")
        if status != "calculating" and (
            not alert or (alert["status"], alert["reason"]) != (status, reason)
        ):
            alert = {
                "code": "soc_measurement_jump"
                if reason == "SOC measurement jump"
                else status,
                "status": status,
                "reason": reason,
                "since": now.isoformat(),
            }
        covered = any(
            parse_timestamp(row["start"]) <= now < parse_timestamp(row["end"])
            for row in self.data.get("intervals", [])
        )
        if covered:
            self._publish_current(
                {
                    **self.data,
                    "status": status,
                    "reason": reason,
                    "alert": alert,
                    "plan_retained": True,
                    "refreshing": status == "calculating",
                    "expired_previous_generated_at": None,
                },
                None,
                None,
                now,
            )
            self._next_boundary(self.configuration["settings"])
            return
        if self.data.get("valid"):
            self.previous_plan = {**deepcopy(self.data), "expired": True}
        self.async_set_updated_data(
            {
                "status": status,
                "valid": False,
                "refreshing": False,
                "plan_retained": False,
                "alert": alert,
                "reason": reason,
                "expired_previous_generated_at": self.previous_plan.get("generated_at")
                if self.previous_plan
                else None,
            }
        )

    def _anchor_windows(self, result):
        now = parse_timestamp(result["generated_at"])
        updated = {}
        for key, windows in result["windows"].items():
            active = next(
                (
                    window
                    for window in windows
                    if parse_timestamp(window["start"])
                    <= now
                    < parse_timestamp(window["end"])
                ),
                None,
            )
            if active:
                previous = self._anchors.get(key)
                start = (
                    previous["start"]
                    if previous and parse_timestamp(previous["end"]) >= now
                    else active["start"]
                )
                active["start"] = start
                active["start_basis"] = "first_observed"
                updated[key] = {"start": start, "end": active["end"]}
        self._anchors = updated
        self._store.async_delay_save(lambda: self._anchors, 1)

    def _clear_strategy_change(self) -> None:
        """Consume the one-shot release exactly once, after it produced a plan."""
        config = merged_configuration(self.entry)
        if not config.get("strategy_changed_at"):
            return
        config["strategy_changed_at"] = None
        self.configuration["strategy_changed_at"] = None
        self.hass.config_entries.async_update_entry(
            self.entry, options={**self.entry.options, "configuration": config}
        )

    @property
    def grid_outage(self) -> bool:
        """The grid is out (the controller's watch, which survives a restart)."""
        controller = self.controller
        return controller is not None and controller.state.grid.active

    @callback
    def async_grid_changed(self, outage: bool) -> None:
        """No plan is calculated while the grid is out; calculate at once when it is back.

        The retained plan keeps advancing meanwhile. An outage discards a solve that is
        still running (new epoch); the end starts over from fresh inputs: new generation,
        no fingerprint, an immediate solve.
        """
        if self._closed:
            return
        if self._debounce is not None:
            self._debounce.cancel()
            self._debounce = None
        self._pending = False
        self._generation += 1
        self._fingerprint = None
        if outage:
            self._epoch += 1
            self._invalidate("calculating", "grid_outage")
            return
        self._invalidate("calculating", "grid_restored")
        self._schedule(0)

    async def async_recalculate(self) -> None:
        """Snapshot on the event loop, calculate off-loop, and publish one generation."""
        if self._closed:
            return
        if self._runner is not None:
            self._pending = True
            return
        if self._boundary:
            self._boundary.cancel()
            self._boundary = None
        self._runner = asyncio.current_task()
        cancelled = False
        try:
            while not self._closed:
                if self.grid_outage:
                    self._pending = False
                    self._invalidate("calculating", "grid_outage")
                    break
                self._pending = False
                generation = self._generation
                epoch = self._epoch
                values = self.configuration["settings"]
                now = dt_util.utcnow()
                self._count_calculation(now)
                seconds = values.get("refresh_minutes", 15) * 60
                self._refresh_due = now + timedelta(
                    seconds=seconds - now.timestamp() % seconds
                )
                try:
                    config, states, now, values = self._inputs()
                    seconds = values["refresh_minutes"] * 60
                    self._refresh_due = now + timedelta(
                        seconds=seconds - now.timestamp() % seconds
                    )
                    self._fingerprint = self._content(states, values)
                    self._invalidate("calculating", "calculating")
                    history, _ = await async_history(self.hass, config, states, now)
                    if self._closed:
                        return
                    self._worker = self.hass.async_add_executor_job(
                        partial(
                            compute,
                            deepcopy(config),
                            states,
                            now,
                            snapshot_dir=self.hass.config.path(SNAPSHOT_DIRNAME),
                            atlas_solve_builder=(
                                self.atlas.solve_builder
                                if self.atlas and self.atlas.sink
                                else None
                            ),
                            previous_soc=self._previous_soc,
                            battery_commitment=deepcopy(self._battery_commitment),
                            export_commitment=deepcopy(self._export_commitment),
                            grid_charge_commitment=deepcopy(
                                self._grid_charge_commitment
                            ),
                            balance_state=deepcopy(self._balance),
                            **history,
                        )
                    )
                    try:
                        result = await asyncio.wait_for(
                            asyncio.shield(self._worker),
                            timeout=values["total_time_limit_s"] + 1,
                        )
                    except TimeoutError:
                        self._invalidate("timeout", "worker_deadline")
                        # Executor threads cannot be cancelled; retain ownership until completion.
                        await asyncio.shield(self._worker)
                        raise SolveError("timeout") from None
                    finally:
                        self._worker = None
                    if self._closed:
                        return
                    # `atlas_solve_payload` is beside the result, never a published
                    # entity attribute (ADR-0019 §6): pop it before the result can
                    # reach `_publish_current`/`self.data`, whether or not this
                    # generation ends up published.
                    atlas_payload_present = "atlas_solve_payload" in result
                    atlas_payload = (
                        result.pop("atlas_solve_payload")
                        if atlas_payload_present
                        else None
                    )
                    # A result superseded only by newer inputs is still fresher
                    # than the retained plan. Publishing it before recalculating
                    # guarantees progress: at 8 kW the SOC crosses the trigger
                    # every few minutes, faster than one calculation, and
                    # discarding every superseded result let the retained plan
                    # expire. Configuration, registry and invalid-input changes
                    # bump the epoch and still discard.
                    current = generation == self._generation
                    if current or epoch == self._epoch:
                        # Only the actual publish path may feed the sink or count
                        # a skip: a solve discarded here (superseded epoch) was
                        # never published, so Atlas must not receive it either.
                        if self.atlas is not None and atlas_payload_present:
                            self.atlas.add_solve(atlas_payload)
                        self._previous_soc = result["quality"].pop(
                            "soc_observation", None
                        )
                        _, current_states, published_at, current_values = self._inputs()
                        self._publish_current(
                            result, current_states, current_values, published_at
                        )
                        self._published_at = published_at
                        if (
                            current
                            and result.get("strategy_released")
                            and self.data.get("valid")
                        ):
                            self._clear_strategy_change()
                except InputError as err:
                    if not self._closed and generation == self._generation:
                        if self._input_deferred(err):
                            break
                        if self.atlas is not None:
                            self.atlas.skip_solve()
                        self._invalidate("invalid_input", str(err))
                except SolveError as err:
                    if not self._closed and generation == self._generation:
                        if self.atlas is not None:
                            self.atlas.skip_solve()
                        # The reason alone ("solver_failure") hides which
                        # validation failed; keep the detail for diagnosis.
                        _LOGGER.warning("Advisory calculation failed: %s", err)
                        self._invalidate(
                            err.reason
                            if err.reason in ("timeout", "infeasible")
                            else "error",
                            err.reason,
                        )
                except Exception as err:
                    if not self._closed and generation == self._generation:
                        _LOGGER.exception("Advisory calculation failed")
                        self._invalidate("error", type(err).__name__)
                if not self._pending and generation == self._generation:
                    break
                wait = self._replan_wait(values) if epoch == self._epoch else 0
                if wait > 0:
                    self._schedule(wait)
                    break
        except asyncio.CancelledError:
            cancelled = True
            if self._boundary:
                self._boundary.cancel()
                self._boundary = None
            raise
        finally:
            self._runner = None
            if not self._closed and not cancelled:
                self._next_boundary(self.configuration["settings"])

    def _commit_battery_direction(self, result, carried_idle=False):
        rows = result.get("intervals", [])
        policy = result.get("dispatch_policy", {})
        mode = rows[0].get("dispatch_mode") if rows else None
        if mode is None or not policy.get("enabled"):
            self._battery_commitment = None
        elif policy.get("safety_exception") or carried_idle:
            return
        elif (
            mode == "HOLD"
            and self._battery_commitment
            and dwell_group(self._battery_commitment["mode"]) == "PV_FOLLOW"
            and rows[0].get("start") in policy.get("released_hold_starts", ())
        ):
            # A HOLD released from the commitment's depleted pack is not a mode of its
            # own: the commitment and its clock stay, and the next plan starts from the
            # release (its HOLD goes on, or goes back to the commitment).
            self._battery_commitment = {**self._battery_commitment, "released": True}
        elif self._battery_commitment and dwell_group(
            self._battery_commitment["mode"]
        ) == dwell_group(mode):
            # CHARGE_PV <-> SELF_CONSUME keeps the inverter state and its clock.
            kept = {
                key: value
                for key, value in self._battery_commitment.items()
                if key != "released"
            } | {"mode": mode}
            minutes = policy.get("minimum_mode_minutes")
            if (
                self._battery_commitment.get("released")
                and minutes
                and parse_timestamp(result["generated_at"])
                >= parse_timestamp(kept["since"]) + timedelta(minutes=minutes)
            ):
                # The released HOLD went on past the commitment's deadline: what it goes
                # back to is a PV-follow run of its own, from here.
                kept["since"] = result["generated_at"]
            self._battery_commitment = kept
        elif not self._battery_commitment or self._battery_commitment["mode"] != mode:
            previous = self._battery_commitment
            self._battery_commitment = {"mode": mode, "since": result["generated_at"]}
            if previous and previous["mode"] in ("charge", "discharge"):
                self._battery_commitment["legacy_direction"] = previous
            elif previous and previous.get("legacy_direction"):
                self._battery_commitment["legacy_direction"] = previous[
                    "legacy_direction"
                ]
        self._dispatch_store.async_delay_save(lambda: self._battery_commitment, 1)

    def _commit_current_export(self, result):
        now = parse_timestamp(result["generated_at"])
        until = now
        for row in result.get("intervals", []):
            if (
                parse_timestamp(row["start"]) != until
                or min(row.get("discharge_kwh", 0), row.get("grid_export_kwh", 0))
                <= 1e-6
            ):
                break
            until = parse_timestamp(row["end"])
        self._export_commitment = restore_export_commitment(
            {"generated_at": now.isoformat(), "until": until.isoformat()}, now
        )
        self._export_store.async_delay_save(lambda: self._export_commitment, 1)

    def _commit_current_grid_charge(self, result):
        now = parse_timestamp(result["generated_at"])
        until = now
        for row in result.get("intervals", []):
            if (
                parse_timestamp(row["start"]) != until
                or row.get("dispatch_mode") != "CHARGE_GRID"
            ):
                break
            until = parse_timestamp(row["end"])
        self._grid_charge_commitment = restore_grid_charge_commitment(
            {"generated_at": now.isoformat(), "until": until.isoformat()}, now
        )
        self._grid_charge_store.async_delay_save(
            lambda: self._grid_charge_commitment, 1
        )

    async def async_stop(self):
        """Detach listeners and prevent late worker results from owning entities."""
        self._closed = True
        self._generation += 1
        for handle in (self._debounce, self._boundary):
            if handle:
                handle.cancel()
        self._debounce = self._boundary = None
        for unsubscribe in (
            self._source_unsub,
            self._registry_unsub,
            self._balance_unsub,
        ):
            if unsubscribe:
                unsubscribe()
        self._source_unsub = self._registry_unsub = self._balance_unsub = None
        if self._worker is not None:
            try:
                await asyncio.shield(self._worker)
            except Exception:
                _LOGGER.debug(
                    "Discarded failed advisory worker during unload", exc_info=True
                )
        # An unloaded or disabled entry waits for no balance.
        ir.async_delete_issue(
            self.hass,
            DOMAIN,
            BALANCE_DIRECTION_ISSUE.format(entry_id=self.entry.entry_id),
        )
        await self._store.async_save(self._anchors)
        await self._dispatch_store.async_save(self._battery_commitment)
        await self._export_store.async_save(self._export_commitment)
        await self._grid_charge_store.async_save(self._grid_charge_commitment)
        if self._balance is not None and self._balance_persist:
            await self._balance_store.async_save(self._balance)
        if self._top_latch_changed:
            await self._top_store.async_save(latch_to_store(self._top_latch))
        await self._calibration_store.async_save(self._calibration)
        await self.soc_estimator.async_stop()
