"""Immutable source assembly and bounded advisory computation."""

import logging
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from itertools import pairwise
from time import perf_counter
from zoneinfo import ZoneInfo

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigEntryState

from .balance_tracker import balance_settings, empty_state, soc_percent
from .balance_tracker import status as balance_status
from .calibration import forecast_hours
from .config_models import (
    NumericSetting,
    PriceSource,
    SolarForecastBinding,
    SourceConfig,
    resolve_numeric,
)
from .daily_export import (
    DAILY_EXPORT_MEASUREMENTS,
    daily_export_active,
    daily_export_observations,
)
from .engine import night_balance
from .engine.autonomy import autonomy_targets, autonomy_weight, backup_floor_kwh
from .engine.balance import candidate_windows, lift_slots, miss_cost, pin_balance
from .engine.charge_price import price_allows_grid_charge
from .engine.consumption import (
    analyze_consumption,
    analyze_flexible_loads,
    machine_snapshot,
    merge_windows,
    serialize_opportunity,
)
from .engine.daily_energy import daily_export_rows
from .engine.dispatch_policy import MODES, dwell_group, safety_exception
from .engine.hold_exposure import HOLD_FORECAST_MISS
from .engine.models import (
    Battery,
    CompassSettings,
    ForecastSettings,
    InputError,
    Problem,
    SiteLimits,
    Slot,
    SolveError,
)
from .engine.normalize import finite, validate_problem
from .engine.optimize import solve, solve_released
from .engine.peak_reserve import (
    export_reserve_targets,
    export_reserve_weight,
    peak_reserve_targets,
    peak_reserve_weight,
)
from .engine.strategy import resolve_flags, strategy_weights
from .settings import (
    NIGHT_OFF_AT,
    native_notifications_active,
    night_window,
    validate_configuration,
)
from .settlement import resolve_settlement
from .snapshot_dump import dump_snapshot
from .soc_estimator_config import ESTIMATE_KEY, balance_lead_minutes
from .sources.battery import SocSettings, validate_soc
from .sources.bindings import (
    field,
    merge_continuations,
    parse_intervals,
    parse_timestamp,
    resolve_binding,
)
from .sources.history import load_for_slots_with_quality
from .sources.prices import price_for_slots
from .sources.pv import sum_pv_arrays
from .sources.solar_forecast import solar_forecast_intervals
from .sources.tariffs import (
    BAND_DISTRIBUTION_KEYS,
    BAND_RATE_KEYS,
    band_rows,
    tariff_bands,
)
from .sources.throughput import resolve_daily_throughput

_LOGGER = logging.getLogger(__name__)
_AUTONOMY_HORIZON_HOURS = 48
_BUY_ZONES_MESSAGE = {
    1: (
        "tariff schedule needs positive buy rates: "
        "set Buy rate and Off-peak buy rate in Tariffs → Values"
    ),
    2: (
        "tariff schedule needs positive buy rates: "
        "set Buy rate and Off-peak buy rate in Tariffs → Values"
    ),
    3: (
        "tariff schedule needs positive buy rates: "
        "set Buy rate, Mid-peak buy rate and Off-peak buy rate in Tariffs → Values"
    ),
}
_DISTRIBUTION_ZONES_MESSAGE = {
    2: (
        "distribution with two zones needs both rates or neither: "
        "set Distribution rate and Off-peak distribution rate in Tariffs → Values"
    ),
    3: (
        "distribution with three zones needs all three rates or none: "
        "set Distribution rate, Mid-peak distribution rate and "
        "Off-peak distribution rate in Tariffs → Values"
    ),
}


def effective_settings(
    config: dict, states: dict, now: datetime, *, sources: bool = True
) -> dict:
    """Validated settings with the active strategy's bundle applied.

    The only dict any runtime caller may consult for a strategy-owned flag.
    `async_history` (reads only `lookback_days`) and the flow modules' own
    raw-draft validation calls are deliberately exempt: they must validate
    what the user actually typed, not a bundle-resolved view of it.
    """
    values = validate_configuration(config, states, now, sources=sources)
    return {
        **values,
        **resolve_flags(
            values["strategy"],
            values,
            tuple(config.get("explicit_strategy_fields", ())),
        ),
    }


def restore_commitment(raw, now):
    """Discard malformed or future clocks without donating legacy direction age."""
    if not isinstance(raw, dict) or raw.get("mode") not in (
        *MODES,
        "charge",
        "discharge",
    ):
        return None
    try:
        since = parse_timestamp(raw.get("since"))
    except InputError:
        return None
    if since > now:
        return None
    result = {"mode": raw["mode"], "since": since.isoformat()}
    # A HOLD released from this PV-follow commitment's depleted pack is under way.
    if raw.get("released") is True and dwell_group(raw["mode"]) == "PV_FOLLOW":
        result["released"] = True
    legacy = raw.get("legacy_direction")
    if isinstance(legacy, dict) and legacy.get("mode") in ("charge", "discharge"):
        restored = restore_commitment(legacy, now)
        if restored:
            result["legacy_direction"] = {
                key: restored[key] for key in ("mode", "since")
            }
    return result


def restore_export_commitment(raw, now):
    """Only a bounded, current published export period proves continuity."""
    if not isinstance(raw, dict):
        return None
    try:
        generated = parse_timestamp(raw.get("generated_at"))
        until = parse_timestamp(raw.get("until"))
    except InputError, OverflowError, ValueError:
        return None
    if not generated <= now < until or not timedelta(
        0
    ) < until - generated <= timedelta(hours=48):
        return None
    return {"generated_at": generated.isoformat(), "until": until.isoformat()}


def restore_grid_charge_commitment(raw, now):
    """Only a bounded, current published grid-charge period proves continuity."""
    if not isinstance(raw, dict):
        return None
    try:
        generated = parse_timestamp(raw.get("generated_at"))
        until = parse_timestamp(raw.get("until"))
    except InputError, OverflowError, ValueError:
        return None
    if not generated <= now < until or not timedelta(
        0
    ) < until - generated <= timedelta(hours=48):
        return None
    return {"generated_at": generated.isoformat(), "until": until.isoformat()}


def _coverage(rows, start):
    cursor = start
    for row in rows:
        if row.end <= cursor:
            continue
        if row.start > cursor:
            break
        cursor = max(cursor, row.end)
    if cursor <= start:
        raise InputError("source has no current interval coverage")
    return cursor


def available_forecasts(source, states):
    """Omit unpublished continuations without making any independent source optional."""
    missing = set()

    def select(bindings, report=True):
        available = []
        for binding in bindings:
            entity = binding.entity
            state = states.get(entity.entity_id)
            raw = (
                None
                if state is None
                else state.get("attributes", {}).get(entity.attribute)
                if entity.attribute
                else state.get("state")
            )
            if (
                state is None
                or state.get("state") in (None, "unknown", "unavailable")
                or raw is None
                or isinstance(raw, (list, tuple, dict))
                and not raw
            ):
                if report:
                    missing.add(entity.entity_id)
            else:
                available.append(binding)
        return tuple(available)

    return replace(
        source,
        buy=replace(source.buy, forecast=select(source.buy.forecast)),
        sell=replace(source.sell, forecast=select(source.sell.forecast)),
        pv=replace(
            source.pv,
            arrays=tuple(select(group) for group in source.pv.arrays),
            # Optional input: balance_pessimistic_pv_unavailable covers it.
            pessimistic=select(source.pv.pessimistic, report=False),
        ),
    ), sorted(missing)


