"""What proves a pack is at the top while it balances: pure, no Home Assistant imports.

A SOC of 100 % is arithmetic: a counter re-anchors to full, a BMS drifts, and the
pack can sit idle or discharge below the top for an hour while it still reads full.
Where the pack voltage is known, a minute of a balance hold therefore counts only
while a balance row of the plan is in force, the voltage is at or above the top of
charge and the battery does not discharge. A BMS that ends the charge at the
top, or a charger that stops at its voltage ceiling, leaves the pack resting a
little lower: once a balance row has held the pack at the top and seen the charge
taper off there, or stop just below it, those minutes keep counting
(`follow_top`). A short discharge at the top, or after the charge ended there,
pauses the hold instead of ending it.
"""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime, time, timedelta
from math import inf
from zoneinfo import ZoneInfo

from .balance_tracker import PAUSED
from .engine.night_balance import last_begun, window_bounds
from .settings import NUMBERS

# Above these the battery is discharging; below is measurement noise around idle.
DISCHARGE_CURRENT_A = 0.5
DISCHARGE_POWER_W = 100.0
# Charging at no more than these, the charge has tapered off: the end of the
# constant-voltage tail or a BMS cut-off.
TAPER_CURRENT_A = 2.0
TAPER_POWER_W = 100.0
# The latch that lets a pack resting below the top count is set only after this
# long at the top, the last of it with the charge tapered off: one reading at the
# top followed by a cloud dip is no BMS cut-off. Longer than one report of a
# sensor stays current, so a single report cannot set it either.
TOP_DWELL = timedelta(minutes=5)
TAPER_DWELL = timedelta(minutes=2)
# A charger that holds its voltage ceiling in pulses never tapers for that long:
# after `TOP_DWELL` at the top, a pack idle this close under it has been charged.
CEILING_FRACTION = 0.99
# A discharge shorter than this (a kettle, noise) only pauses the hold.
DISCHARGE_SUSTAIN = timedelta(minutes=3)
# A discharge is over once a quiet reading comes this long after its last one:
# one that flickers with single quiet minutes in between counts as one. Between
# one and two minute-ticks, so a late or early tick changes nothing.
DISCHARGE_QUIET = timedelta(seconds=90)
REST_VOLTAGE_FRACTION = NUMBERS["balance_rest_voltage_percent"][1] / 100
_BALANCE_STATES = ("CHARGE_PV", "CHARGE_GRID")


@dataclass(frozen=True)
class TopLatch:
    """The pack reached the top in the balance row in force."""

    top_voltage_v: float
    # The latest reading of the battery, and of the plan.
    seen_at: datetime
    row_seen_at: datetime
    # At the top, and tapered off there, without a break since.
    top_since: datetime | None = None
    taper_since: datetime | None = None
    # The charge tapered off at the top: the pack may rest below it.
    cut_off: bool = False
    # The first and the latest reading of the discharge that is not over yet.
    discharge_since: datetime | None = None
    discharge_at: datetime | None = None
    # The end of the run of balance rows.
    expires_at: datetime | None = None


_LATCH_TIMES = (
    "top_since",
    "taper_since",
    "discharge_since",
    "discharge_at",
    "expires_at",
)


def latch_to_store(latch: TopLatch | None) -> dict:
    if latch is None:
        return {}
    return {
        key: value.isoformat() if isinstance(value, datetime) else value
        for key, value in asdict(latch).items()
    }


def latch_from_store(raw) -> TopLatch | None:
    """The stored latch; None for an empty or unreadable one."""
    try:
        values = dict(raw)
        for key in ("seen_at", "row_seen_at", *_LATCH_TIMES):
            if values[key] is None and key in _LATCH_TIMES:
                continue
            values[key] = datetime.fromisoformat(values[key])
            if values[key].tzinfo is None:
                return None
        values["top_voltage_v"] = float(values["top_voltage_v"])
        values["cut_off"] = values["cut_off"] is True
        return TopLatch(**values)
    except KeyError, TypeError, ValueError:
        return None


def _balance_spans(
    rows: Iterable[Mapping], night_balancing: bool
) -> Iterator[tuple[datetime, datetime]]:
    """The times of the balance rows of the published plan.

    A night row of a plan that outlived the switch no longer asks for anything.
    """
    for row in rows:
        if row.get("balance_hold") is not True:
            continue
        if row.get("state") not in _BALANCE_STATES:
            continue
        if row.get("night_balance") is True and not night_balancing:
            continue
        try:
            start = datetime.fromisoformat(row["start"])
            end = datetime.fromisoformat(row["end"])
        except KeyError, TypeError, ValueError:
            continue
        yield start, end


def balance_row_active(
    rows: Iterable[Mapping], now: datetime, *, night_balancing: bool
) -> bool:
    """Whether a balance row of the published plan is in force."""
    return any(
        start <= now < end for start, end in _balance_spans(rows, night_balancing)
    )


def balance_run_end(
    rows: Iterable[Mapping], now: datetime, *, night_balancing: bool
) -> datetime | None:
    """The end of the unbroken run of balance rows in force; None outside one."""
    until = None
    for start, end in sorted(_balance_spans(rows, night_balancing)):
        if until is None:
            if start <= now < end:
                until = end
        elif start <= until:
            until = max(until, end)
        else:
            break
    return until


