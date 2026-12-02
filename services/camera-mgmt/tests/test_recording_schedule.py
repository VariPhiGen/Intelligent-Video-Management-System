"""Recording schedules — services/schedule.py, the one evaluator behind "should
this camera record right now?" for the NVR sync, the camera status and
time-lapse.

A pure function with an explicit clock, so every case is a fixed wall-clock
moment. What these pin:

  * no schedule (None or {}) records 24/7;
  * weekly days are ISO weekdays (0=Monday), monthly days are days of the month;
  * a window is [start, end): the start minute records, the end minute does not;
  * "24:00" ends at midnight, and 00:00-24:00 is the whole day;
  * end <= start wraps past midnight onto the NEXT day, across a week boundary
    (Sunday into Monday) and a month boundary (the 31st into the 1st) too;
  * any one matching rule is enough;
  * a schedule that cannot be evaluated records 24/7 and logs that it did —
    for an NVR, silently losing footage is the worse failure.

Run (from services/camera-mgmt): python -m pytest tests -q
"""
from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import pytest
from structlog.testing import capture_logs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.services.schedule import is_active  # noqa: E402

MON, TUE, SUN = 0, 1, 6


def at(stamp: str) -> datetime:
    """A server-local wall-clock moment, the clock the evaluator reads."""
    return datetime.fromisoformat(stamp)


def weekly(*rules: dict) -> dict:
    return {"mode": "weekly", "rules": list(rules)}


def monthly(*rules: dict) -> dict:
    return {"mode": "monthly", "rules": list(rules)}


def test_the_dates_below_fall_on_the_weekdays_they_claim():
    # Every weekly case leans on these; a wrong one would make them vacuous.
    assert at("2026-11-23T00:00").weekday() == MON
    assert at("2026-11-24T00:00").weekday() == TUE
    assert at("2026-11-29T00:00").weekday() == SUN


@pytest.mark.parametrize("schedule", [None, {}])
def test_no_schedule_records_around_the_clock(schedule):
    assert is_active(schedule, at("2026-11-23T03:17")) is True


# ── Same-day windows ─────────────────────────────────────────────────────────

OFFICE = weekly({"days": [MON], "start": "09:00", "end": "17:00"})


@pytest.mark.parametrize("stamp, expected", [
    ("2026-11-23T08:59", False),   # a minute early
    ("2026-11-23T09:00", True),    # the start minute records
    ("2026-11-23T16:59", True),
    ("2026-11-23T17:00", False),   # the end minute does not
    ("2026-11-24T12:00", False),   # right time, wrong day
])
def test_a_window_is_start_inclusive_end_exclusive(stamp, expected):
    assert is_active(OFFICE, at(stamp)) is expected


def test_a_full_day_rule_covers_both_ends_of_the_day():
    rule = weekly({"days": [MON], "start": "00:00", "end": "24:00"})
    assert is_active(rule, at("2026-11-23T00:00")) is True
    assert is_active(rule, at("2026-11-23T23:59")) is True
    assert is_active(rule, at("2026-11-24T00:00")) is False


def test_missing_start_and_end_default_to_the_whole_day():
    # The validator fills these in; the evaluator must agree with it.
    rule = weekly({"days": [MON]})
    assert is_active(rule, at("2026-11-23T00:00")) is True
    assert is_active(rule, at("2026-11-23T23:59")) is True
    assert is_active(rule, at("2026-11-24T00:00")) is False


# ── Overnight windows ────────────────────────────────────────────────────────

NIGHTS = weekly({"days": [MON], "start": "22:00", "end": "06:00"})


@pytest.mark.parametrize("stamp, expected", [
    ("2026-11-23T21:59", False),
    ("2026-11-23T22:00", True),    # Monday evening, on the rule's day
    ("2026-11-23T23:59", True),
    ("2026-11-24T00:00", True),    # Tuesday morning: Monday's night carries over
    ("2026-11-24T05:59", True),
    ("2026-11-24T06:00", False),
    ("2026-11-23T03:00", False),   # Monday's early hours belong to SUNDAY's night
    ("2026-11-24T23:00", False),   # Tuesday evening is not a Monday night
])
def test_an_overnight_window_wraps_into_the_next_day(stamp, expected):
    assert is_active(NIGHTS, at(stamp)) is expected