def _soc_value(states, binding, unit):
    raw = resolve_binding(states, binding)
    actual = states[binding.entity_id].get("attributes", {}).get("unit_of_measurement")
    if binding.attribute is None and actual and actual != unit:
        raise InputError("SOC source unit mismatch")
    return finite(raw, "SOC")


def _soc_timestamp(
    config: dict, states: dict, binding, *, prefix: str = ""
) -> datetime:
    options = config["soc_options"]
    path = options[prefix + "timestamp_path"]
    policy = options.get(prefix + "timestamp_policy", "auto")
    state = states[binding.entity_id]
    if policy == "auto" and path in ("last_updated", "last_reported"):
        path = "last_reported" if "last_reported" in state else "last_updated"
    return parse_timestamp(field(state, path), config["timezone"])


def _soc(config, source, values, states, now, previous_soc=None):
    options = config["soc_options"]
    settings = SocSettings(
        values["capacity_kwh"],
        max(values["charge_kw"], values["discharge_kw"], 0.000001),
        values["soc_max_age_seconds"],
        values["soc_disagreement_percent"] / 100,
        values["soc_jump_percent"] / 100,
    )
    if source.soc_mode == "counter_estimator":
        estimate = states.get(ESTIMATE_KEY)
        if estimate is None:
            raise InputError(f"missing or unavailable source: {ESTIMATE_KEY}")
        stamp = estimate["reported_at"]
        prior = previous_soc if previous_soc and stamp != previous_soc[0] else None
        energy = validate_soc(
            estimate["fraction"], "fraction", stamp, now, settings, previous=prior
        )
        return energy, (stamp, energy)
    binding = source.soc
    stamp = _soc_timestamp(config, states, binding)
    bms = None
    if source.bms_soc:
        bms_stamp = _soc_timestamp(config, states, source.bms_soc, prefix="bms_")
        bms = validate_soc(
            _soc_value(states, source.bms_soc, options["bms_unit"])
            * options.get("bms_sign", 1),
            options["bms_unit"],
            bms_stamp,
            now,
            replace(settings, max_age_seconds=values["bms_max_age_seconds"]),
        )
    prior = previous_soc if previous_soc and stamp != previous_soc[0] else None
    energy = validate_soc(
        _soc_value(states, binding, options["unit"]) * options.get("sign", 1),
        options["unit"],
        stamp,
        now,
        settings,
        previous=prior,
        bms_kwh=bms,
    )
    return energy, (stamp, energy)


def freshness_deadline(config, states, values, now):
    """Return the first required input deadline, independent of plan lifetime.

    The optional pessimistic PV source is not required: once it is stale the
    balance windows fall back to the median series at the next refresh.
    """
    source, _ = available_forecasts(SourceConfig.from_dict(config["sources"]), states)
    deadlines = []
    _, _, export_deadline = daily_export_observations(config, states, values, now)
    if export_deadline:
        deadlines.append(export_deadline)
    bindings = [
        *source.buy.forecast,
        *source.sell.forecast,
        *(binding for group in source.pv.arrays for binding in group),
    ]
    if source.load.forecast:
        bindings.append(source.load.forecast)
    for binding in bindings:
        if binding.max_age_seconds is not None:
            stamp = parse_timestamp(states[binding.entity.entity_id]["last_updated"])
            deadlines.append(stamp + timedelta(seconds=binding.max_age_seconds))
            if binding.published_path:
                published = parse_timestamp(
                    field(states[binding.entity.entity_id], binding.published_path),
                    binding.source_timezone,
                )
                deadlines.append(published + timedelta(seconds=binding.max_age_seconds))
    for selected in config.get("helpers", {}).values():
        setting = NumericSetting.from_dict(selected)
        if setting.entity and setting.max_age_seconds is not None:
            stamp = parse_timestamp(states[setting.entity.entity_id]["last_updated"])
            deadlines.append(stamp + timedelta(seconds=setting.max_age_seconds))
    if source.battery_enabled:
        if source.soc_mode == "counter_estimator" and ESTIMATE_KEY in states:
            deadlines.append(
                states[ESTIMATE_KEY]["reported_at"]
                + timedelta(seconds=values["soc_max_age_seconds"])
            )
        for binding, prefix, setting in (
            (source.soc, "", "soc_max_age_seconds"),
            (source.bms_soc, "bms_", "bms_max_age_seconds"),
        ):
            if binding:
                stamp = _soc_timestamp(config, states, binding, prefix=prefix)
                deadlines.append(stamp + timedelta(seconds=values[setting]))
        if values["daily_cycles"]:
            selected = NumericSetting.from_dict(
                config["measurements"]["throughput_today"]
            )
            if selected.max_age_seconds is not None:
                deadlines.append(
                    parse_timestamp(states[selected.entity.entity_id]["last_updated"])
                    + timedelta(seconds=selected.max_age_seconds)
                )
    return min(deadlines, default=None)


def measurement_diagnostics(config, states, now):
    """Describe diagnostic measurements and counters used by active constraints."""
    result = {}
    values = effective_settings(config, states, now, sources=False)
    for name, selected in config.get("measurements", {}).items():
        item = {
            "usage": "diagnostic_only",
            "value": None,
            "unit": selected.get("unit", ""),
        }
        if (
            name == "throughput_today"
            and config["sources"]["battery_enabled"]
            and config["settings"]["daily_cycles"]
        ):
            item["usage"] = "daily_throughput_constraint"
        if name in DAILY_EXPORT_MEASUREMENTS and daily_export_active(values):
            item["usage"] = "daily_export_constraint"
            try:
                observed = daily_export_observations(config, states, values, now)
                item.update(
                    value=observed[DAILY_EXPORT_MEASUREMENTS.index(name)],
                    status="available",
                )
            except InputError:
                item["status"] = "unavailable"
            result[name] = item
            continue
        if selected.get("_missing_registry"):
            item["status"] = "unavailable"
        elif selected.get("statistic_id"):
            item["status"] = "external_statistic_not_queried"
        else:
            try:
                item["value"] = resolve_numeric(
                    NumericSetting.from_dict(selected), states, now
                )
                item["status"] = "available"
            except InputError:
                item["status"] = "unavailable"
        result[name] = item
    return result


