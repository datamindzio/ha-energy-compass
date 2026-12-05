"""Nightly balancing: which intervals are forced, and what the plan must reach.

The window is given in local wall time and may cross midnight. An interval belongs
to the window that holds its midpoint, so daylight saving transitions need no
special case: the skipped hour has no intervals and the repeated one has two.

In a forced interval the battery does not discharge and grid charging is open
whatever the settings and the tariff say. The pack must be full early enough to
leave the balance hold before the window ends; a shortfall is priced far above any
tariff rather than constrained, so a window that cannot be filled never makes the
plan infeasible.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .idle_drain import drain_schedule
from .models import Problem, Slot

_TOL = 1e-9


def _window(day: date, zone: ZoneInfo, start: time, end: time):
    """The window opening on a local day, as UTC instants."""
    crosses = end <= start
    return (
        datetime.combine(day, start, zone).astimezone(UTC),
        datetime.combine(
            day + timedelta(days=1 if crosses else 0), end, zone
        ).astimezone(UTC),
    )


def window_bounds(
    moment: datetime, zone: ZoneInfo, start: time, end: time
) -> tuple[datetime, datetime]:
    """The window holding `moment`, else the next one."""
    day = moment.astimezone(zone).date()
    for offset in (-1, 0, 1, 2):
        opens, closes = _window(day + timedelta(days=offset), zone, start, end)
        if closes > moment.astimezone(UTC):
            return opens, closes
    raise ValueError("no night balancing window found")


def last_begun(
    moment: datetime, zone: ZoneInfo, start: time, end: time
) -> tuple[datetime, datetime]:
    """The latest window that has opened by `moment`, still running or closed."""
    day = moment.astimezone(zone).date()
    for offset in (0, -1, -2):
        opens, closes = _window(day + timedelta(days=offset), zone, start, end)
        if opens <= moment.astimezone(UTC):
            return opens, closes
    raise ValueError("no night balancing window found")


def _midpoint(slot: Slot) -> datetime:
    first = slot.start.astimezone(UTC)
    return first + (slot.end.astimezone(UTC) - first) / 2


def _hours(slot: Slot) -> float:
    return (
        slot.end.astimezone(UTC) - slot.start.astimezone(UTC)
    ).total_seconds() / 3600


def forced_slots(
    slots: Sequence[Slot], zone: ZoneInfo, start: time, end: time
) -> tuple[tuple[tuple[int, ...], datetime], ...]:
    """Runs of forced intervals, each with the instant its window closes."""
    runs: list[tuple[list[int], datetime]] = []
    for index, slot in enumerate(slots):
        middle = _midpoint(slot)
        opens, closes = window_bounds(middle, zone, start, end)
        if middle < opens:
            continue
        if runs and runs[-1][1] == closes and runs[-1][0][-1] == index - 1:
            runs[-1][0].append(index)
        else:
            runs.append(([index], closes))
    return tuple((tuple(indices), closes) for indices, closes in runs)


def _targets(
    problem: Problem,
    runs: tuple[tuple[tuple[int, ...], datetime], ...],
    lead: timedelta,
) -> tuple[tuple[int, float], ...]:
    """The slot each run must be full after, and the energy it can be asked for."""
    battery = problem.battery
    drains = drain_schedule(problem)
    horizon = problem.slots[-1].end.astimezone(UTC)
    targets = []
    for indices, closes in runs:
        deadline = closes - lead
        if deadline > horizon:
            # The rest of this window is beyond the horizon: a later plan fills it.
            continue
        early = [i for i in indices if problem.slots[i].end.astimezone(UTC) <= deadline]
        # Past the deadline the pack still has to be full when the window closes.
        due = early or list(indices)
        energy = battery.capacity_kwh
        if due[0] == 0:
            reach = battery.initial_kwh
            for i in due:
                slot = problem.slots[i]
                hours = _hours(slot)
                power = min(
                    battery.charge_kw * hours,
                    problem.site.inverter_kw * hours + slot.pv_kwh,
                    max(slot.pv_kwh - slot.load_kwh, 0)
                    + problem.site.grid_import_kw * hours,
                )
                reach += battery.eta_charge * power - drains[i]
            energy = max(0.0, min(energy, reach))
        targets.append((due[-1], energy))
    return tuple(targets)


def _ending_by(problem: Problem, opens: datetime) -> Problem:
    """Move carried commitment clocks back so that none runs past `opens`.

    A run still inside its minimum duration there could ask for a discharge the
    window forbids; it lasts up to the window instead.
    """
    latest = opens.astimezone(UTC) - timedelta(minutes=problem.minimum_mode_minutes)
    changes = {
        name: latest
        for name in ("initial_dispatch_mode_since", "initial_battery_mode_since")
        if (since := getattr(problem, name)) is not None
        and since.astimezone(UTC) > latest
    }
    return replace(problem, **changes) if changes else problem


def apply(
    problem: Problem,
    *,
    start: time,
    end: time,
    hold_minutes: float,
    threshold_kwh: float,
) -> Problem:
    """Force every interval of the night windows to a balance charge."""
    if problem.battery is None:
        return problem
    zone = ZoneInfo(problem.timezone)
    runs = forced_slots(problem.slots, zone, start, end)
    if not runs:
        return problem
    forced = {i for indices, _ in runs for i in indices}
    slots = tuple(
        replace(slot, forced_charge=True) if i in forced else slot
        for i, slot in enumerate(problem.slots)
    )
    battery = problem.battery
    ceiling = battery.capacity_kwh * battery.maximum_soc_fraction
    above = battery.initial_kwh > ceiling + _TOL
    # The pack goes to 100 %, above a lower configured ceiling, and from then on can
    # only drain back under it at load pace. Before the first forced interval the
    # configured ceiling binds.
    first = 0 if above else min(forced)
    prices = [abs(s.buy_per_kwh) for s in slots] + [abs(s.sell_per_kwh) for s in slots]
    problem = replace(
        problem,
        slots=slots,
        balance_threshold_kwh=problem.balance_threshold_kwh or threshold_kwh,
        balance_lift_slots=tuple(
            sorted({*problem.balance_lift_slots, *range(first, len(slots))})
        ),
    )
    problem = replace(
        problem,
        night_targets=_targets(problem, runs, timedelta(minutes=hold_minutes)),
        night_shortfall_cost=100.0
        + 10.0 * max(prices) * max(1.0, problem.import_weight),
    )
    if 0 not in forced:
        return _ending_by(problem, problem.slots[min(forced)].start)
    # A carried commitment may ask for a discharge the window forbids.
    return replace(
        problem,
        initial_dispatch_mode=None,
        initial_dispatch_mode_since=None,
        initial_dispatch_released=False,
        initial_dispatch_reserve_hold=False,
        initial_battery_mode=None,
        initial_battery_mode_since=None,
    )