def test_a_sunday_night_wraps_into_monday_morning():
    rule = weekly({"days": [SUN], "start": "20:00", "end": "02:00"})
    assert is_active(rule, at("2026-11-29T21:00")) is True     # Sunday
    assert is_active(rule, at("2026-11-30T01:30")) is True     # Monday
    assert is_active(rule, at("2026-11-30T02:00")) is False


def test_a_month_end_night_wraps_into_the_first():
    rule = monthly({"days": [31], "start": "22:00", "end": "02:00"})
    assert is_active(rule, at("2027-01-31T23:00")) is True
    assert is_active(rule, at("2027-02-01T01:00")) is True
    assert is_active(rule, at("2027-02-01T02:00")) is False


# ── Monthly days ─────────────────────────────────────────────────────────────

def test_monthly_days_are_days_of_the_month_not_weekdays():
    rule = monthly({"days": [1, 15], "start": "00:00", "end": "24:00"})
    assert is_active(rule, at("2026-12-01T10:00")) is True
    assert is_active(rule, at("2026-12-15T10:00")) is True
    # 2026-12-02 is a Wednesday (weekday 2); neither 1 nor 15 may match it
    # by being read as a weekday.
    assert is_active(rule, at("2026-12-02T10:00")) is False


def test_a_31st_rule_does_not_record_in_a_30_day_month():
    # Documented behaviour, not a fallback: there is no 31 November, and the
    # 30th is not substituted for it.
    rule = monthly({"days": [31], "start": "00:00", "end": "24:00"})
    assert is_active(rule, at("2026-11-30T12:00")) is False
    assert is_active(rule, at("2026-12-01T12:00")) is False


# ── Several rules ────────────────────────────────────────────────────────────

def test_any_matching_rule_is_enough():
    schedule = weekly(
        {"days": [MON], "start": "09:00", "end": "12:00"},
        {"days": [MON], "start": "14:00", "end": "17:00"},
    )
    assert is_active(schedule, at("2026-11-23T10:00")) is True
    assert is_active(schedule, at("2026-11-23T15:00")) is True
    assert is_active(schedule, at("2026-11-23T13:00")) is False   # the gap


# ── Fail-open ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("schedule", [
    {"rules": [{"days": [MON]}]},                                # no mode
    {"mode": "daily", "rules": [{"days": [MON]}]},               # unknown mode
    {"mode": "weekly", "rules": []},                             # no rules
    {"mode": "weekly"},                                          # rules missing
    weekly({"start": "09:00", "end": "17:00"}),                  # rule without days
    weekly({"days": None, "start": "09:00", "end": "17:00"}),    # days not a list
    weekly({"days": [MON], "start": "9am", "end": "17:00"}),     # unparseable time
    ["not", "a", "schedule"],                                    # wrong shape entirely
], ids=["no-mode", "unknown-mode", "empty-rules", "no-rules", "no-days",
        "days-none", "bad-time", "not-a-dict"])
def test_a_schedule_that_cannot_be_evaluated_records_and_says_so(schedule):
    # Tuesday 03:00 is outside every window above, so True can only come from
    # failing open.
    with capture_logs() as logs:
        assert is_active(schedule, at("2026-11-24T03:00")) is True
    assert [e["event"] for e in logs] == ["schedule.malformed_failing_open"]
    assert logs[0]["log_level"] == "warning"


def test_one_bad_rule_fails_the_whole_schedule_open():
    # The good rule alone would say "not now". The bad rule after it cannot be
    # read, and an NVR that cannot tell must record rather than guess.
    schedule = weekly(
        {"days": [MON], "start": "09:00", "end": "17:00"},
        {"days": [MON], "start": "late", "end": "17:00"},
    )
    with capture_logs() as logs:
        assert is_active(schedule, at("2026-11-24T03:00")) is True
    assert [e["event"] for e in logs] == ["schedule.malformed_failing_open"]


def test_a_valid_schedule_logs_nothing():
    with capture_logs() as logs:
        assert is_active(OFFICE, at("2026-11-23T10:00")) is True
        assert is_active(OFFICE, at("2026-11-23T20:00")) is False
    assert logs == []