def _load_quality(source_mode, result):
    coverage = result.coverage
    duration = sum((row.end - row.start).total_seconds() for row in coverage)
    history = sum(
        (row.end - row.start).total_seconds()
        for row in coverage
        if row.method == "history"
    )
    fallback = sum(
        (row.end - row.start).total_seconds()
        for row in coverage
        if row.method == "fallback"
    )
    if source_mode == "recorder":
        method = (
            "history_with_fallback"
            if history and fallback
            else "fallback"
            if fallback
            else "history"
        )
        insufficient = fallback / 3600
    else:
        method = source_mode
        insufficient = None
    return {
        "source_mode": source_mode,
        "method": method,
        "coverage_hours": duration / 3600,
        "history_coverage_hours": history / 3600,
        "fallback_coverage_hours": fallback / 3600,
        "fallback_fraction": fallback / duration if duration else 0,
        "insufficient_history_hours": insufficient,
        "coverage": [
            {
                "start": row.start.isoformat(),
                "end": row.end.isoformat(),
                "method": row.method,
                "samples_available": row.samples_available,
                "samples_required": row.samples_required,
            }
            for row in coverage
        ],
    }


def _vat_factor(values, name):
    return 1 + values["vat_percent"] / 100 if values[f"{name}_apply_vat"] else 1


def _buy_zones(price):
    """Tariff whose bands carry the buy price: the schedule source or the distribution tariff."""
    return price.schedule if price.mode == "schedule" else price.distribution_schedule


def _buy_composition(price, values, config, states, now, intervals, source_prices):
    """Per slot: the invoice buy price, the part the deposit can pay, and whether a split is known.

    `source_prices` is what the buy source gives. Distribution is added on top in
    `added` mode and already inside it in `included` mode (ADR-0001 §1).
    """
    vat = _vat_factor(values, "buy")
    peak = values["buy_distribution_rate"] * vat
    zones = _buy_zones(price)
    if zones is None or zones.tariff == "g11":
        distribution = (peak,) * len(intervals)
    else:
        bands = tariff_bands(zones.tariff)
        keys = [BAND_DISTRIBUTION_KEYS[band] for band in bands]
        unset = [values[key] == 0 for key in keys]
        if any(unset) and not all(unset):
            raise InputError(_DISTRIBUTION_ZONES_MESSAGE[len(bands)])
        distribution = price_for_slots(
            PriceSource("schedule", schedule=zones),
            states,
            now,
            intervals,
            config["currency"],
            timezone=config["timezone"],
            schedule_rates={band: values[key] * vat for band, key in zip(bands, keys)},
        )
    if values["buy_distribution_mode"] == "added":
        buy = tuple(source + part for source, part in zip(source_prices, distribution))
    else:
        buy = tuple(source_prices)
    energy = tuple(
        min(max(total - part, 0.0), max(total, 0.0))
        for total, part in zip(buy, distribution)
    )
    return buy, energy, any(part > 0 for part in distribution)


# How long after nightly balancing goes off a pack above the ceiling stays valid.
_DRAIN_BACK = timedelta(hours=36)


