"""What proves a pack is at the top while it balances: pure, no Home Assistant imports.

A SOC of 100 % is arithmetic: a counter re-anchors to full, a BMS drifts, and the
pack can sit idle or discharge below the top for an hour while it still reads full.
Where the pack voltage is known, a minute of a balance hold therefore counts only
while a balance row of the plan is in force, the voltage is at or above the top of
charge and the battery does not discharge.
"""

from collections.abc import Iterable, Mapping
from datetime import datetime, time
from math import inf
from zoneinfo import ZoneInfo

from .engine.night_balance import last_begun, window_bounds

# Above these the battery is discharging; below is measurement noise around idle.
DISCHARGE_CURRENT_A = 0.5
DISCHARGE_POWER_W = 100.0


def balance_row_active(
    rows: Iterable[Mapping], now: datetime, *, night_balancing: bool
) -> bool:
    """Whether a balance row of the published plan is in force.

    A night row of a plan that outlived the switch no longer asks for anything.
    """
    for row in rows:
        if row.get("balance_hold") is not True:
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
