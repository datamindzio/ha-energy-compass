"""A balance completes only on real top-of-charge evidence."""

from datetime import UTC, datetime, time, timedelta
from math import inf
from zoneinfo import ZoneInfo

import pytest

from custom_components.energy_compass.balance_evidence import (
    DISCHARGE_CURRENT_A,
    TAPER_CURRENT_A,
    balance_row_active,
    balance_run_end,
    follow_top,
    latch_from_store,
    latch_to_store,
    night_report,
    top_reading,
)
from custom_components.energy_compass.balance_tracker import (
    PAUSED,
    balance_settings,
    empty_state,
    observe,
    status,
    valid_state,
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
PLAN_GAP = timedelta(minutes=30)


def _at(minute):
    return START + timedelta(minutes=minute)


def _follow(samples, **options):
    """Feed (row_active, voltage, discharging, tapered) a minute apart."""
    state, latch = empty_state(), None
    for minute, sample in enumerate(samples):
        reading, latch = follow_top(
            latch, _at(minute), *sample, TOP, GAP, max_plan_gap=PLAN_GAP, **options
        )
        state = observe(state, reading, _at(minute), SETTINGS)
    return state, latch


CHARGING = (True, 553.0, False, False)
TAPERED = (True, 553.0, False, True)
RESTING = (True, 540.0, False, True)
SPIKE = (True, 539.0, True, False)
REPLANNING = (None, 540.0, False, True)
# Seven minutes at the top, the last two with the charge tapered off.
CUT_OFF = [CHARGING] * 5 + [TAPERED] * 3


@pytest.mark.parametrize("row_active", [True, None])
def test_a_latch_unobserved_beyond_the_gap_is_forgotten(row_active):
    """As after a long restart, whether or not a plan is back at the first tick."""
    _, latch = _follow(CUT_OFF)
    late = latch.seen_at + GAP + timedelta(seconds=1)
    _, kept = follow_top(
        latch, late, row_active, 540.0, False, True, TOP, GAP, max_plan_gap=PLAN_GAP
    )
    assert kept is None


def test_a_bms_cut_off_at_the_top_completes_on_the_relaxed_pack():
    state, _ = _follow(CUT_OFF + [(True, 538.0, False, True)] * 60)
    assert state["last_completed_at"] == _at(60).isoformat()


@pytest.mark.parametrize(
    "at_the_top",
    [
        # A cloud takes the charge away and the voltage with it.
        [CHARGING] * 10,
        # A minute of taper is no tail of the charge.
        [CHARGING] * 10 + [TAPERED] * 2,
        # Tapered, but not long enough at the top.
        [CHARGING] + [TAPERED] * 3,
        # The top was left in between.
        [TAPERED] * 4 + [(True, 549.0, False, False)] + [TAPERED] * 4,
    ],
    ids=["cloud dip", "short taper", "short dwell", "dwell broken"],
)
def test_no_cut_off_without_a_taper_after_a_dwell_at_the_top(at_the_top):
    state, latch = _follow(at_the_top + [RESTING] * 70)
    assert latch is None
    assert state["last_completed_at"] is None
    assert state["hold_started_at"] is None


def test_a_recharge_pulse_after_the_cut_off_keeps_counting():
    pulse = (True, 548.0, False, False)
    state, _ = _follow(CUT_OFF + [RESTING, pulse] * 35)
    assert state["last_completed_at"] is not None


# T-135, the live site, 12-09 to 12-13: the top is `balance_top_voltage` 552.
LIVE_TOP = 552.0
# The inverter holds its 55.2 V ceiling and pulses: the current never stays at or
# under the taper threshold for two minutes.
PULSES = [(552.0, -12.0), (556.0, -0.5), (558.0, -8.0), (553.0, -3.0), (552.0, -1.0)]


def _live(volts, amps):
    """A reading of the live site; a negative current charges the pack."""
    discharging = amps > DISCHARGE_CURRENT_A
    return True, volts, discharging, not discharging and amps >= -TAPER_CURRENT_A


def _night(at_the_top, after):
    """The minutes at the ceiling, then `after` as (volts, amps), a minute apart."""
    state, latch = empty_state(), None
    samples = [PULSES[minute % len(PULSES)] for minute in range(at_the_top)] + after
    for minute, sample in enumerate(samples):
        reading, latch = follow_top(
            latch, _at(minute), *_live(*sample), LIVE_TOP, GAP, max_plan_gap=PLAN_GAP
        )
        state = observe(state, reading, _at(minute), SETTINGS)
    return state, latch


REST = [(551.8, -0.4), (551.4, 0.0), (551.2, 0.3)] * 25


# Minutes from the first to the last reading at the top, both included.
NIGHTS = {"12-09": 18, "12-10": 16, "12-11": 17, "12-12": 16, "12-13": 17}


@pytest.mark.parametrize("night", NIGHTS)
def test_a_charger_stopping_at_its_voltage_ceiling_completes(night):
    state, latch = _night(NIGHTS[night], REST)
    assert latch.cut_off
    assert state["last_completed_at"] == _at(60).isoformat()


def test_a_last_pulse_just_under_the_ceiling_keeps_the_top():
    state, latch = _night(16, [(551.8, -5.0), (551.9, -3.0)] + REST)
    assert latch.cut_off
    assert state["last_completed_at"] is not None


@pytest.mark.parametrize(
    ("at_the_top", "after"),
    [
        (4, REST),
        (16, [(551.0, 9.0)] + REST),
        (16, [(545.0, 0.0)] * 70),
        (16, [(551.0, -5.0)] * 70),
    ],
    ids=["short dwell", "discharge", "rest too low", "still charging"],
)
def test_a_rest_under_the_top_that_is_no_charger_cut_off(at_the_top, after):
    state, latch = _night(at_the_top, after)
    assert latch is None or not latch.cut_off
    assert state["last_completed_at"] is None


def test_charging_below_the_top_does_not_count():
    reading, latch = follow_top(None, START, *CHARGING, TOP, GAP)
    assert reading == 100
    reading, latch = follow_top(latch, _at(1), True, 545.0, False, False, TOP, GAP)
    assert reading == -inf and latch is None


@pytest.mark.parametrize(
    ("percent", "rest", "completes"),
    [(0.95, 533.0, True), (0.95, 523.0, False), (0.97, 533.0, False)],
)
def test_the_rest_floor(percent, rest, completes):
    samples = CUT_OFF + [(True, rest, False, True)] * 60
    state, _ = _follow(samples, rest_fraction=percent)
    assert (state["last_completed_at"] is not None) is completes


def test_one_spike_pauses_the_hold_and_it_still_completes():
    samples = CUT_OFF + [RESTING] * 30 + [SPIKE] + [RESTING] * 30
    state, _ = _follow(samples[:61])
    assert state["last_completed_at"] is None
    state, _ = _follow(samples)
    # The minute of the spike does not count.
    assert state["last_completed_at"] == _at(61).isoformat()


def test_a_paused_hold_stands_still():
    state = observe(empty_state(), 100, START, SETTINGS)
    for minute in range(1, 60):
        state = observe(state, 100, _at(minute), SETTINGS)
    state = observe(state, PAUSED, _at(60), SETTINGS)
    assert valid_state(state)
    report = status(state, _at(65), SETTINGS)
    assert report["phase"] == "holding" and report["hold_progress_minutes"] == 59
    state = observe(state, 100, _at(61), SETTINGS)
    assert "paused_at" not in state
    assert state["last_completed_at"] == _at(61).isoformat()


@pytest.mark.parametrize(
    "broken",
    [
        [(False, 540.0, False, True)],
        [SPIKE] * 4,
        [(True, 523.0, False, True)],
        [(True, 523.0, True, False)],
    ],
    ids=["row ended", "lasting discharge", "below the floor", "sagging discharge"],
)
def test_the_latch_is_forgotten(broken):
    state, latch = _follow(CUT_OFF + [RESTING] + broken)
    assert latch is None
    assert state["hold_started_at"] is None
    state, _ = _follow(CUT_OFF + [RESTING] + broken + [RESTING] * 70)
    assert state["last_completed_at"] is None


def test_a_short_discharge_keeps_the_latch():
    state, latch = _follow(CUT_OFF + [RESTING] + [SPIKE] * 3 + [RESTING] * 70)
    assert latch.cut_off
    assert state["last_completed_at"] is not None


@pytest.mark.parametrize("row_active", [True, None], ids=["row", "replanning"])
def test_a_discharge_below_the_top_before_the_cut_off_forgets_the_top(row_active):
    dip = (row_active, 545.0, True, False)
    state, latch = _follow([CHARGING] * 4 + [dip])
    assert latch is None
    assert state["hold_started_at"] is None
    state, latch = _follow([CHARGING] * 4 + [dip] * 2 + [TAPERED] * 3)
    assert not latch.cut_off
    state, latch = _follow([CHARGING] * 4 + [dip] * 2 + [TAPERED] * 3 + [RESTING] * 70)
    assert latch is None
    assert state["last_completed_at"] is None


def test_a_discharge_at_the_top_pauses_and_restarts_the_dwell():
    spike = (True, 553.0, True, False)
    _, latch = _follow([CHARGING] * 4 + [spike])
    assert latch is not None and latch.top_since is None
    _, latch = _follow([CHARGING] * 4 + [spike] + [TAPERED] * 5)
    assert not latch.cut_off
    _, latch = _follow([CHARGING] * 4 + [spike] + [TAPERED] * 6)
    assert latch.cut_off


@pytest.mark.parametrize(
    "flicker",
    [[SPIKE, RESTING] * 3, [SPIKE, SPIKE, RESTING, SPIKE]],
    ids=["one on, one off", "two on, one off"],
)
def test_a_flickering_discharge_forgets_the_top(flicker):
    state, latch = _follow(CUT_OFF + [RESTING] + flicker)
    assert latch is None
    assert state["hold_started_at"] is None


def test_discharges_two_quiet_minutes_apart_only_pause():
    state, latch = _follow(CUT_OFF + [SPIKE, RESTING, RESTING] * 40)
    assert latch.cut_off
    assert state["last_completed_at"] is not None


def test_idle_below_a_top_never_seen_in_a_row_does_not_count():
    outside = (False, 553.0, False, True)
    state, latch = _follow([outside] * 10 + [RESTING] * 70)
    assert latch is None
    assert state["last_completed_at"] is None


def test_unknown_readings_keep_the_latch_only_up_to_the_gap():
    _, latch = _follow(CUT_OFF + [RESTING])
    at = latch.seen_at
    for unknown in ((True, None, False, True), (True, 540.0, None, None)):
        reading, kept = follow_top(latch, at + GAP, *unknown, TOP, GAP)
        assert reading is None and kept.cut_off
    reading, kept = follow_top(kept, at + GAP * 2, *RESTING, TOP, GAP)
    assert reading == -inf and kept is None


@pytest.mark.parametrize(("minutes", "kept"), [(25, True), (35, False)])
def test_a_missing_plan_keeps_the_latch_up_to_the_plan_gap(minutes, kept):
    _, latch = _follow(CUT_OFF + [RESTING] + [REPLANNING] * minutes)
    assert (latch is not None and latch.cut_off) is kept


def test_a_long_replanning_does_not_cost_the_balance():
    state, _ = _follow(CUT_OFF + [REPLANNING] * 15 + [RESTING] * 61)
    assert state["last_completed_at"] is not None


def test_the_latch_expires_with_the_run_of_balance_rows():
    _, latch = _follow(CUT_OFF + [RESTING], run_end=_at(20))
    assert latch.expires_at == _at(20)
    reading, latch = follow_top(latch, _at(20), *REPLANNING, TOP, GAP)
    assert reading == -inf and latch is None


def test_another_top_voltage_forgets_the_latch():
    _, latch = _follow(CUT_OFF)
    reading, latch = follow_top(latch, _at(8), *RESTING, TOP + 1, GAP)
    assert reading == -inf and latch is None


def test_the_latch_survives_the_store():
    _, latch = _follow(CUT_OFF + [RESTING], run_end=_at(500))
    assert latch_from_store(latch_to_store(latch)) == latch
    for raw in (None, {}, "x", {**latch_to_store(latch), "seen_at": "2026-12-05"}):
        assert latch_from_store(raw) is None
    assert latch_to_store(None) == {}


def test_run_end():
    def row(first, last, **extra):
        return _row(start=_at(first).isoformat(), end=_at(last).isoformat(), **extra)

    rows = [row(0, 60), row(60, 120), row(180, 240)]
    assert balance_run_end(rows, _at(5), night_balancing=False) == _at(120)
    assert balance_run_end(rows, _at(150), night_balancing=False) is None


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