def build_problem(
    config: dict,
    states: dict,
    now: datetime,
    *,
    statistics=(),
    power_samples=(),
    previous_soc=None,
    battery_commitment=None,
    export_commitment=None,
    grid_charge_commitment=None,
    balance_state=None,
    solar_forecasts=None,
):
    """Preserve native boundaries and stop at actual contiguous source coverage."""
    values = effective_settings(config, states, now)
    pv_today, export_today, _ = daily_export_observations(config, states, values, now)
    configured = SourceConfig.from_dict(config["sources"])
    configured_pessimistic = bool(configured.pv.pessimistic)
    source, missing = available_forecasts(configured, states)
    requested_end = now + timedelta(hours=values["horizon_hours"])
    groups = []
    for price in (source.buy, source.sell):
        if price.mode == "forecast":
            groups.append(
                merge_continuations(
                    tuple(
                        parse_intervals(states, binding, now)
                        for binding in price.forecast
                    )
                )
            )
    pv_groups = tuple(
        merge_continuations(
            tuple(parse_intervals(states, binding, now) for binding in group)
        )
        for group in source.pv.arrays
    )
    for binding in source.pv.solar_forecasts:
        if solar_forecasts is None or binding.config_entry_id not in solar_forecasts:
            raise InputError(f"Energy solar forecast missing: {binding.domain}")
        pv_groups += (
            solar_forecast_intervals(
                solar_forecasts[binding.config_entry_id], now, config["timezone"]
            ),
        )
    groups.extend(pv_groups)
    load_forecast_group = None
    if source.load.mode == "forecast":
        load_forecast_group = merge_continuations(
            (parse_intervals(states, source.load.forecast, now),)
        )
        groups.append(load_forecast_group)
    end = min([requested_end, *(_coverage(rows, now) for rows in groups)])
    boundaries = {now, end}
    cursor = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while cursor < end:
        boundaries.add(cursor)
        cursor += timedelta(hours=1)
    boundaries.update(
        edge
        for rows in groups
        for row in rows
        for edge in (row.start, row.end)
        if now < edge < end
    )
    zones = _buy_zones(source.buy)
    if zones is not None:
        boundaries.update(
            row.start
            for row in band_rows(zones, now, end, config["timezone"])
            if now < row.start < end
        )
    edges = sorted(boundaries)
    intervals = tuple(pairwise(edges))
    if len(intervals) > 384:
        raise InputError(
            "more than 384 native intervals; reduce horizon without coarsening settlements"
        )
    tariffs = []
    for name, price in (("buy", source.buy), ("sell", source.sell)):
        factor = values[f"{name}_multiplier"] * _vat_factor(values, name)
        addition = values[f"{name}_addition"]
        schedule_rates = None
        if price.mode == "fixed":
            price = replace(
                price,
                fixed=NumericSetting(
                    fixed=values[f"{name}_rate"] * factor + addition,
                    unit=f"{config['currency']}/kWh",
                ),
            )
        elif price.mode == "schedule":
            bands = tariff_bands(price.schedule.tariff)
            rates = {band: values[BAND_RATE_KEYS[band]] for band in bands}
            if any(rate <= 0 for rate in rates.values()):
                raise InputError(_BUY_ZONES_MESSAGE[len(bands)])
            schedule_rates = {
                band: rate * factor + addition for band, rate in rates.items()
            }
        elif price.mode == "forecast":
            price = replace(
                price,
                multiplier=NumericSetting(fixed=factor),
                addition_per_kwh=NumericSetting(fixed=addition),
            )
        tariffs.append(
            price_for_slots(
                price,
                states,
                now,
                intervals,
                config["currency"],
                timezone=config["timezone"],
                schedule_rates=schedule_rates,
            )
        )
    buy_prices, energy_part, split_known = _buy_composition(
        source.buy, values, config, states, now, intervals, tariffs[0]
    )
    if any(row.value < 0 for rows in pv_groups for row in rows):
        raise InputError("PV energy must be nonnegative")
    pv = (
        tuple(row.value for row in sum_pv_arrays(pv_groups, intervals))
        if source.pv.enabled
        else (0.0,) * len(intervals)
    )
    load_source = replace(
        source.load, power_max_gap_minutes=values["power_max_gap_minutes"]
    )
    if load_source.mode == "daily_estimate":
        load_source = replace(
            load_source, daily_estimate=NumericSetting(fixed=values["daily_load_kwh"])
        )
    forecast = ForecastSettings(
        values["lookback_days"],
        values["group_weekends"],
        values["minimum_samples"],
        values["allow_fallback"],
        float(values["forecast_half_life_days"]),
    )
    load_result = load_for_slots_with_quality(
        load_source,
        states,
        now,
        intervals,
        config["timezone"],
        forecast,
        statistics=statistics,
        power_samples=power_samples,
        fallback_daily_kwh=values["fallback_daily_kwh"]
        if values["allow_fallback"]
        else None,
    )
    loads = load_result.values
    slots = tuple(
        Slot(
            start,
            finish,
            buy_prices[index],
            tariffs[1][index],
            pv[index],
            loads[index],
            energy_part[index],
        )
        for index, (start, finish) in enumerate(intervals)
    )
    settlement = resolve_settlement(values, split_known=split_known)
    battery = None
    soc_observation = None
    budgets = ()
    if source.battery_enabled:
        energy, soc_observation = _soc(
            config, source, values, states, now, previous_soc
        )
        battery = Battery(
            values["capacity_kwh"],
            values["operating_floor"] / 100,
            values["soc_ceiling"] / 100,
            energy,
            values["charge_kw"],
            values["discharge_kw"],
            values["eta_charge"],
            values["eta_discharge"],
            values["wear_per_kwh"],
            values["allow_grid_charge"],
            values["allow_battery_export"],
            values["idle_drain_kw"],
        )
        if values["daily_cycles"]:
            observed = resolve_daily_throughput(config, values, states, now)
            local_today = now.astimezone(ZoneInfo(config["timezone"])).date()
            cap = 2 * values["capacity_kwh"] * values["daily_cycles"]
            days = {
                slot.start.astimezone(ZoneInfo(config["timezone"])).date()
                for slot in slots
            }
            budgets = tuple(
                (day.isoformat(), max(0, cap - observed) if day == local_today else cap)
                for day in sorted(days)
            )
    strategy_released = bool(config.get("strategy_changed_at"))
    commitment = (
        restore_commitment(battery_commitment, now)
        if battery and not strategy_released
        else None
    )
    named = commitment if commitment and commitment["mode"] in MODES else None
    legacy = (commitment.get("legacy_direction") if named else commitment) or {}
    weights = strategy_weights(
        values["strategy"],
        values,
        max_abs_buy_per_kwh=max((abs(slot.buy_per_kwh) for slot in slots), default=0.0),
        site_import_kw=values["grid_import_kw"],
        site_export_kw=values["grid_export_kw"],
    )
    autonomy_warnings: list[str] = []
    soc_target_kwh: tuple[float, ...] = ()
    soc_target_window: tuple[int, ...] = ()
    soc_target_weight = 0.0
    if battery and values["autonomy_reserve"]:
        if not source.pv.enabled or not pv_groups:
            autonomy_warnings.append("autonomy_floor_requires_pv")
        else:
            autonomy_groups = (
                *pv_groups,
                *((load_forecast_group,) if load_forecast_group is not None else ()),
            )
            tail_intervals: tuple[tuple[datetime, datetime], ...] = ()
            tail_pv: tuple[float, ...] = ()
            tail_loads: tuple[float, ...] = ()
            try:
                autonomy_end = min(
                    now + timedelta(hours=_AUTONOMY_HORIZON_HOURS),
                    *(_coverage(rows, now) for rows in autonomy_groups),
                )
                if autonomy_end > end:
                    tail_boundaries = {end, autonomy_end}
                    tail_cursor = now.replace(
                        minute=0, second=0, microsecond=0
                    ) + timedelta(hours=1)
                    while tail_cursor < autonomy_end:
                        if end < tail_cursor < autonomy_end:
                            tail_boundaries.add(tail_cursor)
                        tail_cursor += timedelta(hours=1)
                    tail_boundaries.update(
                        edge
                        for rows in autonomy_groups
                        for row in rows
                        for edge in (row.start, row.end)
                        if end < edge < autonomy_end
                    )
                    tail_intervals = tuple(pairwise(sorted(tail_boundaries)))
                    if len(tail_intervals) > 192:
                        coarse_boundaries = {end, autonomy_end}
                        tail_cursor = now.replace(
                            minute=0, second=0, microsecond=0
                        ) + timedelta(hours=1)
                        while tail_cursor < autonomy_end:
                            if end < tail_cursor < autonomy_end:
                                coarse_boundaries.add(tail_cursor)
                            tail_cursor += timedelta(hours=1)
                        tail_intervals = tuple(pairwise(sorted(coarse_boundaries)))
                        autonomy_warnings.append("autonomy_tail_coarsened")
                    tail_pv = tuple(
                        row.value for row in sum_pv_arrays(pv_groups, tail_intervals)
                    )
                    tail_loads = load_for_slots_with_quality(
                        load_source,
                        states,
                        now,
                        tail_intervals,
                        config["timezone"],
                        forecast,
                        statistics=statistics,
                        power_samples=power_samples,
                        fallback_daily_kwh=values["fallback_daily_kwh"]
                        if values["allow_fallback"]
                        else None,
                    ).values
            except InputError:
                tail_intervals = ()
                tail_pv = ()
                tail_loads = ()
                autonomy_warnings.append("autonomy_tail_unavailable")
            combined_starts = tuple(slot.start for slot in slots) + tuple(
                start for start, _ in tail_intervals
            )
            combined_durations_h = tuple(
                (slot.end - slot.start).total_seconds() / 3600 for slot in slots
            ) + tuple(
                (finish - start).total_seconds() / 3600
                for start, finish in tail_intervals
            )
            floor = autonomy_targets(
                combined_starts,
                combined_durations_h,
                loads + tail_loads,
                pv + tail_pv,
                reserve_kwh=battery.capacity_kwh * battery.minimum_soc_fraction,
                usable_capacity_kwh=battery.capacity_kwh * battery.maximum_soc_fraction,
                eta_discharge=values["eta_discharge"],
                timezone=config["timezone"],
            )
            soc_target_kwh = floor.targets_kwh[: len(slots)]
            soc_target_window = floor.window_ids[: len(slots)]
            soc_target_weight = autonomy_weight(
                slots,
                margin=values["autonomy_margin_per_kwh"],
                timezone=config["timezone"],
            )
            if values["strategy"] == "backup_ready":
                floor_kwh = backup_floor_kwh(
                    battery.capacity_kwh, values["backup_target_soc_percent"]
                )
                soc_target_kwh = tuple(max(t, floor_kwh) for t in soc_target_kwh)
                soc_target_weight = max(
                    soc_target_weight, values["backup_shortfall_price_per_kwh"]
                )
            if (
                values["limit_grid_charge_price"]
                and values["maximum_grid_charge_price"]
                < soc_target_weight - values["autonomy_margin_per_kwh"]
            ):
                autonomy_warnings.append("grid_charge_ceiling_below_autonomy_weight")
    peak_reserve_kwh: tuple[float, ...] = ()
    peak_reserve_window: tuple[int, ...] = ()
    peak_reserve_weight_value = 0.0
    export_reserve_kwh: tuple[float, ...] = ()
    export_reserve_window: tuple[int, ...] = ()
    export_reserve_weight_value = 0.0
    if (
        battery
        and values["peak_reserve_margin_kwh"] > 0
        and not values["limit_grid_charge_price"]
    ):
        autonomy_warnings.append("peak_reserve_requires_grid_charge_ceiling")
    elif battery and values["peak_reserve_margin_kwh"] > 0:
        buy = tuple(slot.buy_per_kwh for slot in slots)
        cheap_price = values["maximum_grid_charge_price"]
        peak = peak_reserve_targets(
            buy,
            tuple(loads),
            tuple(pv),
            cheap_price=cheap_price,
            reserve_kwh=battery.capacity_kwh * battery.minimum_soc_fraction,
            usable_capacity_kwh=battery.capacity_kwh * battery.maximum_soc_fraction,
            eta_discharge=values["eta_discharge"],
            margin_kwh=values["peak_reserve_margin_kwh"],
        )
        peak_reserve_weight_value = peak_reserve_weight(buy, cheap_price=cheap_price)
        if peak_reserve_weight_value > 0 and any(i != -1 for i in peak.window_ids):
            peak_reserve_kwh = peak.targets_kwh
            peak_reserve_window = peak.window_ids
        else:
            peak_reserve_weight_value = 0.0
            autonomy_warnings.append("peak_reserve_inactive")
    if battery and values["export_reserve_margin_kwh"] > 0:
        if not values["limit_grid_charge_price"]:
            autonomy_warnings.append("export_reserve_requires_grid_charge_ceiling")
        elif not battery.allow_battery_export:
            autonomy_warnings.append("export_reserve_requires_battery_export")
        else:
            buy = tuple(slot.buy_per_kwh for slot in slots)
            export_reserve = export_reserve_targets(
                buy,
                tuple(slot.sell_per_kwh for slot in slots),
                tuple(loads),
                tuple(pv),
                cheap_price=values["maximum_grid_charge_price"],
                reserve_kwh=battery.capacity_kwh * battery.minimum_soc_fraction,
                usable_capacity_kwh=battery.capacity_kwh * battery.maximum_soc_fraction,
                eta_discharge=values["eta_discharge"],
                margin_kwh=values["export_reserve_margin_kwh"],
            )
            export_reserve_weight_value = export_reserve_weight(
                buy, export_reserve.window_ids
            )
            if export_reserve_weight_value > 0:
                export_reserve_kwh = export_reserve.targets_kwh
                export_reserve_window = export_reserve.window_ids
    problem = Problem(
        slots,
        SiteLimits(
            values["inverter_kw"],
            values["grid_import_kw"],
            values["grid_export_kw"],
            values["allow_curtailment"],
        ),
        battery,
        values["terminal_mode"],
        values["terminal_value_per_kwh"],
        budgets,
        config["timezone"],
        minimum_export_episode_benefit=values["minimum_export_episode_benefit"],
        maximum_grid_charge_price=values["maximum_grid_charge_price"]
        if values["limit_grid_charge_price"]
        else None,
        initial_export_active=bool(
            battery and restore_export_commitment(export_commitment, now)
        ),
        minimum_grid_charge_episode_benefit=values[
            "minimum_grid_charge_episode_benefit"
        ],
        initial_grid_charge_active=bool(
            battery and restore_grid_charge_commitment(grid_charge_commitment, now)
        ),
        minimum_mode_minutes=values["minimum_mode_minutes"],
        limit_export_to_pv=values["limit_export_to_pv"],
        export_limit_scope=values["export_limit_scope"],
        pv_generated_today_kwh=pv_today,
        grid_exported_today_kwh=export_today,
        minimum_mode_power_kw=values["minimum_mode_power_kw"],
        initial_dispatch_mode=named["mode"] if named else None,
        initial_dispatch_mode_since=parse_timestamp(named["since"]) if named else None,
        initial_dispatch_released=bool(named and named.get("released")),
        initial_battery_mode=legacy.get("mode"),
        initial_battery_mode_since=parse_timestamp(legacy["since"]) if legacy else None,
        strategy=values["strategy"],
        strategy_changed=strategy_released,
        soc_target_kwh=soc_target_kwh,
        soc_target_window=soc_target_window,
        soc_target_weight=soc_target_weight,
        peak_reserve_kwh=peak_reserve_kwh,
        peak_reserve_window=peak_reserve_window,
        peak_reserve_weight=peak_reserve_weight_value,
        export_reserve_kwh=export_reserve_kwh,
        export_reserve_window=export_reserve_window,
        export_reserve_weight=export_reserve_weight_value,
        export_value_factor=settlement["export_value_factor"],
        import_energy_factor=settlement["import_energy_factor"],
        hold_miss_share=HOLD_FORECAST_MISS,
        **weights,
    )
    balance_phase = None
    balance_series = None
    balance_warnings: list[str] = []
    if battery and values["night_balancing"]:
        # Every night is a balance, so no weekly window is looked for.
        tracker = balance_settings(values)
        opens, closes = night_window(values)
        problem = night_balance.apply(
            problem,
            start=opens,
            end=closes,
            threshold_kwh=battery.capacity_kwh * tracker.threshold_percent / 100,
        )
    elif battery and (
        values["lfp_balance"] or _draining_from_balance(config, battery, now)
    ):
        tracker = balance_settings(values)
        threshold_kwh = battery.capacity_kwh * tracker.threshold_percent / 100
        balance_series = "median"
        pessimistic_pv = None
        if source.pv.enabled and configured_pessimistic:
            try:
                pessimistic_pv = _pessimistic_pv(
                    source.pv.pessimistic, states, now, intervals
                )
                balance_series = "pessimistic"
            except InputError:
                balance_warnings.append("balance_pessimistic_pv_unavailable")
        report = balance_status(balance_state or empty_state(), now, tracker)
        balance_phase = report["phase"] if values["lfp_balance"] else None
        # A hold right after a completion is still tracked (and completes), but
        # is not worth a window or a miss cost.
        window_phase = (
            "ok"
            if report["due_phase"] == "ok" or not values["lfp_balance"]
            else balance_phase
        )
        windows = candidate_windows(
            slots,
            phase=window_phase,
            now=now,
            hold_minutes=tracker.hold_minutes + balance_lead_minutes(config),
            remaining_minutes=report["hold_remaining_minutes"],
            grid_charge_ok=tuple(
                battery.allow_grid_charge and price_allows_grid_charge(problem, slot)
                for slot in slots
            ),
            pessimistic_pv_kwh=pessimistic_pv,
            battery=battery,
            threshold_kwh=threshold_kwh,
        )
        if balance_phase in ("eligible", "due") and not windows:
            balance_warnings.append("balance_no_window_in_horizon")
        problem = replace(
            problem,
            balance_windows=windows,
            balance_threshold_kwh=threshold_kwh,
            balance_miss_cost=miss_cost(
                window_phase, values["balance_value"], report["days_overdue"]
            ),
            balance_lift_slots=lift_slots(windows, battery, len(slots)),
        )
    validate_problem(problem)
    ages = {
        key: max(0, (now - parse_timestamp(state["last_updated"])).total_seconds())
        for key, state in states.items()
    }
    quality = {
        "coverage_end": end.isoformat(),
        "requested_end": requested_end.isoformat(),
        "coverage_complete": end >= requested_end,
        "input_ages": ages,
        "missing_sources": missing,
        "load": _load_quality(source.load.mode, load_result),
        "soc_observation": soc_observation,
        "balance_phase": balance_phase,
        "balance_pv_series": balance_series,
        # Consumed by `compute`; never published.
        "settlement": settlement,
        "warnings": ["unvalidated_tariff"]
        if values["calibration"] != "verified"
        else [],
    }
    if missing:
        quality["warnings"].append("missing_forecast_continuation")
    if quality["load"]["fallback_coverage_hours"] > 0:
        quality["warnings"].append("load_history_fallback")
    if battery and values["capacity_calibration"] != "verified":
        quality["warnings"].append("unvalidated_capacity")
    if end < requested_end:
        quality["warnings"].append("short_source_coverage")
    quality["warnings"].extend(autonomy_warnings)
    quality["warnings"].extend(balance_warnings)
    return problem, values, quality


