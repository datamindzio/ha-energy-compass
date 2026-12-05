from dataclasses import dataclass
from datetime import datetime
from typing import Literal

Level = Literal["BOOST", "CHEAP", "NORMAL", "LIMIT"]
MachineState = Literal[
    "CHARGE_GRID", "CHARGE_PV", "SELF_CONSUME", "DISCHARGE_GRID", "HOLD", "CURTAIL"
]
Strategy = Literal[
    "cost_min",
    "self_sufficiency",
    "backup_ready",
    "pv_swap",
    "max_export",
    "grid_friendly",
]
STRATEGIES: tuple[Strategy, ...] = (
    "cost_min",
    "self_sufficiency",
    "backup_ready",
    "pv_swap",
    "max_export",
    "grid_friendly",
)


class InputError(ValueError):
    """Source or domain data cannot produce a trustworthy plan."""


class SolveError(RuntimeError):
    """The optimizer could not produce a usable plan."""

    def __init__(self, reason: str, message: str | None = None) -> None:
        self.reason = reason
        super().__init__(message or reason)


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime
    buy_per_kwh: float
    sell_per_kwh: float
    pv_kwh: float
    load_kwh: float
    # Part of buy_per_kwh the prosumer deposit can pay (ADR-0001); never above buy.
    buy_energy_per_kwh: float = 0.0
    # Inside a night balancing window: grid charging is open whatever the settings
    # and tariff say, and the battery does not discharge.
    forced_charge: bool = False


@dataclass(frozen=True)
class SiteLimits:
    inverter_kw: float
    grid_import_kw: float
    grid_export_kw: float
    allow_curtailment: bool


@dataclass(frozen=True)
class Battery:
    capacity_kwh: float
    minimum_soc_fraction: float
    maximum_soc_fraction: float
    initial_kwh: float
    charge_kw: float
    discharge_kw: float
    eta_charge: float
    eta_discharge: float
    wear_per_kwh: float
    allow_grid_charge: bool
    allow_battery_export: bool
    idle_drain_kw: float = 0.0


@dataclass(frozen=True)
class BalanceWindow:
    """Contiguous slots that must stay at or above the balance threshold."""

    slots: tuple[int, ...]
    mode: Literal["CHARGE_PV", "CHARGE_GRID"]
    # Cost of the energy the pessimistic PV series leaves to the grid (the pack
    # lacking at the start plus load inside the window), at the buy prices; 0
    # without that series. Only ranks windows (see balance.py).
    fallback_cost: float = 0.0


@dataclass(frozen=True)
class Problem:
    slots: tuple[Slot, ...]
    site: SiteLimits
    battery: Battery | None
    terminal_mode: Literal["preserve_initial", "value"]
    terminal_value_per_kwh: float
    remaining_daily_throughput_kwh: tuple[tuple[str, float], ...]
    timezone: str
    minimum_mode_minutes: float = 60
    limit_export_to_pv: bool = True
    export_limit_scope: Literal["local_day", "produced"] = "local_day"
    initial_battery_mode: Literal["charge", "discharge"] | None = None
    initial_battery_mode_since: datetime | None = None
    pv_generated_today_kwh: float = 0.0
    grid_exported_today_kwh: float = 0.0
    minimum_mode_power_kw: float = 0.1
    initial_dispatch_mode: MachineState | None = None
    initial_dispatch_mode_since: datetime | None = None
    # The interval before the first was a HOLD released from the PV-follow commitment
    # above because its pack was depleted: the commitment and its clock stay, and the
    # HOLD may go back to it (ADR-0005).
    initial_dispatch_released: bool = False
    # Last resort (ADR-0005 point 13): a PV-follow commitment with the pack at the
    # reserve is the safety exception again (a HOLD with the commitment's clock).
    # Set only by `reserve_fallback` when the released plan has no solution.
    initial_dispatch_reserve_hold: bool = False
    minimum_export_episode_benefit: float = 1.0
    initial_export_active: bool = False
    minimum_grid_charge_episode_benefit: float = 0.0
    initial_grid_charge_active: bool = False
    maximum_grid_charge_price: float | None = None
    strategy: Strategy = "cost_min"
    import_weight: float = 1.0
    export_weight: float = 1.0
    import_kwh_weight: float = 0.0
    battery_export_penalty_per_kwh: float = 0.0
    pv_export_margin: float = 0.0
    # Share of an interval's forecast load a HOLD or CURTAIL interval is charged as a
    # miss bought from the grid (`hold_exposure.py`); 0 leaves the model unpriced.
    hold_miss_share: float = 0.0
    soc_target_kwh: tuple[float, ...] = ()
    soc_target_window: tuple[int, ...] = ()
    soc_target_weight: float = 0.0
    peak_reserve_kwh: tuple[float, ...] = ()
    peak_reserve_window: tuple[int, ...] = ()
    peak_reserve_weight: float = 0.0
    # Conditional floor on a physical battery-export slot (`export_reserve.py`).
    export_reserve_kwh: tuple[float, ...] = ()
    export_reserve_window: tuple[int, ...] = ()
    export_reserve_weight: float = 0.0
    peak_import_weight: float = 0.0
    soft_import_cap_kw: float | None = None
    soft_export_cap_kw: float | None = None
    cap_violation_weight: float = 0.0
    strategy_changed: bool = False
    balance_windows: tuple[BalanceWindow, ...] = ()
    balance_threshold_kwh: float = 0.0
    balance_miss_cost: float = 0.0
    balance_fixed: bool = False
    balance_lift_slots: tuple[int, ...] = ()
    # Night balancing (`night_balance.py`): (slot, energy kWh) the pack should end
    # that slot with, and the price of each missing kWh. A model-only term.
    night_targets: tuple[tuple[int, float], ...] = ()
    night_shortfall_cost: float = 0.0
    # Net-billing settlement (ADR-0001): planning-only weights on the export
    # price and on the deposit-payable part of the buy price. 1.0 = invoice prices.
    export_value_factor: float = 1.0
    import_energy_factor: float = 1.0


