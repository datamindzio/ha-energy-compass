"""What proves a pack is at the top while it balances: pure, no Home Assistant imports.

A SOC of 100 % is arithmetic: a counter re-anchors to full, a BMS drifts, and the
pack can sit idle or discharge below the top for an hour while it still reads full.
Where the pack voltage is known, a minute of a balance hold therefore counts only
while a balance row of the plan is in force, the voltage is at or above the top of
charge and the battery does not discharge. A BMS that ends the charge at the
top leaves the pack resting a little lower: once a balance row has seen the top,
those minutes keep counting (`follow_top`).
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from math import inf
from zoneinfo import ZoneInfo

from .engine.night_balance import last_begun, window_bounds
from .soc_estimator import FULL_REST_VOLTAGE_FRACTION

# Above these the battery is discharging; below is measurement noise around idle.
DISCHARGE_CURRENT_A = 0.5
DISCHARGE_POWER_W = 100.0
# Charging at no more than these, the charge has tapered off: the end of the
# constant-voltage tail or a BMS cut-off.
TAPER_CURRENT_A = 2.0
TAPER_POWER_W = 100.0
_BALANCE_STATES = ("CHARGE_PV", "CHARGE_GRID")


@dataclass(frozen=True)
class TopLatch:
    """The pack reached the top in the balance row in force."""

    seen_at: datetime
    # The charge tapered off since: the pack may rest below the top.
    cut_off: bool = False


def stored_latch(latch: TopLatch) -> dict:
    return {"seen_at": latch.seen_at.isoformat(), "cut_off": latch.cut_off}


def restore_latch(raw, now: datetime, max_gap: timedelta) -> TopLatch | None:
    """A persisted latch still within `max_gap`; anything unreadable is no latch."""
    try:
        seen_at = datetime.fromisoformat(raw["seen_at"])
        cut_off = raw["cut_off"]
        age = now - seen_at
    except KeyError, TypeError, ValueError:
        return None
    if not isinstance(cut_off, bool) or not timedelta(0) <= age <= max_gap:
        return None
    return TopLatch(seen_at, cut_off)


def balance_row_active(
    rows: Iterable[Mapping], now: datetime, *, night_balancing: bool
) -> bool:
    """Whether a balance row of the published plan is in force.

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
        if start <= now < end:
            return True
    return False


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


def follow_top(
    latch: TopLatch | None,
    at: datetime,
    row_active: bool | None,
    voltage_v: float | None,
    discharging: bool | None,
    tapered: bool | None,
    top_voltage_v: float,
    max_gap: timedelta,
) -> tuple[float | None, TopLatch | None]:
    """`top_reading` that remembers the top the balance row in force has reached.

    Once the charge tapers off after the top, readings down to
    `FULL_REST_VOLTAGE_FRACTION` of it keep counting. The end of the row, a
    discharge, a voltage below that floor or more than `max_gap` without a
    definite reading forget the top.
    """
    if latch is not None and at - latch.seen_at > max_gap:
        latch = None
    floor = FULL_REST_VOLTAGE_FRACTION * top_voltage_v
    sagged = voltage_v is not None and voltage_v < floor
    if row_active is False or discharging or sagged:
        return -inf, None
    if latch is None:
        reading = top_reading(row_active, voltage_v, discharging, top_voltage_v)
        return reading, TopLatch(at) if reading == 100 else None
    if row_active is None or voltage_v is None or discharging is None:
        return None, latch
    if voltage_v >= top_voltage_v:
        return 100.0, TopLatch(at, latch.cut_off)
    cut_off = latch.cut_off or bool(tapered)
    return 100.0 if cut_off else -inf, TopLatch(at, cut_off)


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
