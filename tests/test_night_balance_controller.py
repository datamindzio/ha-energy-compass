"""Night balancing rows in the native controller: no ceiling stop, outage first."""

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta

import pytest
from deye_native_harness import Harness
from deye_oracle import P
from deye_oracle_v0137 import INPUTS

from custom_components.energy_compass import controller_profile as profile
from custom_components.energy_compass.engine import night_balance
from custom_components.energy_compass.engine.models import (
    Battery,
    Problem,
    SiteLimits,
    Slot,
)
from custom_components.energy_compass.engine.optimize import solve

CAPS = INPUTS | {"commissioned_battery_modes": ["Capacity", "Voltage"]}


def _site(operation="Voltage", *, volts="556", soc="100", charge_kw=None, **row):
    h = Harness(CAPS)
    h.data[h.ctx["operation_entity"]]["state"] = operation
    h.data[h.ctx["voltage_entity"]]["state"] = volts
    h.data[h.ctx["soc_entity"]]["state"] = soc
    h.data[P]["attributes"]["intervals"][0].update(
        {
            "state": "CHARGE_GRID",
            "balance_hold": True,
            "night_balance": True,
            "charge_kwh": 0,
            "discharge_kwh": 0,
            "pv_kwh": 0,
            "load_kwh": 0.5,
            "curtail_kwh": 0,
            "end_soc_kwh": 24.75,
            **row,
        }
    )
    if charge_kw is not None:
        first = h.data[P]["attributes"]["intervals"][0]
        start, end = (datetime.fromisoformat(first[key]) for key in ("start", "end"))
        first["charge_kwh"] = charge_kw * (end - start).total_seconds() / 3600
    h.accept()
    return h


def _eta(h):
    return h.snapshot().controller["accepted"]["battery"]["eta_charge"]


def _decide(h, **changes):
    return profile.decide(replace(h.snapshot(), **changes), h.limits())


@pytest.mark.parametrize("operation", ["Voltage", "Capacity"])
def test_a_night_row_keeps_charging_past_the_grid_charge_ceiling(operation):
    h = _site(operation)
    decision = _decide(h)
    assert decision.valid, decision.reason_code
    assert not decision.target_reached
    desired = decision.desired
    assert desired[h.ctx["grid_entity"]] >= h.limits().balance_grid_current
    assert desired[h.ctx["charge_entity"]] > 0
    assert desired["select.inverter_deye_program_3_charging"] == "Grid"
    if operation == "Voltage":
        # Above the 55.2 V grid-charge ceiling, at the top of the approved range.
        assert desired["number.inverter_deye_program_3_voltage"] == 56.0
    else:
        assert desired["number.inverter_deye_program_3_soc"] == 100


def test_the_same_pack_in_an_ordinary_row_stops_at_the_ceiling():
    h = _site(balance_hold=False, night_balance=False)
    assert _decide(h).target_reached


def test_a_grid_outage_overrides_the_night_balance():
    h = _site()
    h.grid_outage = True
    decision = _decide(h)
    assert decision.state == "BACKUP"
    assert decision.desired[h.ctx["grid_entity"]] == 0
    assert decision.desired[h.ctx["discharge_entity"]] > 1


def test_switching_off_holds_until_the_new_plan_arrives():
    h = _site(volts="540", soc="80")
    decision = _decide(h, night_balancing_off=True)
    assert decision.valid, decision.reason_code
    assert decision.state == "HOLD"
    assert decision.desired[h.ctx["grid_entity"]] == 0


def test_the_switch_leaves_a_weekly_balance_row_alone():
    h = _site(night_balance=False)
    decision = _decide(h, night_balancing_off=True)
    assert decision.state == "CHARGE_GRID"
    assert not decision.target_reached


@pytest.mark.parametrize("operation", ["Voltage", "Capacity"])
def test_an_empty_pack_gets_the_planned_current_not_the_floor(operation):
    # 3 kW into a 510 V pack: about 5.8 A, above the 2 A floor.
    h = _site(operation, volts="510", soc="1", charge_kw=3.0, end_soc_kwh=3.2)
    decision = _decide(h)
    assert decision.valid, decision.reason_code
    grid = decision.desired[h.ctx["grid_entity"]]
    assert grid == pytest.approx(3000 * _eta(h) / 510, abs=1)
    assert grid > h.limits().balance_grid_current
    assert decision.desired["select.inverter_deye_program_3_charging"] == "Grid"


def test_a_charge_beyond_the_grid_limit_is_capped_by_the_maximum_grid_current():
    h = _site(volts="510", soc="1", charge_kwh=20.0, end_soc_kwh=20.2)
    limits = replace(h.limits(), max_grid_current=10)
    decision = profile.decide(h.snapshot(), limits)
    assert decision.desired[h.ctx["grid_entity"]] == 10


def test_the_top_keeps_the_balance_current():
    h = _site(charge_kwh=0)
    decision = _decide(h)
    assert decision.desired[h.ctx["grid_entity"]] == h.limits().balance_grid_current


def test_the_planner_rows_drive_the_controller():
    """Planner to controller: an empty pack at 22:00 gets a real charge current."""
    start = datetime(2026, 12, 5, 22, tzinfo=UTC)
    slots = tuple(
        Slot(start + timedelta(hours=i), start + timedelta(hours=i + 1), 1, 0, 0, 0.5)
        for i in range(8)
    )
    battery = Battery(24.0, 0.1, 1.0, 0.25, 3.2, 8, 1.0, 1.0, 0.0, True, False)
    problem = night_balance.apply(
        Problem(slots, SiteLimits(10, 15, 0, False), battery, "value", 0.0, (), "UTC"),
        start=time(22),
        end=time(6),
        threshold_kwh=23.76,
    )
    first = solve(problem, time_limit_s=30).flows[0]
    # The one-hour plan row's power, in the harness row whatever its length.
    h = _site(
        volts="510", soc="1", charge_kw=first.charge_kwh, end_soc_kwh=first.end_soc_kwh
    )
    decision = _decide(h)
    assert decision.desired[h.ctx["grid_entity"]] == pytest.approx(
        3200 * _eta(h) / 510, abs=1
    )