def _draining_from_balance(config, battery, now) -> bool:
    """Nightly balancing went off lately and the pack is still above the ceiling.

    The pack can only drain back under it at load pace; without the lift the plan
    would be rejected as starting outside its bounds.
    """
    stamp = config.get(NIGHT_OFF_AT)
    return bool(
        stamp
        and battery.initial_kwh
        > battery.capacity_kwh * battery.maximum_soc_fraction + 1e-9
        and now - datetime.fromisoformat(stamp) < _DRAIN_BACK
    )


def _pessimistic_pv(bindings, states, now, intervals):
    """Pessimistic PV per slot; any gap or fault means the series is unusable."""
    if not bindings:
        raise InputError("pessimistic PV source unavailable")
    rows = merge_continuations(
        tuple(parse_intervals(states, binding, now) for binding in bindings)
    )
    if any(row.value < 0 for row in rows):
        raise InputError("PV energy must be nonnegative")
    return tuple(row.value for row in sum_pv_arrays((rows,), intervals))


async def async_fetch_solar_forecast(hass, binding: SolarForecastBinding) -> dict:
    """Read one Energy dashboard solar forecast as the dashboard does."""
    domain = binding.domain
    entry = hass.config_entries.async_get_entry(binding.config_entry_id)
    if entry is None or entry.domain != domain:
        raise InputError(f"Energy solar forecast entry missing: {domain}")
    if entry.state is not ConfigEntryState.LOADED:
        raise InputError(f"Energy solar forecast not loaded: {domain}")
    try:
        from homeassistant.components.energy import websocket_api as energy_api

        platforms = await energy_api.async_get_energy_platforms(hass)
    except Exception as err:
        raise InputError(f"no Energy solar forecast platform for {domain}") from err
    platform = platforms.get(domain)
    if platform is None:
        raise InputError(f"no Energy solar forecast platform for {domain}")
    try:
        forecast = await platform(hass, binding.config_entry_id)
    except Exception as err:
        raise InputError(f"Energy solar forecast failed: {domain}") from err
    wh_hours = forecast.get("wh_hours") if isinstance(forecast, dict) else None
    if not isinstance(wh_hours, dict) or not wh_hours:
        raise InputError(f"Energy solar forecast unavailable: {domain}")
    return dict(wh_hours)


