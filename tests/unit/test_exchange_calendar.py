"""B. Calendar construction, coverage and session arithmetic on synthetic calendars."""

from datetime import date, time, timedelta

import pytest

from equity_research.calendar import (
    InsufficientCoverageError,
    InvalidCalendarError,
    NotATradingSessionError,
    OutsideCoverageError,
    PartialWeekError,
    SessionCalendar,
    TradingSession,
    week_start,
)
from equity_research.config import DateInterval
from support.synthetic_calendars import DECLARED, autumn_2026_calendar, session, weekday_calendar

CAL = autumn_2026_calendar()  # see tests/support/synthetic_calendars.py


def dates_of(sessions: tuple[TradingSession, ...]) -> list[date]:
    return [s.session_date for s in sessions]


# -- construction ------------------------------------------------------------------------


def test_duplicate_session_dates_rejected() -> None:
    d = date(2026, 9, 8)
    with pytest.raises(InvalidCalendarError, match="duplicate"):
        SessionCalendar(
            [session(d), session(d)], DateInterval(start=d, end=d), schedule_provenance=DECLARED
        )
    with pytest.raises(InvalidCalendarError, match="duplicate"):
        SessionCalendar(
            [session(d), session(d, open_at=time(10))],
            DateInterval(start=d, end=d),
            schedule_provenance=DECLARED,
        )


def test_unordered_sessions_rejected() -> None:
    a, b = date(2026, 9, 8), date(2026, 9, 9)
    with pytest.raises(InvalidCalendarError, match="ascending"):
        SessionCalendar(
            [session(b), session(a)], DateInterval(start=a, end=b), schedule_provenance=DECLARED
        )


def test_sessions_outside_coverage_rejected() -> None:
    a, b = date(2026, 9, 8), date(2026, 9, 9)
    with pytest.raises(InvalidCalendarError, match="outside coverage"):
        SessionCalendar(
            [session(a), session(b)], DateInterval(start=a, end=a), schedule_provenance=DECLARED
        )


def test_non_session_inputs_rejected() -> None:
    d = date(2026, 9, 8)
    with pytest.raises(TypeError):
        SessionCalendar([d], DateInterval(start=d, end=d), schedule_provenance=DECLARED)  # type: ignore[list-item]
    with pytest.raises(TypeError):
        SessionCalendar([], (d, d), schedule_provenance=DECLARED)  # type: ignore[arg-type]


def test_invalid_unscheduled_closures_rejected() -> None:
    a, b = date(2026, 9, 8), date(2026, 9, 9)
    cov = DateInterval(start=a, end=b)
    with pytest.raises(InvalidCalendarError, match="unscheduled"):
        SessionCalendar(
            [session(a)], cov, schedule_provenance=DECLARED, unscheduled_closures=[a]
        )  # a session date
    with pytest.raises(InvalidCalendarError, match="unscheduled"):
        SessionCalendar(
            [session(a)],
            cov,
            schedule_provenance=DECLARED,
            unscheduled_closures=[date(2026, 9, 10)],
        )


def test_calendar_is_immutable() -> None:
    with pytest.raises(AttributeError, match="immutable"):
        CAL._sessions = ()  # type: ignore[misc]  # pyright: ignore[reportAttributeAccessIssue]
    with pytest.raises(AttributeError, match="immutable"):
        del CAL._coverage  # pyright: ignore[reportPrivateUsage]
    assert isinstance(CAL.sessions, tuple)


def test_empty_calendar_is_valid_and_answers_only_within_coverage() -> None:
    sat, sun = date(2026, 9, 12), date(2026, 9, 13)
    cal = SessionCalendar([], DateInterval(start=sat, end=sun), schedule_provenance=DECLARED)
    assert not cal.is_session(sat)
    with pytest.raises(InsufficientCoverageError):
        cal.next_session(sat)


# -- membership and coverage --------------------------------------------------------------


def test_weekend_and_holiday_are_non_sessions_within_coverage() -> None:
    assert CAL.is_session(date(2026, 9, 4))
    assert not CAL.is_session(date(2026, 9, 5))  # Saturday
    assert not CAL.is_session(date(2026, 9, 7))  # Monday holiday
    with pytest.raises(NotATradingSessionError):
        CAL.session(date(2026, 9, 7))


