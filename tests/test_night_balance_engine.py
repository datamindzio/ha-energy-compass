"""Nightly balancing in the planner: window membership and the forced plan."""

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.energy_compass.engine import night_balance
from custom_components.energy_compass.engine.models import (
    Battery,
    Problem,
    SiteLimits,
    Slot,
)
from custom_components.energy_compass.engine.optimize import solve

CAP = 25.0
WARSAW = ZoneInfo("Europe/Warsaw")
START, END = time(22), time(6)


def _slots(first, count, *, buy=None, load=1.0, minutes=60):
    step = timedelta(minutes=minutes)
    rows = []
    for index in range(count):
        at = first.astimezone(UTC) + index * step
        price = buy(index) if buy else 0.5
        rows.append(Slot(at, at + step, price, 0.1, 0.0, load * minutes / 60))
    return tuple(rows)


def _problem(slots, *, initial=10.0, timezone="UTC", **changes):
    battery = Battery(CAP, 0.1, 1.0, initial, 8, 8, 1.0, 1.0, 0.0, True, False)
    base = Problem(
        slots,
        SiteLimits(10, 15, 0, False),
        battery,
        "value",
        0.0,
        (),
        timezone,
        minimum_mode_minutes=60,
    )
    return replace(base, **changes) if changes else base


def _apply(problem, hold=60):
    return night_balance.apply(
        problem, start=START, end=END, hold_minutes=hold, threshold_kwh=0.99 * CAP
    )


def _local(problem):
    zone = ZoneInfo(problem.timezone)
    return [slot.start.astimezone(zone) for slot in problem.slots]


def _forced(problem):
    return [
        at.strftime("%d %H:%M")
        for at, slot in zip(_local(problem), problem.slots, strict=True)
        if slot.forced_charge
    ]


def test_window_crosses_midnight():
    problem = _apply(_problem(_slots(datetime(2026, 12, 5, 20, tzinfo=UTC), 12)))
    assert _forced(problem) == [
        "05 22:00",
        "05 23:00",
        "06 00:00",
        "06 01:00",
        "06 02:00",
        "06 03:00",
        "06 04:00",
        "06 05:00",
    ]
    # Full one hold before the window closes.
    assert [index for index, _ in problem.night_targets] == [8]


@pytest.mark.parametrize(
    ("day", "hours"),
    [
        # Spring forward: 02:00 does not exist, the window is 7 hours.
        (datetime(2026, 3, 28, 12, tzinfo=UTC), 7),
        # Fall back: 02:00 happens twice, the window is 9 hours.
        (datetime(2026, 10, 24, 12, tzinfo=UTC), 9),
    ],
)
def test_window_follows_local_time_across_dst(day, hours):
    problem = _apply(_problem(_slots(day, 24), timezone="Europe/Warsaw"))
    local = [
        at
        for at, slot in zip(_local(problem), problem.slots, strict=True)
        if slot.forced_charge
    ]
    assert len(local) == hours
    assert local[0].hour == 22 and local[-1].hour == 5
    assert all(at.hour >= 22 or at.hour < 6 for at in local)


def test_every_night_of_the_horizon_is_forced():
    problem = _apply(_problem(_slots(datetime(2026, 12, 5, 12, tzinfo=UTC), 48)))
    assert len(_forced(problem)) == 16
    assert len(problem.night_targets) == 2


def test_forced_plan_charges_to_full_and_never_discharges_in_window():
    # Expensive night, cheap day: without the switch the plan would not charge.
    slots = _slots(
        datetime(2026, 12, 5, 20, tzinfo=UTC),
        16,
        buy=lambda i: 1.5 if 2 <= i < 10 else 0.3,
    )
    normal = solve(_problem(slots), time_limit_s=30)
    assert max(flow.end_soc_kwh for flow in normal.flows[2:10]) < 0.99 * CAP

    problem = _apply(_problem(slots))
    plan = solve(problem, time_limit_s=30)
    night = plan.flows[2:10]
    assert all(flow.discharge_kwh <= 1e-6 for flow in night)
    # Full at 05:00 and held to 06:00; the house runs from the grid meanwhile.
    assert plan.flows[8].end_soc_kwh == pytest.approx(CAP, abs=1e-4)
    assert plan.flows[9].end_soc_kwh == pytest.approx(CAP, abs=1e-4)
    assert all(flow.grid_import_kwh >= 1.0 - 1e-6 for flow in night)
    # The forced charge is bought and paid for in the plan.
    assert plan.grid_cost > normal.grid_cost
    # After the window the plan starts from the full pack and uses it.
    assert sum(flow.discharge_kwh for flow in plan.flows[10:]) > 0


def test_forced_charge_ignores_grid_charge_setting_price_ceiling_and_budget():
    slots = _slots(datetime(2026, 12, 5, 22, tzinfo=UTC), 8)
    problem = _problem(
        slots,
        maximum_grid_charge_price=0.1,
        remaining_daily_throughput_kwh=(("2026-12-05", 0.0), ("2026-12-06", 0.0)),
    )
    problem = replace(
        problem, battery=replace(problem.battery, allow_grid_charge=False)
    )
    plan = solve(_apply(problem), time_limit_s=30)
    assert plan.flows[-1].end_soc_kwh == pytest.approx(CAP, abs=1e-4)