async def async_energy_forecast_options(hass) -> dict[str, str]:
    """Loaded config entries that provide an Energy solar forecast, id to domain."""
    try:
        from homeassistant.components.energy import websocket_api as energy_api

        platforms = await energy_api.async_get_energy_platforms(hass)
    except Exception:
        _LOGGER.debug("Energy solar forecast platforms unavailable", exc_info=True)
        return {}
    return {
        entry.entry_id: entry.domain
        for entry in hass.config_entries.async_entries()
        if entry.domain in platforms and entry.state is ConfigEntryState.LOADED
    }


async def async_prefs_forecast_entries(hass) -> tuple[str, ...]:
    """Config entry ids the Energy dashboard uses for its solar forecast."""
    try:
        from homeassistant.components.energy.data import async_get_manager

        data = (await async_get_manager(hass)).data
    except Exception:
        _LOGGER.debug("Energy preferences unavailable", exc_info=True)
        return ()
    result = []
    for source in (data or {}).get("energy_sources", ()):
        if source.get("type") == "solar":
            result.extend(source.get("config_entry_solar_forecast") or ())
    return tuple(dict.fromkeys(result))


async def async_solar_forecasts(hass, config: dict) -> dict[str, dict]:
    """Fetch every configured Energy solar forecast, keyed by config entry id."""
    bindings = SourceConfig.from_dict(config["sources"]).pv.solar_forecasts
    return {
        binding.config_entry_id: await async_fetch_solar_forecast(hass, binding)
        for binding in bindings
    }


async def async_history(hass, config, states, now):
    """Recorder history for the load source plus Energy solar forecasts for PV."""
    history, extra = await _async_load_history(hass, config, states, now)
    if SourceConfig.from_dict(config["sources"]).pv.solar_forecasts:
        history = {
            **history,
            "solar_forecasts": await async_solar_forecasts(hass, config),
        }
    return history, extra


async def _async_load_history(hass, config, states, now):
    """Use recorder's own executor for history and external statistic IDs."""
    source = SourceConfig.from_dict(config["sources"]).load
    if source.mode != "recorder":
        return {}, ()
    values = validate_configuration(config, states, now)
    start = now - timedelta(days=values["lookback_days"] + 1)
    recorder = get_instance(hass)
    if source.statistic_id:
        query = partial(
            statistics_during_period,
            hass,
            start,
            now,
            {source.statistic_id},
            "hour",
            None,
            {"sum"},
        )
        result = await recorder.async_add_executor_job(query)
        rows = result.get(source.statistic_id, [])
        return {
            "statistics": tuple(
                {
                    **row,
                    "start": datetime.fromtimestamp(row["start"], UTC).isoformat()
                    if isinstance(row["start"], (int, float))
                    else row["start"],
                }
                for row in rows
            )
        }, ()
    query = partial(
        get_significant_states,
        hass,
        start,
        now,
        [source.power.entity_id],
        significant_changes_only=False,
        minimal_response=False,
        no_attributes=False,
    )
    result = await recorder.async_add_executor_job(query)
    samples = []
    for state in result.get(source.power.entity_id, []):
        value = (
            None
            if state.state in ("unknown", "unavailable")
            else state.attributes.get(source.power.attribute)
            if source.power.attribute
            else state.state
        )
        if value in ("unknown", "unavailable"):
            value = None
        samples.append((state.last_updated, value))
    return {"power_samples": tuple(samples)}, ()