@pytest.mark.parametrize("day", [date(2026, 8, 30), date(2026, 10, 19), date(2027, 1, 4)])
def test_outside_coverage_is_unknown_not_a_holiday(day: date) -> None:
    assert not CAL.covers(day)
    for query in (CAL.is_session, CAL.session, CAL.previous_session, CAL.next_session):
        with pytest.raises(OutsideCoverageError):
            query(day)


def test_coverage_boundaries_are_inclusive() -> None:
    assert CAL.covers(date(2026, 8, 31))
    assert CAL.covers(date(2026, 10, 18))
    assert CAL.is_session(date(2026, 8, 31))


# -- previous / next -----------------------------------------------------------------------


def test_consecutive_sessions() -> None:
    assert CAL.next_session(date(2026, 9, 1)).session_date == date(2026, 9, 2)
    assert CAL.previous_session(date(2026, 9, 2)).session_date == date(2026, 9, 1)


def test_previous_and_next_are_strict_and_accept_non_session_days() -> None:
    # Over a weekend plus a Monday holiday.
    assert CAL.next_session(date(2026, 9, 4)).session_date == date(2026, 9, 8)
    assert CAL.next_session(date(2026, 9, 5)).session_date == date(2026, 9, 8)
    assert CAL.next_session(date(2026, 9, 7)).session_date == date(2026, 9, 8)
    assert CAL.previous_session(date(2026, 9, 8)).session_date == date(2026, 9, 4)
    assert CAL.previous_session(date(2026, 9, 7)).session_date == date(2026, 9, 4)


def test_friday_holiday_and_multi_week_closure() -> None:
    assert CAL.next_session(date(2026, 9, 17)).session_date == date(2026, 9, 21)
    # Fri 09-25 -> the closed week 09-28..10-02 -> Mon 10-05.
    assert CAL.next_session(date(2026, 9, 25)).session_date == date(2026, 10, 5)
    # Fri 10-09 -> Mon..Wed closed -> Thu 10-15.
    assert CAL.next_session(date(2026, 10, 9)).session_date == date(2026, 10, 15)
    assert CAL.previous_session(date(2026, 10, 15)).session_date == date(2026, 10, 9)


def test_no_neighbour_within_coverage_is_insufficient_coverage() -> None:
    with pytest.raises(InsufficientCoverageError):
        CAL.previous_session(date(2026, 8, 31))
    with pytest.raises(InsufficientCoverageError):
        CAL.next_session(date(2026, 10, 16))  # Fri: last session in coverage


# -- shifting -------------------------------------------------------------------------------


def test_shift_forward_and_backward() -> None:
    fri = date(2026, 9, 4)
    assert CAL.shift(fri, 0).session_date == fri
    assert CAL.shift(fri, 1).session_date == date(2026, 9, 8)
    assert CAL.shift(fri, 5).session_date == date(2026, 9, 14)
    assert CAL.shift(date(2026, 9, 14), -5).session_date == fri
    assert CAL.shift(date(2026, 9, 25), 1).session_date == date(2026, 10, 5)


def test_shift_requires_session_anchor_and_coverage() -> None:
    with pytest.raises(NotATradingSessionError):
        CAL.shift(date(2026, 9, 7), 1)
    with pytest.raises(InsufficientCoverageError, match="only 1"):
        CAL.shift(date(2026, 10, 15), 2)
    with pytest.raises(InsufficientCoverageError):
        CAL.shift(date(2026, 9, 1), -2)
    with pytest.raises(TypeError):
        CAL.shift(date(2026, 9, 1), True)


# -- ranges and lookbacks ---------------------------------------------------------------


def test_sessions_in_range_is_closed_interval() -> None:
    got = CAL.sessions_in_range(date(2026, 9, 4), date(2026, 9, 9))
    assert dates_of(got) == [date(2026, 9, 4), date(2026, 9, 8), date(2026, 9, 9)]
    assert CAL.sessions_in_range(date(2026, 9, 28), date(2026, 10, 4)) == ()
    with pytest.raises(ValueError, match="after end"):
        CAL.sessions_in_range(date(2026, 9, 9), date(2026, 9, 4))
    with pytest.raises(OutsideCoverageError):
        CAL.sessions_in_range(date(2026, 9, 1), date(2026, 10, 30))


