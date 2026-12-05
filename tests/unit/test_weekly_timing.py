"""C. Weekly signal / execution timing and D. fixed-horizon label timing.

All dates are in the synthetic ``autumn_2026_calendar`` (EDT, UTC-4 throughout):

    week of 08-31: Mon-Fri          week of 09-21: Mon-Thu, Fri 09-25 closes 13:00 ET
    week of 09-07: Mon holiday      week of 09-28: no sessions
    week of 09-14: Fri holiday      week of 10-05: Mon-Fri
                                    week of 10-12: Mon-Wed closed, Thu-Fri open
"""

from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from equity_research.calendar import (
    InsufficientCoverageError,
    NaiveTimestampError,
    ObservationTiming,
    PartialWeekError,
    ScheduleProvenance,
    SessionCalendar,
    TimingViolationError,
    UnresolvedScheduleError,
    UnscheduledClosureError,
    UnverifiedScheduleError,
    WeeklySignal,
    observation_timing,
    require_execution_after_decision,
    weekly_observation_timing,
    weekly_signal,
)
from equity_research.config import load_phase1_config
from support.synthetic_calendars import autumn_2026_calendar, ny, target, weekday_calendar

CAL = autumn_2026_calendar()
BASE = load_phase1_config(Path(__file__).resolve().parents[2] / "configs" / "phase1" / "base.yaml")
TARGET = BASE.primary_target
EVENING = timedelta(hours=2, minutes=30)  # an arbitrary, explicitly chosen decision lag


def utc(y: int, m: int, d: int, hh: int, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=UTC)


def timing_for(week_day: date, after_close: timedelta = EVENING) -> ObservationTiming:
    signal = weekly_signal(CAL, week_day)
    assert signal is not None
    return observation_timing(CAL, signal, signal.signal_boundary + after_close, TARGET)


def test_implemented_conventions_match_frozen_config() -> None:
    assert BASE.timing.market_timezone == "America/New_York"
    assert BASE.timing.signal_time == "after_regular_close"
    assert BASE.timing.execution_time == "next_regular_session_open"
    assert BASE.rebalance.signal_session == "final_regular_session_of_week"
    assert TARGET.horizon_sessions == 5


# -- C. weekly signal and execution ----------------------------------------------------------


def test_normal_friday_signal_and_monday_holiday_execution() -> None:
    t = timing_for(date(2026, 9, 2))
    assert t.signal_session.session_date == date(2026, 9, 4)
    assert t.signal_boundary == utc(2026, 9, 4, 20)  # 16:00 ET
    assert t.decision_timestamp == utc(2026, 9, 4, 22, 30)
    # Mon 09-07 is a holiday, so execution is Tuesday's open.
    assert t.execution_session.session_date == date(2026, 9, 8)
    assert t.execution_timestamp == utc(2026, 9, 8, 13, 30)  # 09:30 ET


def test_thursday_signal_when_friday_is_a_holiday() -> None:
    t = timing_for(date(2026, 9, 14))
    assert t.signal_session.session_date == date(2026, 9, 17)
    assert t.execution_session.session_date == date(2026, 9, 21)


def test_friday_early_close_signal_boundary() -> None:
    signal = weekly_signal(CAL, date(2026, 9, 21))
    assert signal is not None
    assert signal.signal_boundary == utc(2026, 9, 25, 17)  # the actual 13:00 ET close
    at_close = observation_timing(CAL, signal, utc(2026, 9, 25, 17), TARGET)
    assert at_close.decision_timestamp == signal.signal_boundary
    with pytest.raises(TimingViolationError, match="precedes"):
        observation_timing(CAL, signal, ny(date(2026, 9, 25), time(12, 59)), TARGET)
    # 13:30 ET is after the actual early close. A hard-coded 16:00 close would reject it.
    early = observation_timing(CAL, signal, ny(date(2026, 9, 25), time(13, 30)), TARGET)
    assert early.decision_timestamp == utc(2026, 9, 25, 17, 30)
    # The following week is empty, so execution waits for Mon 10-05.
    assert at_close.execution_session.session_date == date(2026, 10, 5)


