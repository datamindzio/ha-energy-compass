"""A balance completes only on real top-of-charge evidence."""

from datetime import UTC, datetime, time, timedelta
from math import inf
from zoneinfo import ZoneInfo

import pytest

from custom_components.energy_compass.balance_evidence import (
    TopLatch,
    balance_row_active,
    follow_top,
    night_report,
    restore_latch,
    stored_latch,
    top_reading,
)
from custom_components.energy_compass.balance_tracker import (
    balance_settings,
    empty_state,
    observe,
    status,
)

TOP = 551.5
SETTINGS = balance_settings({"balance_hold_minutes": 60})
# 2026-11-25 14:00 UTC: the incident's planned window.
START = datetime(2026, 11, 25, 14, 0, tzinfo=UTC)


def _run(samples):
    """Feed one (voltage, discharging) sample a minute into the tracker."""
    state = empty_state()
    for minute, (voltage, discharging) in enumerate(samples):
        reading = top_reading(True, voltage, discharging, TOP)
        state = observe(state, reading, START + timedelta(minutes=minute), SETTINGS)
    return state


def test_a_full_soc_with_a_sagging_idle_pack_never_completes():
    # SOC read 100 % for the whole hour, the voltage fell from 552 V to 533 V.
    samples = [(552 - minute * 19 / 90, False) for minute in range(90)]
    state = _run(samples)
    assert state["last_completed_at"] is None
    assert state["hold_started_at"] is None


def test_a_discharging_pack_never_completes():
    assert _run([(556.0, True)] * 90)["last_completed_at"] is None


def test_voltage_at_the_top_without_discharge_completes():
    state = _run([(TOP, False)] * 62)
    assert state["last_completed_at"] == (START + timedelta(minutes=60)).isoformat()


def test_one_discharging_minute_restarts_the_hold():
    state = _run([(556.0, False)] * 40 + [(556.0, True)] + [(556.0, False)] * 40)
    assert state["last_completed_at"] is None
    assert state["hold_started_at"] == (START + timedelta(minutes=41)).isoformat()


@pytest.mark.parametrize(
    ("reading", "expected"),
    [
        ((False, 560.0, False), -inf),
        ((True, 551.4, False), -inf),
        ((True, 560.0, True), -inf),
        ((True, None, False), None),
        ((True, 560.0, None), None),
        ((None, 560.0, False), None),
        ((True, 560.0, False), 100.0),
    ],
)
def test_reading(reading, expected):
    assert top_reading(*reading, TOP) == expected


def _row(**extra):
    return {
        "start": START.isoformat(),
        "end": (START + timedelta(hours=1)).isoformat(),
        "balance_hold": True,
        "state": "CHARGE_GRID",
        **extra,
    }


def test_row_in_force():
    inside = START + timedelta(minutes=5)
    assert balance_row_active([_row()], inside, night_balancing=False)
    assert not balance_row_active([_row()], START - timedelta(1), night_balancing=True)
    night = [_row(night_balance=True)]
    assert balance_row_active(night, inside, night_balancing=True)
    assert not balance_row_active(night, inside, night_balancing=False)


def test_only_charging_rows_are_evidence_eligible():
    inside = START + timedelta(minutes=5)
    assert balance_row_active([_row(state="CHARGE_PV")], inside, night_balancing=True)
    assert not balance_row_active([_row(state="HOLD")], inside, night_balancing=True)


GAP = timedelta(minutes=10)


def _follow(samples):
    """Feed (row_active, voltage, discharging, tapered) a minute apart."""
    state, latch = empty_state(), None
    for minute, sample in enumerate(samples):
        at = START + timedelta(minutes=minute)
        reading, latch = follow_top(latch, at, *sample, TOP, GAP)
        state = observe(state, reading, at, SETTINGS)
    return state, latch


CHARGING = (True, 553.0, False, False)
TAPERED = (True, 553.0, False, True)
RESTING = (True, 540.0, False, True)


def test_a_bms_cut_off_at_the_top_completes_on_the_relaxed_pack():
    state, _ = _follow([CHARGING] * 5 + [TAPERED] + [RESTING] * 60)
    assert state["last_completed_at"] == (START + timedelta(minutes=60)).isoformat()


