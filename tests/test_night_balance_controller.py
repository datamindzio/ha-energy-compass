"""Night balancing rows in the native controller: no ceiling stop, outage first."""

from dataclasses import replace

import pytest
from deye_native_harness import Harness
from deye_oracle import P
from deye_oracle_v0137 import INPUTS

from custom_components.energy_compass import controller_profile as profile

CAPS = INPUTS | {"commissioned_battery_modes": ["Capacity", "Voltage"]}


def _site(operation="Voltage", *, volts="556", soc="100", **row):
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
    h.accept()
    return h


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