def test_decision_is_explicit_and_distinct_from_close() -> None:
    signal = weekly_signal(CAL, date(2026, 9, 2))
    assert signal is not None
    late = observation_timing(CAL, signal, ny(date(2026, 9, 6), time(20)), TARGET)
    assert late.decision_timestamp > late.signal_boundary
    with pytest.raises(NaiveTimestampError):
        observation_timing(CAL, signal, datetime(2026, 9, 4, 18, 30), TARGET)


def test_decision_before_close_rejected() -> None:
    signal = weekly_signal(CAL, date(2026, 9, 2))
    assert signal is not None
    with pytest.raises(TimingViolationError, match="precedes"):
        observation_timing(CAL, signal, signal.signal_boundary - timedelta(microseconds=1), TARGET)


def test_decision_at_or_after_next_open_rejected() -> None:
    signal = weekly_signal(CAL, date(2026, 9, 2))
    assert signal is not None
    next_open = utc(2026, 9, 8, 13, 30)
    ok = observation_timing(CAL, signal, next_open - timedelta(microseconds=1), TARGET)
    assert ok.decision_timestamp < ok.execution_timestamp
    for decision in (next_open, next_open + timedelta(hours=1), next_open + timedelta(days=2)):
        with pytest.raises(TimingViolationError, match="not rescheduled"):
            observation_timing(CAL, signal, decision, TARGET)


def test_no_same_session_execution() -> None:
    t = timing_for(date(2026, 9, 2))
    with pytest.raises(TimingViolationError):
        ObservationTiming(
            signal=t.signal,
            decision_timestamp=t.decision_timestamp,
            execution_session=t.signal_session,  # same-session "execution"
            horizon_sessions=5,
            label_end_session=t.label_end_session,
        )
    with pytest.raises(TimingViolationError, match="strictly after"):
        require_execution_after_decision(t.execution_timestamp, t.execution_timestamp)


def test_empty_week_produces_no_signal() -> None:
    assert weekly_signal(CAL, date(2026, 9, 30)) is None
    assert weekly_observation_timing(CAL, date(2026, 9, 30), utc(2026, 10, 2, 22), TARGET) is None


def test_partial_week_produces_no_guess() -> None:
    cal = weekday_calendar(date(2026, 9, 2), date(2026, 9, 30))
    with pytest.raises(PartialWeekError):
        weekly_signal(cal, date(2026, 9, 4))


def test_unscheduled_closure_does_not_move_signal_with_hindsight() -> None:
    cal = weekday_calendar(
        date(2026, 8, 31), date(2026, 9, 27), unscheduled_closures=[date(2026, 9, 11)]
    )
    # The realized final session of the week is Thursday 09-10, but at Thursday's close a
    # Friday session was still scheduled. Selecting Thursday would use hindsight.
    with pytest.raises(UnscheduledClosureError, match="hindsight") as raised:
        weekly_signal(cal, date(2026, 9, 8))
    assert isinstance(raised.value, UnresolvedScheduleError)  # reported, never None
    with pytest.raises(UnscheduledClosureError):
        weekly_observation_timing(cal, date(2026, 9, 8), utc(2026, 9, 10, 23), TARGET)
    # A mid-week unscheduled closure does not affect the week's signal.
    mid = weekday_calendar(
        date(2026, 8, 31), date(2026, 9, 27), unscheduled_closures=[date(2026, 9, 9)]
    )
    signal = weekly_signal(mid, date(2026, 9, 8))
    assert signal is not None
    assert signal.signal_session.session_date == date(2026, 9, 11)


def test_signal_must_belong_to_the_calendar() -> None:
    other = weekday_calendar(date(2026, 8, 31), date(2026, 9, 27), early_closes={})
    signal = weekly_signal(other, date(2026, 9, 21))  # Fri 09-25 at 16:00 in `other`
    assert signal is not None
    with pytest.raises(TimingViolationError, match="final session of the week"):
        observation_timing(CAL, signal, signal.signal_boundary, TARGET)