def top_reading(
    row_active: bool | None,
    voltage_v: float | None,
    discharging: bool | None,
    top_voltage_v: float,
) -> float | None:
    """The reading the balance tracker takes in place of the SOC.

    100 proves a minute at the top, -inf disproves it, None says nothing (no plan
    or a stale measurement), which the tracker bridges only up to the SOC max age.
    """
    if row_active is False:
        return -inf
    if voltage_v is not None and voltage_v < top_voltage_v:
        return -inf
    if discharging:
        return -inf
    if row_active is None or voltage_v is None or discharging is None:
        return None
    return 100.0


def _expired(
    latch: TopLatch,
    at: datetime,
    row_active: bool | None,
    top_voltage_v: float,
    max_gap: timedelta,
    max_plan_gap: timedelta,
) -> bool:
    if latch.top_voltage_v != top_voltage_v:
        return True
    if latch.expires_at is not None and at >= latch.expires_at:
        return True
    # Also without a plan: a restart longer than the gap observed no battery.
    if at - latch.seen_at > max_gap:
        return True
    return row_active is None and at - latch.row_seen_at > max_plan_gap


def follow_top(
    latch: TopLatch | None,
    at: datetime,
    row_active: bool | None,
    voltage_v: float | None,
    discharging: bool | None,
    tapered: bool | None,
    top_voltage_v: float,
    max_gap: timedelta,
    *,
    rest_fraction: float = REST_VOLTAGE_FRACTION,
    max_plan_gap: timedelta | None = None,
    run_end: datetime | None = None,
) -> tuple[float | str | None, TopLatch | None]:
    """`top_reading` that remembers the top the balance row in force has reached.

    Once the pack has been at the top for `TOP_DWELL` and the charge has tapered
    off there for `TAPER_DWELL`, or has stopped with the pack at
    `CEILING_FRACTION` of the top or above, readings down to `rest_fraction` of
    the top keep counting. A discharge shorter than `DISCHARGE_SUSTAIN` answers `PAUSED` and
    restarts the dwell; discharges not parted by `DISCHARGE_QUIET` count as one.
    The end of the run of balance rows, a longer discharge, a discharge below the
    top before the charge ended there, a voltage below the rest floor, more than
    `max_gap` without a reading of the battery or more than `max_plan_gap`
    without one of the plan forget the top.
    """
    if latch is not None and _expired(
        latch, at, row_active, top_voltage_v, max_gap, max_plan_gap or max_gap
    ):
        latch = None
    sagged = voltage_v is not None and voltage_v < rest_fraction * top_voltage_v
    if row_active is False or sagged:
        return -inf, None
    if latch is None:
        reading = top_reading(row_active, voltage_v, discharging, top_voltage_v)
        if reading != 100:
            return reading, None
        return reading, TopLatch(
            top_voltage_v,
            at,
            at,
            top_since=at,
            taper_since=at if tapered else None,
            expires_at=run_end,
        )
    if row_active is None:
        # The plan is being replaced or is invalid: the battery decides alone.
        latch = replace(latch, seen_at=at)
    else:
        latch = replace(latch, row_seen_at=at, expires_at=run_end or latch.expires_at)
    below = voltage_v is not None and voltage_v < top_voltage_v
    if discharging:
        since = latch.discharge_since or at
        # Before the charge ended at the top, leaving it breaks the dwell for good.
        if at - since >= DISCHARGE_SUSTAIN or (below and not latch.cut_off):
            return -inf, None
        return PAUSED, replace(
            latch,
            seen_at=at,
            discharge_since=since,
            discharge_at=at,
            top_since=None,
            taper_since=None,
        )
    if voltage_v is None or discharging is None:
        return None, replace(latch, top_since=None, taper_since=None)
    latch = replace(latch, seen_at=at)
    if latch.discharge_at is not None and at - latch.discharge_at >= DISCHARGE_QUIET:
        latch = replace(latch, discharge_since=None, discharge_at=None)
    if row_active is None:
        if below:
            latch = replace(latch, top_since=None, taper_since=None)
        return None, latch
    if below:
        if not latch.cut_off:
            if (
                voltage_v < CEILING_FRACTION * top_voltage_v
                or latch.top_since is None
                or at - latch.top_since < TOP_DWELL
            ):
                return -inf, None
            if not tapered:
                # Still charging at the ceiling: no proof either way.
                return None, latch
        return 100.0, replace(latch, top_since=None, taper_since=None, cut_off=True)
    top_since = latch.top_since or at
    taper_since = (latch.taper_since or at) if tapered else None
    cut_off = latch.cut_off or (
        taper_since is not None
        and at - taper_since >= TAPER_DWELL
        and at - top_since >= TOP_DWELL
    )
    return 100.0, replace(
        latch, top_since=top_since, taper_since=taper_since, cut_off=cut_off
    )


def night_report(
    now: datetime,
    zone: ZoneInfo,
    window: tuple[time, time],
    *,
    enabled: bool,
    last_completed: str | None,
) -> dict:
    """The current (else next) window and whether the latest begun one completed."""
    opens, closes = window_bounds(now, zone, *window)
    # Between windows the coming one is named; completion is about the last begun.
    begun = last_begun(now, zone, *window)
    done = None if last_completed is None else datetime.fromisoformat(last_completed)
    return {
        "night_balancing": enabled,
        "night_window_start": opens.astimezone(zone).isoformat(),
        "night_window_end": closes.astimezone(zone).isoformat(),
        "night_window_active": enabled and opens <= now,
        "night_completed": done is not None and begun[0] <= done <= begun[1],
    }