def test_a_cut_off_between_two_readings_completes():
    # The current stops from charging within a minute: no tapered reading at the top.
    state, _ = _follow([CHARGING] * 5 + [RESTING] * 60)
    assert state["last_completed_at"] is not None


def test_a_recharge_pulse_after_the_cut_off_keeps_counting():
    pulse = (True, 548.0, False, False)
    state, _ = _follow([CHARGING, RESTING] + [RESTING, pulse] * 35)
    assert state["last_completed_at"] is not None


def test_charging_below_the_top_does_not_count_before_the_cut_off():
    reading, latch = follow_top(None, START, *CHARGING, TOP, GAP)
    assert reading == 100
    reading, latch = follow_top(latch, START, True, 545.0, False, False, TOP, GAP)
    assert reading == -inf
    assert latch is not None and not latch.cut_off


@pytest.mark.parametrize(
    "broken",
    [
        (False, 540.0, False, True),
        (True, 540.0, True, False),
        (True, 534.0, False, True),
    ],
    ids=["row ended", "discharging", "below the floor"],
)
def test_the_latch_is_forgotten(broken):
    state, latch = _follow([CHARGING, RESTING, broken])
    assert latch is None
    assert state["hold_started_at"] is None
    state, _ = _follow([CHARGING, RESTING, broken] + [RESTING] * 70)
    assert state["last_completed_at"] is None


def test_idle_below_a_top_never_seen_in_a_row_does_not_count():
    outside = (False, 553.0, False, True)
    state, latch = _follow([outside] * 3 + [RESTING] * 70)
    assert latch is None
    assert state["last_completed_at"] is None


def test_unknown_readings_keep_the_latch_only_up_to_the_gap():
    _, latch = _follow([CHARGING, RESTING])
    at = latch.seen_at
    for unknown in ((None, 540.0, False, True), (True, None, None, None)):
        reading, kept = follow_top(latch, at + GAP, *unknown, TOP, GAP)
        assert reading is None and kept == latch
    reading, kept = follow_top(latch, at + GAP * 2, *RESTING, TOP, GAP)
    assert reading == -inf and kept is None


@pytest.mark.parametrize("cut_off", [False, True])
def test_a_stored_latch_is_restored_up_to_the_gap(cut_off):
    latch = TopLatch(START, cut_off)
    assert restore_latch(stored_latch(latch), START + GAP, GAP) == latch
    late = START + GAP + timedelta(seconds=1)
    assert restore_latch(stored_latch(latch), late, GAP) is None


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "garbage",
        {},
        {"seen_at": START.isoformat()},
        {"seen_at": "not a time", "cut_off": True},
        {"seen_at": "2026-11-25T14:00:00", "cut_off": True},
        {"seen_at": 5, "cut_off": True},
        {"seen_at": START.isoformat(), "cut_off": "yes"},
        {"seen_at": (START + GAP).isoformat(), "cut_off": True},
    ],
)
def test_an_unreadable_or_future_latch_is_no_latch(raw):
    assert restore_latch(raw, START, GAP) is None


def test_a_completed_night_serves_the_weekly_balance():
    state = _run([(556.0, False)] * 62)
    assert status(state, START + timedelta(days=1), SETTINGS)["phase"] == "ok"


@pytest.mark.parametrize(
    ("now", "completed", "start", "active", "done"),
    [
        # Inside the window, completed at 02:00.
        ("2026-12-06T03:00", "2026-12-06T02:00", "05T22:00", True, True),
        # The next afternoon: the coming window is named, last night counts.
        ("2026-12-06T15:00", "2026-12-06T02:00", "06T22:00", False, True),
        # A completion of the night before does not count for this one.
        ("2026-12-06T23:00", "2026-12-06T02:00", "06T22:00", True, False),
        ("2026-12-06T15:00", "2026-12-05T14:00", "06T22:00", False, False),
    ],
)
def test_night_report(now, completed, start, active, done):
    zone = ZoneInfo("Europe/Warsaw")

    def local(text):
        return datetime.fromisoformat(text).replace(tzinfo=zone)

    report = night_report(
        local(now),
        zone,
        (time(22), time(6)),
        enabled=True,
        last_completed=local(completed).isoformat(),
    )
    assert report["night_window_start"].startswith(f"2026-12-{start}")
    assert report["night_window_active"] is active
    assert report["night_completed"] is done