def test_weekly_signal_rejects_session_from_another_week() -> None:
    s = CAL.session(date(2026, 9, 4))
    with pytest.raises(TimingViolationError, match="not in the week"):
        WeeklySignal(week_start=date(2026, 9, 7), signal_session=s)


def test_unexpected_closure_between_signal_and_execution_fails_closed() -> None:
    # Signal Fri 09-11, valid Friday-evening decision. Mon 09-14 was the scheduled next
    # session but closed unexpectedly; Tue 09-15 is the next *realized* session.
    unexpected = weekday_calendar(
        date(2026, 8, 31), date(2026, 9, 27), unscheduled_closures=[date(2026, 9, 14)]
    )
    signal = weekly_signal(unexpected, date(2026, 9, 9))
    assert signal is not None
    assert signal.signal_session.session_date == date(2026, 9, 11)
    decision = ny(date(2026, 9, 11), time(18, 30))
    with pytest.raises(UnscheduledClosureError, match="not shifted") as raised:
        observation_timing(unexpected, signal, decision, TARGET)
    assert isinstance(raised.value, UnresolvedScheduleError)
    with pytest.raises(UnscheduledClosureError):
        weekly_observation_timing(unexpected, date(2026, 9, 9), decision, TARGET)

    # Contrast: the same Monday as an ordinary, pre-announced holiday executes Tuesday.
    announced = weekday_calendar(date(2026, 8, 31), date(2026, 9, 27), holidays=[date(2026, 9, 14)])
    announced_signal = weekly_signal(announced, date(2026, 9, 9))
    assert announced_signal is not None
    t = observation_timing(announced, announced_signal, decision, TARGET)
    assert t.execution_session.session_date == date(2026, 9, 15)


def test_unexpected_closure_inside_label_window_keeps_realized_session_arithmetic() -> None:
    # Execution Mon 09-14; Wed 09-16 closes unexpectedly *after* execution. The label still
    # counts five realized sessions (15, 17, 18, 21, 22), and no error is raised.
    cal = weekday_calendar(
        date(2026, 8, 31), date(2026, 9, 27), unscheduled_closures=[date(2026, 9, 16)]
    )
    signal = weekly_signal(cal, date(2026, 9, 9))
    assert signal is not None
    t = observation_timing(cal, signal, ny(date(2026, 9, 11), time(18, 30)), TARGET)
    assert t.execution_session.session_date == date(2026, 9, 14)
    assert t.label_end_session.session_date == date(2026, 9, 22)
    assert t.label_end_session == cal.shift(date(2026, 9, 14), 5)


def test_factory_rejects_signal_that_is_not_the_final_session_of_its_week() -> None:
    wednesday = WeeklySignal(
        week_start=date(2026, 8, 31), signal_session=CAL.session(date(2026, 9, 2))
    )
    with pytest.raises(TimingViolationError, match="final session"):
        observation_timing(CAL, wednesday, wednesday.signal_boundary, TARGET)


# -- schedule provenance (amendment B) ----------------------------------------------------------


def unverified(cal: SessionCalendar) -> SessionCalendar:
    return SessionCalendar(
        cal.sessions, cal.coverage, schedule_provenance=ScheduleProvenance.UNVERIFIED
    )


def test_unverified_provenance_fails_closed_for_signal_selection() -> None:
    realized = unverified(CAL)
    # Realized-calendar arithmetic is unaffected...
    assert realized.next_session(date(2026, 9, 4)) == CAL.next_session(date(2026, 9, 4))
    assert realized.trailing_sessions(date(2026, 9, 8), 3) == CAL.trailing_sessions(
        date(2026, 9, 8), 3
    )
    # ...but no week, not even an empty one, yields a signal or a silent None.
    for day in (date(2026, 9, 2), date(2026, 9, 14), date(2026, 9, 30)):
        with pytest.raises(UnverifiedScheduleError) as raised:
            weekly_signal(realized, day)
        assert isinstance(raised.value, UnresolvedScheduleError)
    signal = weekly_signal(CAL, date(2026, 9, 2))
    assert signal is not None
    with pytest.raises(UnverifiedScheduleError):
        observation_timing(realized, signal, signal.signal_boundary, TARGET)