async def async_balance_history(hass, config, now):
    """SOC samples for seeding the balance tracker from the recorder."""
    source = SourceConfig.from_dict(config["sources"])
    if not source.battery_enabled or source.soc is None:
        return ()
    values = config["settings"]
    days = values.get("balance_interval_days", 7) + 2
    query = partial(
        get_significant_states,
        hass,
        now - timedelta(days=days),
        now,
        [source.soc.entity_id],
        significant_changes_only=False,
        minimal_response=False,
        no_attributes=source.soc.attribute is None,
    )
    result = await get_instance(hass).async_add_executor_job(query)
    options = config["soc_options"]
    samples = []
    for state in result.get(source.soc.entity_id, []):
        raw = (
            state.attributes.get(source.soc.attribute)
            if source.soc.attribute
            else state.state
        )
        try:
            value = float(raw) * options.get("sign", 1)
        except TypeError, ValueError:
            value = None
        samples.append(
            (
                state.last_updated,
                None
                if value is None
                else soc_percent(value, options["unit"], values["capacity_kwh"]),
            )
        )
    return tuple(samples)


def _log_released_rung(read: Problem, plan, solved: Problem) -> None:
    """One debug line where `solve_released` planned on rung 2 or 3 (ADR-0004), none on rung 1.

    Rung 2 is the carried commitment's own HOLD (`initial_dispatch_reserve_hold`); rung 3 the
    plan without the commitment. The same test as `benchmarks/curtail_sweep.rung_and_mode`.
    """
    if solved.initial_dispatch_reserve_hold:
        rung = 2
    elif read.initial_dispatch_mode and not solved.initial_dispatch_mode:
        rung = 3
    else:
        return
    if not _LOGGER.isEnabledFor(logging.DEBUG):
        return
    first = solved.slots[0]
    pack = solved.battery
    _LOGGER.debug(
        "solve_released planned on rung %d: carried mode %s since %s, first planned mode %s, "
        "first interval forecast PV %.3f kWh and load %.3f kWh, pack at %s",
        rung,
        read.initial_dispatch_mode,
        read.initial_dispatch_mode_since,
        plan.flows[0].dispatch_mode,
        first.pv_kwh,
        first.load_kwh,
        f"{100 * pack.initial_kwh / pack.capacity_kwh:.1f}%"
        if pack and pack.capacity_kwh
        else "n/a",
    )


def _notify_sender(values: dict) -> str:
    """Who sends the window notifications: published so only one sender passes (DD-2)."""
    if native_notifications_active(values):
        return "integration"
    return "blueprint" if values["notify_enabled"] else "off"