def test_full_above_a_lower_ceiling():
    problem = _problem(_slots(datetime(2026, 12, 5, 22, tzinfo=UTC), 12))
    problem = replace(
        problem, battery=replace(problem.battery, maximum_soc_fraction=0.9)
    )
    plan = solve(_apply(problem), time_limit_s=30)
    assert plan.flows[7].end_soc_kwh == pytest.approx(CAP, abs=1e-4)


def test_lower_ceiling_still_binds_before_the_first_window():
    # PV surplus in the late morning that the solver would store above the
    # ceiling if allowed: the lift starts only at the first forced slot.
    slots = tuple(
        replace(slot, pv_kwh=6.0) if index < 6 else slot
        for index, slot in enumerate(_slots(datetime(2026, 12, 5, 10, tzinfo=UTC), 24))
    )
    problem = _problem(slots)
    problem = replace(
        problem,
        site=SiteLimits(10, 15, 10, True),
        battery=replace(problem.battery, maximum_soc_fraction=0.9),
    )
    problem = _apply(problem)
    first = next(i for i, slot in enumerate(problem.slots) if slot.forced_charge)
    assert first == 12
    assert problem.balance_lift_slots == tuple(range(first, len(slots)))

    plan = solve(problem, time_limit_s=30)
    assert max(flow.end_soc_kwh for flow in plan.flows[:first]) <= 0.9 * CAP + 1e-4
    assert plan.flows[19].end_soc_kwh == pytest.approx(CAP, abs=1e-4)


def test_energy_already_above_the_ceiling_lifts_every_slot():
    problem = _problem(_slots(datetime(2026, 12, 5, 10, tzinfo=UTC), 24), initial=24.0)
    problem = replace(
        problem, battery=replace(problem.battery, maximum_soc_fraction=0.9)
    )
    assert _apply(problem).balance_lift_slots == tuple(range(24))


def test_unreachable_full_still_plans_as_much_as_possible():
    # One interval left of the window: 8 kWh is all the charger can add.
    problem = _problem(_slots(datetime(2026, 12, 6, 5, tzinfo=UTC), 6), initial=5.0)
    plan = solve(_apply(problem), time_limit_s=30)
    assert plan.flows[0].end_soc_kwh == pytest.approx(13.0, abs=1e-4)


def test_carried_discharge_commitment_does_not_block_the_window():
    slots = _slots(datetime(2026, 12, 5, 22, tzinfo=UTC), 8)
    problem = _problem(
        slots,
        initial_dispatch_mode="SELF_CONSUME",
        initial_dispatch_mode_since=slots[0].start - timedelta(minutes=10),
        initial_battery_mode="discharge",
        initial_battery_mode_since=slots[0].start - timedelta(minutes=10),
    )
    plan = solve(_apply(problem), time_limit_s=30)
    assert all(flow.discharge_kwh <= 1e-6 for flow in plan.flows)


@pytest.mark.parametrize("since_minutes", [5, 50])
def test_export_commitment_reaching_into_the_window_ends_where_it_opens(since_minutes):
    # The switch goes on while an export run is inside its minimum duration: the
    # run lasts up to the window instead of leaving the evening without a plan.
    first = datetime(2026, 12, 5, 21, 15, tzinfo=UTC)
    problem = _problem(
        _slots(first, 24, buy=lambda _: 1.0, minutes=15),
        initial=20.0,
        limit_export_to_pv=False,
        initial_dispatch_mode="DISCHARGE_GRID",
        initial_dispatch_mode_since=first - timedelta(minutes=since_minutes),
        initial_battery_mode="discharge",
        initial_battery_mode_since=first - timedelta(minutes=since_minutes),
    )
    problem = replace(
        problem,
        site=SiteLimits(10, 15, 10, True),
        battery=replace(problem.battery, allow_battery_export=True),
    )
    plan = solve(_apply(problem), time_limit_s=30)
    assert all(flow.grid_export_kwh > 0 for flow in plan.flows[:3])
    assert all(flow.discharge_kwh <= 1e-6 for flow in plan.flows[3:])


def test_commitment_over_before_the_window_keeps_its_clock():
    first = datetime(2026, 12, 5, 12, tzinfo=UTC)
    since = first - timedelta(minutes=5)
    problem = _apply(
        _problem(
            _slots(first, 24),
            initial_dispatch_mode="SELF_CONSUME",
            initial_dispatch_mode_since=since,
        )
    )
    assert problem.initial_dispatch_mode == "SELF_CONSUME"
    assert problem.initial_dispatch_mode_since == since


def test_horizon_ending_inside_a_window_asks_nothing_yet():
    problem = _apply(_problem(_slots(datetime(2026, 12, 5, 18, tzinfo=UTC), 6)))
    assert len(_forced(problem)) == 2
    assert problem.night_targets == ()