def test_schedule_provenance_must_be_declared_explicitly() -> None:
    with pytest.raises(TypeError):
        SessionCalendar(CAL.sessions, CAL.coverage)  # type: ignore[call-arg]  # pyright: ignore[reportCallIssue]
    with pytest.raises(TypeError, match="ScheduleProvenance"):
        SessionCalendar(CAL.sessions, CAL.coverage, schedule_provenance="closures_declared")  # type: ignore[arg-type]


# -- direct construction: intrinsic invariants -------------------------------------------------

VALID = timing_for(date(2026, 9, 2))  # signal Fri 09-04, execution Tue 09-08, end Tue 09-15


def direct(**overrides: Any) -> ObservationTiming:
    fields: dict[str, Any] = {
        "signal": VALID.signal,
        "decision_timestamp": VALID.decision_timestamp,
        "execution_session": VALID.execution_session,
        "horizon_sessions": VALID.horizon_sessions,
        "label_end_session": VALID.label_end_session,
    }
    return ObservationTiming(**{**fields, **overrides})


@pytest.mark.parametrize(
    "overrides",
    [
        {"decision_timestamp": VALID.signal_boundary - timedelta(microseconds=1)},
        {"decision_timestamp": VALID.execution_timestamp},
        {"decision_timestamp": VALID.execution_timestamp + timedelta(hours=1)},
        {"execution_session": VALID.signal_session},
        {"execution_session": CAL.session(date(2026, 9, 3))},
        {"label_end_session": VALID.execution_session},
        {"label_end_session": CAL.session(date(2026, 9, 4))},
        {"horizon_sessions": 0},
        {"horizon_sessions": -5},
        {"horizon_sessions": True},
        {"horizon_sessions": 5.0},
    ],
    ids=[
        "decision-before-boundary",
        "decision-at-execution",
        "decision-after-execution",
        "same-session-execution",
        "execution-before-signal",
        "label-end-at-execution",
        "label-end-before-execution",
        "zero-horizon",
        "negative-horizon",
        "bool-horizon",
        "float-horizon",
    ],
)
def test_direct_construction_enforces_intrinsic_invariants(overrides: dict[str, Any]) -> None:
    with pytest.raises(TimingViolationError):
        direct(**overrides)


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"decision_timestamp": datetime(2026, 9, 4, 18, 30)}, NaiveTimestampError),
        ({"decision_timestamp": date(2026, 9, 4)}, TypeError),
        ({"signal": VALID.signal_session}, TypeError),
        ({"execution_session": date(2026, 9, 8)}, TypeError),
        ({"label_end_session": None}, TypeError),
    ],
    ids=["naive-decision", "date-decision", "signal-type", "execution-type", "label-end-type"],
)
def test_direct_construction_rejects_invalid_types(
    overrides: dict[str, Any], error: type[Exception]
) -> None:
    with pytest.raises(error):
        direct(**overrides)


def test_weekly_signal_direct_construction_types() -> None:
    with pytest.raises(TypeError):
        WeeklySignal(
            week_start=datetime(2026, 8, 31, tzinfo=UTC), signal_session=VALID.signal_session
        )
    with pytest.raises(TypeError):
        WeeklySignal(week_start=date(2026, 8, 31), signal_session=date(2026, 9, 4))  # type: ignore[arg-type]


def test_direct_construction_cannot_check_calendar_adjacency() -> None:
    # Intrinsically valid, but not what the factory would produce: execution skips a
    # session, and the label end is not five sessions later. This is why research code must
    # use observation_timing(); the record alone cannot know the calendar.
    odd = direct(
        execution_session=CAL.session(date(2026, 9, 9)),
        label_end_session=CAL.session(date(2026, 9, 10)),
    )
    assert odd.decision_timestamp < odd.execution_timestamp < odd.label_end_timestamp
    assert odd != VALID


