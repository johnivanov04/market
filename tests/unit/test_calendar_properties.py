"""F. Hypothesis properties of calendar and timing arithmetic on random synthetic calendars."""

from datetime import date, datetime, timedelta

import pytest
from hypothesis import event, given
from hypothesis import strategies as st

from equity_research.calendar import (
    CoverageError,
    InsufficientCoverageError,
    ObservationTiming,
    SessionCalendar,
    TimingViolationError,
    TradingSession,
    observation_timing,
    week_start,
    weekly_signal,
)
from equity_research.config import DateInterval
from support.synthetic_calendars import DECLARED, session, synthetic_calendars, target

non_empty_calendars = synthetic_calendars(min_days=1).filter(lambda c: len(c.sessions) > 0)


def full_weeks(cal: SessionCalendar) -> list[date]:
    """Mondays of all weeks lying entirely inside coverage."""
    first = week_start(cal.coverage.start)
    if first < cal.coverage.start:
        first += timedelta(days=7)
    mondays: list[date] = []
    while first + timedelta(days=6) <= cal.coverage.end:
        mondays.append(first)
        first += timedelta(days=7)
    return mondays


def decision_between(data: st.DataObject, earliest: datetime, before: datetime) -> datetime:
    span = (before - earliest) // timedelta(microseconds=1)
    return earliest + timedelta(microseconds=data.draw(st.integers(0, span - 1)))


@given(cal=non_empty_calendars, data=st.data())
def test_shift_roundtrip_or_explicit_failure(cal: SessionCalendar, data: st.DataObject) -> None:
    n_sessions = len(cal.sessions)
    index = data.draw(st.integers(0, n_sessions - 1))
    n = data.draw(st.integers(-n_sessions - 2, n_sessions + 2))
    anchor = cal.sessions[index]
    if 0 <= index + n < n_sessions:
        moved = cal.shift(anchor.session_date, n)
        assert moved == cal.sessions[index + n]
        assert cal.shift(moved.session_date, -n) == anchor
    else:
        with pytest.raises(InsufficientCoverageError):
            cal.shift(anchor.session_date, n)


@given(cal=non_empty_calendars, data=st.data())
def test_trailing_lookback_is_exact_or_fails(cal: SessionCalendar, data: st.DataObject) -> None:
    index = data.draw(st.integers(0, len(cal.sessions) - 1))
    count = data.draw(st.integers(1, len(cal.sessions) + 3))
    through = cal.sessions[index].session_date
    if count <= index + 1:
        window = cal.trailing_sessions(through, count)
        assert window == cal.sessions[index + 1 - count : index + 1]
        assert len(window) == count
        assert window[-1].session_date == through
    else:
        with pytest.raises(InsufficientCoverageError):
            cal.trailing_sessions(through, count)


@given(cal=synthetic_calendars(), data=st.data())
def test_previous_next_are_strict_neighbours(cal: SessionCalendar, data: st.DataObject) -> None:
    span = (cal.coverage.end - cal.coverage.start).days
    day = cal.coverage.start + timedelta(days=data.draw(st.integers(0, span)))
    before = [s for s in cal.sessions if s.session_date < day]
    after = [s for s in cal.sessions if s.session_date > day]
    if before:
        assert cal.previous_session(day) == before[-1]
    else:
        with pytest.raises(InsufficientCoverageError):
            cal.previous_session(day)
    if after:
        assert cal.next_session(day) == after[0]
    else:
        with pytest.raises(InsufficientCoverageError):
            cal.next_session(day)