def test_trailing_sessions_exact_and_inclusive() -> None:
    got = CAL.trailing_sessions(date(2026, 9, 8), 3)
    assert dates_of(got) == [date(2026, 9, 3), date(2026, 9, 4), date(2026, 9, 8)]


def test_trailing_sessions_never_truncates() -> None:
    # 5 sessions exist from coverage start through Fri 2026-09-04.
    assert len(CAL.trailing_sessions(date(2026, 9, 4), 5)) == 5
    with pytest.raises(InsufficientCoverageError, match="only 5"):
        CAL.trailing_sessions(date(2026, 9, 4), 6)
    with pytest.raises(ValueError, match=">= 1"):
        CAL.trailing_sessions(date(2026, 9, 4), 0)
    with pytest.raises(NotATradingSessionError):
        CAL.trailing_sessions(date(2026, 9, 5), 1)


# -- weeks -------------------------------------------------------------------------------


def test_week_start_is_monday() -> None:
    assert week_start(date(2026, 9, 6)) == date(2026, 8, 31)  # Sunday belongs to that week
    assert week_start(date(2026, 9, 7)) == date(2026, 9, 7)


def test_final_session_of_week() -> None:
    assert CAL.final_session_of_week(date(2026, 9, 1)) == CAL.session(date(2026, 9, 4))
    assert CAL.final_session_of_week(date(2026, 9, 20)) == CAL.session(date(2026, 9, 17))
    assert CAL.final_session_of_week(date(2026, 9, 30)) is None  # empty week


def test_partial_weeks_at_coverage_boundaries() -> None:
    # Coverage starts on a Wednesday and ends on a Friday: both edge weeks are partial,
    # even though each contains sessions.
    cal = weekday_calendar(date(2026, 9, 2), date(2026, 9, 18))
    for day in (date(2026, 9, 2), date(2026, 9, 4), date(2026, 9, 14), date(2026, 9, 18)):
        with pytest.raises(PartialWeekError):
            cal.final_session_of_week(day)
    assert cal.final_session_of_week(date(2026, 9, 9)) == cal.session(date(2026, 9, 11))


def test_year_boundary() -> None:
    cal = weekday_calendar(
        date(2026, 12, 21), date(2027, 1, 17), holidays=[date(2026, 12, 25), date(2027, 1, 1)]
    )
    assert cal.next_session(date(2026, 12, 31)).session_date == date(2027, 1, 4)
    assert cal.shift(date(2026, 12, 31), -1).session_date == date(2026, 12, 30)
    assert cal.final_session_of_week(date(2027, 1, 1)) == cal.session(date(2026, 12, 31))
    assert week_start(date(2027, 1, 3)) == date(2026, 12, 28)


def test_leap_day() -> None:
    cal = weekday_calendar(date(2028, 2, 21), date(2028, 3, 5))
    assert cal.is_session(date(2028, 2, 29))
    assert cal.shift(date(2028, 2, 28), 1).session_date == date(2028, 2, 29)
    assert cal.shift(date(2028, 2, 28), 2).session_date == date(2028, 3, 1)
    assert cal.final_session_of_week(date(2028, 2, 29)) == cal.session(date(2028, 3, 3))


@pytest.mark.parametrize(
    ("start", "end", "transition"),
    [
        (date(2026, 3, 2), date(2026, 3, 15), date(2026, 3, 8)),
        (date(2026, 10, 26), date(2026, 11, 8), date(2026, 11, 1)),
    ],
    ids=["spring-forward", "fall-back"],
)
def test_dst_transitions_do_not_disturb_arithmetic(
    start: date, end: date, transition: date
) -> None:
    cal = weekday_calendar(start, end)
    fri_before = transition - timedelta(days=2)
    mon_after = transition + timedelta(days=1)
    assert cal.next_session(fri_before).session_date == mon_after
    assert cal.shift(mon_after, -1).session_date == fri_before
    # 09:30 ET on both sides; the UTC gap between the two opens is 3 days -/+ 1 hour.
    gap = cal.session(mon_after).regular_open - cal.session(fri_before).regular_open
    assert gap in {timedelta(days=3, hours=-1), timedelta(days=3, hours=1)}
    assert all(s.regular_open_local.time() == time(9, 30) for s in cal.sessions)