# -- D. label timing ---------------------------------------------------------------------------


def test_label_is_exactly_five_sessions_across_weekend_and_holiday() -> None:
    t = timing_for(date(2026, 9, 2))
    assert t.label_start_timestamp == t.execution_timestamp == utc(2026, 9, 8, 13, 30)
    # Tue 09-08 -> 09, 10, 11, (weekend) 14, 15.
    assert t.label_end_session.session_date == date(2026, 9, 15)
    assert t.label_end_timestamp == utc(2026, 9, 15, 13, 30)
    window = CAL.sessions_in_range(
        t.execution_session.session_date, t.label_end_session.session_date
    )
    assert len(window) == t.horizon_sessions + 1 == 6


def test_label_crosses_holiday_and_empty_week() -> None:
    t = timing_for(date(2026, 9, 14))  # execution Mon 09-21
    # 22, 23, 24, 25 (early close), then the closed week, then Mon 10-05.
    assert t.label_end_session.session_date == date(2026, 10, 5)
    t = timing_for(date(2026, 9, 21))  # execution Mon 10-05
    # 06, 07, 08, 09, then Mon-Wed closed, Thu 10-15.
    assert t.label_end_session.session_date == date(2026, 10, 15)


def test_overlapping_weekly_labels_around_monday_holiday() -> None:
    first = timing_for(date(2026, 9, 2))  # executes Tue 09-08 (Monday holiday)
    second = timing_for(date(2026, 9, 9))  # executes Mon 09-14
    assert CAL.shift(first.execution_session.session_date, 4) == second.execution_session
    assert first.label_end_timestamp > second.execution_timestamp  # the windows overlap
    assert first.horizon_sessions == second.horizon_sessions == 5


def test_label_horizon_independent_of_rebalance_interval() -> None:
    weeks = [date(2026, 9, 2), date(2026, 9, 9), date(2026, 9, 14), date(2026, 9, 21)]
    timings = [timing_for(w) for w in weeks]
    positions = {s.session_date: i for i, s in enumerate(CAL.sessions)}

    def pos(t: ObservationTiming, end: bool = False) -> int:
        s = t.label_end_session if end else t.execution_session
        return positions[s.session_date]

    # Executions: Tue 09-08, Mon 09-14, Mon 09-21, Mon 10-05. The Monday and Friday
    # holidays shorten two rebalance intervals to 4 sessions; the label stays at 5.
    rebalance_intervals = [pos(b) - pos(a) for a, b in pairwise(timings)]
    assert rebalance_intervals == [4, 4, 5]
    assert all(pos(t, end=True) - pos(t) == 5 for t in timings)


@pytest.mark.parametrize("horizon", [1, 2, 10])
def test_horizon_comes_from_target_spec(horizon: int) -> None:
    signal = weekly_signal(CAL, date(2026, 9, 2))
    assert signal is not None
    t = observation_timing(CAL, signal, signal.signal_boundary, target(horizon))
    assert t.label_end_session == CAL.shift(t.execution_session.session_date, horizon)


def test_missing_future_coverage_fails_explicitly() -> None:
    # Week of 10-05: executes Thu 10-15; only one later session is covered.
    with pytest.raises(InsufficientCoverageError, match="only 1"):
        timing_for(date(2026, 10, 7))
    # Week of 10-12: signal Fri 10-16, but no covered session to execute in.
    with pytest.raises(InsufficientCoverageError):
        timing_for(date(2026, 10, 14))


def test_timestamp_ordering_invariants_hold() -> None:
    for week in (date(2026, 9, 2), date(2026, 9, 9), date(2026, 9, 14), date(2026, 9, 21)):
        t = timing_for(week)
        assert t.signal_boundary <= t.decision_timestamp < t.execution_timestamp
        assert t.execution_timestamp == t.label_start_timestamp < t.label_end_timestamp