@given(cal=synthetic_calendars(min_days=7, max_days=70), data=st.data(), horizon=st.integers(1, 8))
def test_execution_follows_decision_and_label_is_exact(
    cal: SessionCalendar, data: st.DataObject, horizon: int
) -> None:
    positions = {s.session_date: i for i, s in enumerate(cal.sessions)}
    for monday in full_weeks(cal):
        signal = weekly_signal(cal, monday)
        week = [s for s in cal.sessions if monday <= s.session_date <= monday + timedelta(days=6)]
        if signal is None:
            assert week == []
            continue
        assert signal.signal_session == week[-1]
        # Decisions are drawn around the valid window [close, next open).
        decision = signal.signal_boundary + timedelta(
            minutes=data.draw(st.integers(-3 * 24 * 60, 5 * 24 * 60))
        )
        try:
            t = observation_timing(cal, signal, decision, target(horizon))
        except InsufficientCoverageError:
            continue
        except TimingViolationError:
            # Either before the close, or (with a next session known) at/after its open.
            if decision >= signal.signal_boundary:
                nxt = cal.next_session(signal.signal_session.session_date)
                assert decision >= nxt.regular_open
            continue
        event("valid timing computed")
        assert signal.signal_boundary <= t.decision_timestamp < t.execution_timestamp
        assert t.execution_timestamp == t.label_start_timestamp < t.label_end_timestamp
        exec_pos = positions[t.execution_session.session_date]
        assert exec_pos == positions[signal.signal_session.session_date] + 1
        assert positions[t.label_end_session.session_date] - exec_pos == horizon


@given(cal=synthetic_calendars(min_days=21, max_days=70), data=st.data())
def test_sessions_outside_calculation_interval_cannot_change_timing(
    cal: SessionCalendar, data: st.DataObject
) -> None:
    computed: list[tuple[date, ObservationTiming]] = []
    for monday in full_weeks(cal):
        signal = weekly_signal(cal, monday)
        if signal is None:
            continue
        try:
            nxt = cal.next_session(signal.signal_session.session_date)
            decision = decision_between(data, signal.signal_boundary, nxt.regular_open)
            computed.append((monday, observation_timing(cal, signal, decision, target(5))))
        except CoverageError:
            continue
    event("observations computed" if computed else "no observation computed")
    for monday, timing in computed:
        keep_from, keep_to = monday, timing.label_end_session.session_date
        # Perturb everything outside [week start, label end]: drop sessions at random and
        # add sessions on non-session days at random. Coverage is unchanged.
        existing = {s.session_date: s for s in cal.sessions}
        span = (cal.coverage.end - cal.coverage.start).days
        perturbed: list[TradingSession] = []
        for offset in range(span + 1):
            day = cal.coverage.start + timedelta(days=offset)
            if keep_from <= day <= keep_to:
                if day in existing:
                    perturbed.append(existing[day])
            elif data.draw(st.booleans()):
                perturbed.append(existing.get(day) or session(day))
        other = SessionCalendar(perturbed, cal.coverage, schedule_provenance=DECLARED)
        signal = weekly_signal(other, monday)
        assert signal is not None
        assert observation_timing(other, signal, timing.decision_timestamp, target(5)) == timing


@given(cal=non_empty_calendars, data=st.data())
def test_mutating_caller_inputs_does_not_alter_calendar(
    cal: SessionCalendar, data: st.DataObject
) -> None:
    sessions = list(cal.sessions)
    closures_source = [
        d
        for d in (cal.coverage.start + timedelta(days=i) for i in range(3))
        if cal.covers(d) and not cal.is_session(d)
    ]
    built = SessionCalendar(
        sessions,
        cal.coverage,
        schedule_provenance=DECLARED,
        unscheduled_closures=closures_source,
    )
    snapshot = (built.sessions, built.coverage, built.unscheduled_closures)
    action = data.draw(st.sampled_from(["clear", "reverse", "append", "replace"]))
    if action == "clear":
        sessions.clear()
    elif action == "reverse":
        sessions.reverse()
    elif action == "append":
        sessions.append(sessions[0])
    else:
        sessions[0] = session(cal.coverage.end + timedelta(days=30))
    closures_source.clear()
    assert (built.sessions, built.coverage, built.unscheduled_closures) == snapshot


def test_generator_input_is_consumed_once_into_owned_storage() -> None:
    days = [date(2026, 9, 8), date(2026, 9, 9)]
    built = SessionCalendar(
        (session(d) for d in days),
        DateInterval(start=days[0], end=days[-1]),
        schedule_provenance=DECLARED,
    )
    assert [s.session_date for s in built.sessions] == days