@dataclass(frozen=True)
class Flow:
    grid_import_kwh: float
    grid_export_kwh: float
    charge_kwh: float
    discharge_kwh: float
    curtail_kwh: float
    end_soc_kwh: float
    battery_mode: Literal["charge", "discharge"] | None = None
    dispatch_mode: MachineState | None = None


@dataclass(frozen=True)
class Plan:
    flows: tuple[Flow, ...]
    objective: float
    grid_cost: float
    wear_cost: float
    terminal_credit: float
    new_export_episodes: int = 0
    export_episode_reserve: float = 0.0
    new_grid_charge_episodes: int = 0
    grid_charge_episode_reserve: float = 0.0
    autonomy_shortfall_kwh: float = 0.0
    cap_violation_kwh: float = 0.0
    peak_import_kw: float = 0.0
    balance_start: int | None = None
    balance_missed: bool = False
    peak_reserve_shortfall_kwh: float = 0.0
    time_limited: bool = False
    mip_gap: float | None = 0.0
    # HOLD rows that carry a commitment: nothing for a PV-follow commitment to follow,
    # or too little PV for a CURTAIL run to go on. The commitment and its clock stay.
    carried_bridges: tuple[int, ...] = ()
    # HOLD rows of a run released from a PV-follow commitment whose pack was depleted:
    # the commitment and its clock stay, and the run may go back to it.
    released_holds: tuple[int, ...] = ()


@dataclass(frozen=True)
class FlexibleLoadRequest:
    energy_kwh: float
    max_power_kw: float


@dataclass(frozen=True)
class FlexibleLoadPlan:
    plan: Plan
    schedule_kwh: tuple[float, ...]


@dataclass(frozen=True)
class Opportunity:
    start: datetime
    end: datetime
    cost_per_kwh: float | None
    level: Level | None


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime
    levels: tuple[Level, ...]


@dataclass(frozen=True)
class ForecastSettings:
    lookback_days: int = 14
    group_weekends: bool = True
    minimum_samples: int = 2
    allow_fallback: bool = True
    half_life_days: float = 0.0


@dataclass(frozen=True)
class LoadCoverageSegment:
    start: datetime
    end: datetime
    method: Literal["history", "fallback", "daily_estimate", "forecast"]
    samples_available: int | None
    samples_required: int | None


@dataclass(frozen=True)
class LoadForecastResult:
    values: tuple[float, ...]
    coverage: tuple[LoadCoverageSegment, ...]


@dataclass(frozen=True)
class CompassSettings:
    display_horizon_hours: int = 24
    display_interval_minutes: int = 60
    reference_horizon_hours: int = 24
    probe_kwh: float = 1.0
    boost_ceiling: float = 0.01
    cheap_percentile: float = 25.0
    limit_percentile: float = 75.0
    limit_floor: float = 0.80
    short_coverage: Literal["absolute_fallback", "unavailable"] = "absolute_fallback"
    probe_time_limit_s: float = 2.0
    flexible_load_enabled: bool = True
    flexible_load_max_power_kw: float = 3.0
    flexible_price_degradation_percent: float = 15.0


def plan_monetary_cost(plan: Plan) -> float:
    """Real currency cost of a plan, free of any strategy weighting or penalty."""
    return plan.grid_cost + plan.wear_cost - plan.terminal_credit
