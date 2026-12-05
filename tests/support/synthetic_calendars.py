"""Synthetic calendars for tests. None of these is a real exchange calendar.

``weekday_calendar`` builds sessions on Monday-Friday minus listed "holidays". That
Monday-Friday rule is a **test-fixture convenience only**. The library never infers
sessions. Dates were chosen for convenient weekdays. Any resemblance to real holidays is
irrelevant, because the "holidays" here are whatever each test declares.
"""

from collections.abc import Iterable, Mapping
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from hypothesis import strategies as st

from equity_research.calendar import ScheduleProvenance, SessionCalendar, TradingSession
from equity_research.config import DateInterval, PrimaryTargetSpec

NY = ZoneInfo("America/New_York")
DECLARED = ScheduleProvenance.CLOSURES_DECLARED
"""Synthetic calendars are fully specified, so their closure list is complete by construction."""
REGULAR_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)

PRIMARY_TARGET_FIELDS: dict[str, Any] = {
    "return_measure": "total_return",
    "entry_price": "execution_session_open",
    "exit_price": "open_after_horizon_sessions",
    "cross_sectional_transform": "percentile_rank",
}


def target(horizon_sessions: int = 5) -> PrimaryTargetSpec:
    return PrimaryTargetSpec.model_validate(
        {**PRIMARY_TARGET_FIELDS, "horizon_sessions": horizon_sessions}
    )


def ny(day: date, at: time) -> datetime:
    """An America/New_York wall-clock time (must not be in a DST gap or overlap)."""
    return datetime.combine(day, at, tzinfo=NY)


def session(
    day: date, open_at: time = REGULAR_OPEN, close_at: time = REGULAR_CLOSE
) -> TradingSession:
    return TradingSession(
        session_date=day, regular_open=ny(day, open_at), regular_close=ny(day, close_at)
    )


def days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def weekday_calendar(
    start: date,
    end: date,
    *,
    holidays: Iterable[date] = (),
    early_closes: Mapping[date, time] | None = None,
    unscheduled_closures: Iterable[date] = (),
) -> SessionCalendar:
    """Coverage ``[start, end]``. Sessions on Monday-Friday, except ``holidays`` and
    ``unscheduled_closures``, at 09:30-16:00 ET or at the listed early close."""
    closed = set(holidays) | set(unscheduled_closures)
    early = dict(early_closes or {})
    sessions = [
        session(d, close_at=early.get(d, REGULAR_CLOSE))
        for d in days(start, end)
        if d.weekday() < 5 and d not in closed
    ]
    return SessionCalendar(
        sessions,
        DateInterval(start=start, end=end),
        schedule_provenance=DECLARED,
        unscheduled_closures=unscheduled_closures,
    )


@st.composite
def synthetic_calendars(
    draw: st.DrawFn,
    *,
    min_days: int = 1,
    max_days: int = 70,
    weekend_session_probability: float = 0.05,
) -> SessionCalendar:
    """Random calendars over 1990-2060 with random sessions, holidays, closures, early or
    late opens and closes, DST transitions, leap days and year boundaries. Session times
    lie in 04:00-23:59 ET, which never falls in a DST gap or overlap. Weekend sessions
    appear occasionally, because the library must not assume Monday-Friday."""
    start = draw(st.dates(date(1990, 1, 1), date(2060, 12, 31)))
    length = draw(st.integers(min_days, max_days))
    sessions: list[TradingSession] = []
    for day in days(start, start + timedelta(days=length - 1)):
        probability = 0.8 if day.weekday() < 5 else weekend_session_probability
        if draw(st.floats(0, 1)) >= probability:
            continue
        open_minute = draw(st.integers(4 * 60, 12 * 60))
        close_minute = draw(st.integers(open_minute + 1, 23 * 60 + 59))
        sessions.append(
            TradingSession(
                session_date=day,
                regular_open=ny(day, time(*divmod(open_minute, 60))),
                regular_close=ny(day, time(*divmod(close_minute, 60))),
            )
        )
    return SessionCalendar(
        sessions,
        DateInterval(start=start, end=start + timedelta(days=length - 1)),
        schedule_provenance=DECLARED,
    )


def autumn_2026_calendar() -> SessionCalendar:
    """The synthetic calendar used by the example-based tests.

    Coverage is Mon 2026-08-31 .. Sun 2026-10-18 (seven complete weeks):

    * week of 08-31: Mon-Fri, all regular;
    * Mon 09-07: holiday;
    * Fri 09-18: holiday;
    * Fri 09-25: early close at 13:00 ET;
    * week of 09-28: entirely closed (an empty week);
    * Mon 10-12 .. Wed 10-14: three consecutive closures.
    """
    holidays = [
        date(2026, 9, 7),
        date(2026, 9, 18),
        *days(date(2026, 9, 28), date(2026, 10, 2)),
        *days(date(2026, 10, 12), date(2026, 10, 14)),
    ]
    return weekday_calendar(
        date(2026, 8, 31),
        date(2026, 10, 18),
        holidays=holidays,
        early_closes={date(2026, 9, 25): time(13)},
    )