def compute(
    config: dict,
    states: dict,
    now: datetime,
    *,
    atlas_solve_builder=None,
    snapshot_dir: str | None = None,
    **history,
) -> dict:
    """Use one snapshot and a single deadline for dispatch and consumption probes.

    `atlas_solve_builder`, when set, is called with (problem, plan, analysis, values,
    config, now) inside this executor job and only *builds* a payload (or `None`);
    it must not push to the sink itself (ADR-0019 §6). This job can still raise
    `SolveError` afterwards, or its result can be discarded by the caller (a
    superseded epoch, a `wait_for` timeout) — only the caller, on its actual
    publish path, knows whether the solve it belongs to was published, so only
    the caller may feed the sink or count a skip. The payload is returned
    beside the result under `"atlas_solve_payload"` (present only when
    `atlas_solve_builder` is set, so the key set is unchanged when Atlas is
    off); it is never a published entity attribute.

    `snapshot_dir`, with the setting `snapshot_dump` on, is the folder where one anonymised
    snapshot of this run is written once the result is final (S-003); a failed write is
    a warning and never touches the result.
    """
    started = perf_counter()
    problem, values, quality = build_problem(config, states, now, **history)
    settlement = quality.pop("settlement")
    read = problem
    plan, problem = solve_released(
        problem,
        time_limit_s=min(values["solve_time_limit_s"], values["total_time_limit_s"]),
        # Counted from here, not from `started`: a rung can be given the time building
        # the problem took, and the check below then rejects the result as over budget.
        budget_s=values["total_time_limit_s"],
        accept_incumbent=True,
        solver=solve,
    )
    _log_released_rung(read, plan, problem)
    remaining = values["total_time_limit_s"] - (perf_counter() - started)
    if remaining <= 0:
        raise SolveError("timeout")
    probe_problem = pin_balance(problem, plan)
    compass = CompassSettings(
        **{key: values[key] for key in CompassSettings.__dataclass_fields__}
    )
    # Optional probes can overrun their solver deadline slightly. Leave time to
    # finish analysis without discarding an already certified dispatch plan.
    analysis = analyze_consumption(
        probe_problem, plan, settings=compass, budget_s=max(0, remaining - 1.0)
    )
    atlas_payload = (
        atlas_solve_builder(problem, plan, analysis, values, config, now)
        if atlas_solve_builder is not None
        else None
    )
    flexible_remaining = values["total_time_limit_s"] - (perf_counter() - started)
    flexible = analyze_flexible_loads(
        probe_problem,
        plan,
        settings=compass,
        budget_s=max(0, flexible_remaining - 1.0),
    )
    if perf_counter() - started > values["total_time_limit_s"]:
        raise SolveError("timeout")
    zone = ZoneInfo(config["timezone"])
    detailed = [
        {
            **machine_snapshot(slot, flow),
            "start": slot.start.astimezone(zone).isoformat(),
            "end": slot.end.astimezone(zone).isoformat(),
            "buy_per_kwh": slot.buy_per_kwh,
            "sell_per_kwh": slot.sell_per_kwh,
            **asdict(flow),
        }
        for slot, flow in zip(problem.slots, plan.flows)
    ]
    if plan.balance_start is not None:
        window = next(
            w for w in problem.balance_windows if w.slots[0] == plan.balance_start
        )
        for index in window.slots:
            detailed[index]["state"] = window.mode
            detailed[index]["balance_hold"] = True
    for row, slot in zip(detailed, problem.slots, strict=True):
        if slot.forced_charge:
            row["state"] = "CHARGE_GRID"
            row["balance_hold"] = True
            row["night_balance"] = True
    if quality.get("balance_phase") == "due" and plan.balance_start is None:
        quality["warnings"].append("balance_overdue")
    windows = {}
    for key, levels in [
        ("boost", ("BOOST",)),
        ("cheap", ("CHEAP",)),
        ("limit", ("LIMIT",)),
        ("favorable", ("BOOST", "CHEAP")),
    ]:
        windows[key] = [
            {
                "start": item.start.isoformat(),
                "end": item.end.isoformat(),
                "levels": list(item.levels),
            }
            for item in merge_windows(analysis.opportunities, levels)
        ]
    display_end = now + timedelta(hours=values["display_horizon_hours"])
    net_cost = wear_cost = 0
    for slot, flow in zip(problem.slots, plan.flows):
        fraction = (
            max(0, (min(slot.end, display_end) - slot.start).total_seconds())
            / (slot.end - slot.start).total_seconds()
        )
        net_cost += fraction * (
            flow.grid_import_kwh * slot.buy_per_kwh
            - flow.grid_export_kwh * slot.sell_per_kwh
        )
        wear_cost += (
            fraction
            * (flow.charge_kwh + flow.discharge_kwh)
            / 2
            * (problem.battery.wear_per_kwh if problem.battery else 0)
        )
    outlook = [serialize_opportunity(item) for item in analysis.opportunities]
    flexible_profiles = []
    for profile in flexible.profiles:
        row = asdict(profile)
        schedule = row.pop("schedule_kwh")
        row["schedule"] = (
            [
                {
                    "start": slot.start.astimezone(zone).isoformat(),
                    "end": slot.end.astimezone(zone).isoformat(),
                    "energy_kwh": energy_kwh,
                }
                for slot, energy_kwh in zip(problem.slots, schedule, strict=True)
                if energy_kwh > 1e-6
            ]
            if schedule
            else []
        )
        flexible_profiles.append(row)
    guidance_valid = bool(outlook and outlook[0]["level"] is not None)
    if not guidance_valid:
        quality["warnings"].append("current_guidance_unavailable")
    inputs_until = freshness_deadline(config, states, values, now)
    result = {
        "status": "ready",
        "valid": True,
        "guidance_valid": guidance_valid,
        "strategy": problem.strategy,
        "autonomy_shortfall_kwh": round(plan.autonomy_shortfall_kwh, 3),
        "peak_reserve_shortfall_kwh": round(plan.peak_reserve_shortfall_kwh, 3),
        "time_limited": plan.time_limited,
        "mip_gap": None if plan.mip_gap is None else round(plan.mip_gap, 4),
        "cap_violation_kwh": round(plan.cap_violation_kwh, 3),
        "strategy_released": problem.strategy_changed,
        "generated_at": now.isoformat(),
        "valid_until": min(
            problem.slots[-1].end,
            now + timedelta(minutes=2 * values["refresh_minutes"]),
        ).isoformat(),
        "inputs_valid_until": inputs_until.isoformat() if inputs_until else None,
        "intervals": detailed,
        "outlook": outlook,
        "windows": windows,
        "favorable_windows": windows["favorable"],
        "classification_mode": analysis.classification_mode,
        "coverage_reason": analysis.coverage_reason,
        "calibration": values["calibration"],
        "capacity_calibration": values["capacity_calibration"],
        "controller_parameters": {
            key: values[key]
            for key in (
                "capacity_kwh",
                "eta_charge",
                "eta_discharge",
                "charge_kw",
                "discharge_kw",
            )
        },
        "probe_kwh": values["probe_kwh"],
        "flexible_energy_depth": flexible.depth_kwh,
        "flexible_anchor_price_per_kwh": flexible.anchor_price_per_kwh,
        "flexible_allowed_block_price_per_kwh": (flexible.allowed_block_price_per_kwh),
        "flexible_load_max_power_kw": values["flexible_load_max_power_kw"],
        "flexible_price_degradation_percent": values[
            "flexible_price_degradation_percent"
        ],
        "flexible_load_profiles": flexible_profiles,
        "currency": config["currency"],
        "expected_net_cost": net_cost,
        "expected_wear_cost": wear_cost,
        "cost_coverage_hours": (
            min(display_end, problem.slots[-1].end) - now
        ).total_seconds()
        / 3600,
        "monthly_charge_reporting_only": values["monthly_charge"],
        "quality": quality,
        "balance_pv_series": quality.get("balance_pv_series"),
        "dispatch_policy": {
            "limit_grid_charge_price": values["limit_grid_charge_price"],
            "maximum_grid_charge_price": problem.maximum_grid_charge_price,
            "minimum_export_episode_benefit": values["minimum_export_episode_benefit"],
            "new_export_episodes": plan.new_export_episodes,
            "export_episode_reserve": plan.export_episode_reserve,
            "export_benefit_scope": "additional_battery_export_period",
            "minimum_grid_charge_episode_benefit": values[
                "minimum_grid_charge_episode_benefit"
            ],
            "import_penalty_per_kwh": values["import_penalty_per_kwh"],
            "new_grid_charge_episodes": plan.new_grid_charge_episodes,
            "grid_charge_episode_reserve": plan.grid_charge_episode_reserve,
            "grid_charge_benefit_scope": "grid_fed_battery_charge_period",
            "minimum_mode_minutes": values["minimum_mode_minutes"],
            "minimum_mode_power_kw": values["minimum_mode_power_kw"],
            "mode_scope": "actual_operating_mode",
            "enabled": problem.battery is not None
            and values["minimum_mode_minutes"] > 0,
            "safety_exception": safety_exception(problem),
            "carried_idle_starts": [
                detailed[index]["start"] for index in plan.carried_bridges
            ],
            "released_hold_starts": [
                detailed[index]["start"] for index in plan.released_holds
            ],
            "limit_export_to_pv": values["limit_export_to_pv"],
            "export_limit_scope": values["export_limit_scope"],
            "timezone": config["timezone"],
            "daily_balances": daily_export_rows(problem, plan.flows),
            "settlement": {
                **settlement,
                "export_value_factor": round(settlement["export_value_factor"], 4),
                "import_energy_factor": round(settlement["import_energy_factor"], 4),
                "cap_pressure": round(settlement["cap_pressure"], 4),
            },
        },
        "measurements": measurement_diagnostics(config, states, now),
        "pv_forecast_hours": forecast_hours(problem.slots, now)
        if config["sources"]["pv"]["enabled"]
        else [],
        "presentation": {
            key: values[key]
            for key in (
                "cost_precision",
                "window_label",
                "boost_color",
                "cheap_color",
                "normal_color",
                "limit_color",
                "expose_costs",
                "expose_windows",
            )
        },
        "notification_preferences": {
            **{
                key: values[key]
                for key in (
                    "notify_events",
                    "notify_minimum_hours",
                    "notify_limit_lead_minutes",
                    "notify_daily_max",
                    "notify_cooldown_minutes",
                    "quiet_start",
                    "quiet_end",
                )
            },
            "actions_configured": bool(values["notify_actions"]),
            # DD-2: one sender. `notify_enabled` here means "the blueprint may
            # send": every shipped blueprint copy sends only while it is true.
            "notify_sender": _notify_sender(values),
            "notify_enabled": values["notify_enabled"]
            and not native_notifications_active(values),
        },
    }
    if atlas_solve_builder is not None:
        result["atlas_solve_payload"] = atlas_payload
    if values.get("snapshot_dump") and snapshot_dir:
        dump_snapshot(
            snapshot_dir,
            now,
            given=read,
            solved=problem,
            plan=plan,
            compass=compass,
            opportunities=analysis.opportunities,
            values=values,
            elapsed_s=perf_counter() - started,
        )
    return result
