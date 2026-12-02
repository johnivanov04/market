"""An immutable exchange calendar built from explicitly supplied sessions.

The calendar never infers a session. It does not assume that weekdays trade or that
weekends do not. Holidays and weekends are simply dates *inside* the declared coverage
that have no session. Dates *outside* coverage are unknown, and every query that would
depend on them raises a ``CoverageError`` instead of guessing or truncating.
"""

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from enum import StrEnum
from itertools import pairwise
from types import MappingProxyType
from typing import NoReturn

from equity_research.calendar.errors import (
    InsufficientCoverageError,
    InvalidCalendarError,
    NotATradingSessionError,
    OutsideCoverageError,
    PartialWeekError,
    UnscheduledClosureError,
    UnverifiedScheduleError,
)
from equity_research.calendar.instants import require_date
from equity_research.calendar.sessions import TradingSession
from equity_research.config import DateInterval


def week_start(day: date) -> date:
    """Monday of the calendar week (Monday-Sunday) that contains ``day``."""
    day = require_date(day, name="day")
    return day - timedelta(days=day.weekday())


class ScheduleProvenance(StrEnum):
    """What a calendar's supplier attests about unexpected closures.

    The type system cannot verify either attestation. Establishing it from evidence, such
    as closure announcement times, belongs to whichever layer sources the calendar.
    """

    UNVERIFIED = "unverified"
    """Realized sessions only. It is not established which closures were announced before
    the preceding session's close, so weekly signal selection fails closed."""

    CLOSURES_DECLARED = "closures_declared"
    """``unscheduled_closures`` lists **every** covered date that was still scheduled at the
    preceding session's close but did not trade. An empty list is then a positive claim
    that no such closure occurred, not an absence of information."""


def _require_count(value: object, *, name: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}, got {value}")
    return value


class SessionCalendar:
    """Regular trading sessions over a declared, closed coverage interval of dates.

    Coverage contract: every regular session whose date lies in
    ``[coverage.start, coverage.end]`` (both inclusive) is present in ``sessions``. Any
    covered date without a session is a non-trading day. Nothing is known about dates
    outside coverage.

    The sessions are a *realized* calendar. ``schedule_provenance`` (required, no default)
    states whether the schedule known at decision time can be recovered from it:

    * ``UNVERIFIED``: it cannot. Session arithmetic works, but weekly signal selection
      raises ``UnverifiedScheduleError``.
    * ``CLOSURES_DECLARED``: ``unscheduled_closures`` lists every covered date on which a
      regular session was still scheduled at the close of the preceding session but did
      not take place (for example an emergency closure). A closure announced before that
      close is an ordinary non-trading day and is not listed. Listed dates are never
      sessions.

    Instances are immutable and own private copies of all inputs.
    """

    __slots__ = (
        "_coverage",
        "_dates",
        "_positions",
        "_schedule_provenance",
        "_sessions",
        "_unscheduled_closures",
    )

    _coverage: DateInterval
    _sessions: tuple[TradingSession, ...]
    _dates: tuple[date, ...]
    _positions: Mapping[date, int]
    _unscheduled_closures: frozenset[date]
    _schedule_provenance: ScheduleProvenance

    def __init__(
        self,
        sessions: Iterable[TradingSession],
        coverage: DateInterval,
        *,
        schedule_provenance: ScheduleProvenance,
        unscheduled_closures: Iterable[date] = (),
    ) -> None:
        """Validate and freeze the calendar.

        ``sessions`` must be in strictly ascending date order, with no duplicate dates,
        each inside ``coverage``. Consecutive sessions must not overlap in time.
        """
        if not isinstance(coverage, DateInterval):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"coverage must be a DateInterval, got {type(coverage).__name__}")
        if not isinstance(schedule_provenance, ScheduleProvenance):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(
                "schedule_provenance must be a ScheduleProvenance, got "
                f"{type(schedule_provenance).__name__}"
            )
        frozen_sessions = tuple(sessions)
        for item in frozen_sessions:
            if not isinstance(item, TradingSession):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise TypeError(f"sessions must be TradingSession, got {type(item).__name__}")

        dates = tuple(s.session_date for s in frozen_sessions)
        if len(set(dates)) != len(dates):
            duplicates = sorted({d for d in dates if dates.count(d) > 1})
            raise InvalidCalendarError(f"duplicate session dates: {duplicates}")
        for previous, current in pairwise(frozen_sessions):
            if current.session_date < previous.session_date:
                raise InvalidCalendarError(
                    f"sessions are not in ascending date order: {previous.session_date} "
                    f"is followed by {current.session_date}"
                )
            if not previous.regular_close < current.regular_open:
                raise InvalidCalendarError(
                    f"session {previous.session_date} closes at "
                    f"{previous.regular_close.isoformat()}, not before session "
                    f"{current.session_date} opens at {current.regular_open.isoformat()}"
                )
        outside = [d for d in dates if not coverage.start <= d <= coverage.end]
        if outside:
            raise InvalidCalendarError(
                f"sessions outside coverage [{coverage.start}, {coverage.end}]: {outside}"
            )

        closures = frozenset(
            require_date(d, name="unscheduled closure") for d in unscheduled_closures
        )
        session_dates = frozenset(dates)
        bad_closures = sorted(
            d for d in closures if not coverage.start <= d <= coverage.end or d in session_dates
        )
        if bad_closures:
            raise InvalidCalendarError(
                f"unscheduled closures must be covered, non-session dates; invalid: {bad_closures}"
            )

        object.__setattr__(self, "_coverage", coverage)
        object.__setattr__(self, "_sessions", frozen_sessions)
        object.__setattr__(self, "_dates", dates)
        object.__setattr__(
            self, "_positions", MappingProxyType({d: i for i, d in enumerate(dates)})
        )
        object.__setattr__(self, "_unscheduled_closures", closures)
        object.__setattr__(self, "_schedule_provenance", schedule_provenance)

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __repr__(self) -> str:
        return (
            f"SessionCalendar(coverage=[{self._coverage.start}, {self._coverage.end}], "
            f"sessions={len(self._sessions)}, "
            f"schedule_provenance={self._schedule_provenance.value}, "
            f"unscheduled_closures={len(self._unscheduled_closures)})"
        )

    # -- read-only views ---------------------------------------------------------------

    @property
    def coverage(self) -> DateInterval:
        """Closed (inclusive) interval of dates over which the calendar is complete."""
        return self._coverage

    @property
    def sessions(self) -> tuple[TradingSession, ...]:
        """All sessions, in strictly ascending date order."""
        return self._sessions

    @property
    def unscheduled_closures(self) -> frozenset[date]:
        return self._unscheduled_closures

    @property
    def schedule_provenance(self) -> ScheduleProvenance:
        return self._schedule_provenance

    # -- coverage ------------------------------------------------------------------------

    def covers(self, day: date) -> bool:
        """True if ``day`` lies in the closed coverage interval."""
        day = require_date(day, name="day")
        return self._coverage.start <= day <= self._coverage.end

    def _require_covered(self, day: date, *, name: str = "day") -> date:
        day = require_date(day, name=name)
        if not self.covers(day):
            raise OutsideCoverageError(
                f"{name} {day} is outside calendar coverage "
                f"[{self._coverage.start}, {self._coverage.end}]"
            )
        return day

    # -- single-session queries ------------------------------------------------------------

    def is_session(self, day: date) -> bool:
        """True if ``day`` is a regular session. Raises ``OutsideCoverageError`` outside
        coverage, so an unknown date is never reported as a holiday."""
        return self._require_covered(day) in self._positions

    def session(self, day: date) -> TradingSession:
        """The session on ``day``. Raises ``NotATradingSessionError`` for a covered
        non-trading day and ``OutsideCoverageError`` for an uncovered date."""
        day = self._require_covered(day)
        position = self._positions.get(day)
        if position is None:
            raise NotATradingSessionError(f"{day} is not a regular trading session")
        return self._sessions[position]

    def previous_session(self, day: date) -> TradingSession:
        """The latest session dated **strictly before** ``day``.

        ``day`` must be covered, but need not be a session. Raises
        ``InsufficientCoverageError`` if no covered session precedes it.
        """
        day = self._require_covered(day)
        position = bisect_left(self._dates, day)
        if position == 0:
            raise InsufficientCoverageError(
                f"no session before {day} within coverage starting {self._coverage.start}"
            )
        return self._sessions[position - 1]

    def next_session(self, day: date) -> TradingSession:
        """The earliest session dated **strictly after** ``day``.

        ``day`` must be covered, but need not be a session. Raises
        ``InsufficientCoverageError`` if no covered session follows it.
        """
        day = self._require_covered(day)
        position = bisect_right(self._dates, day)
        if position == len(self._sessions):
            raise InsufficientCoverageError(
                f"no session after {day} within coverage ending {self._coverage.end}"
            )
        return self._sessions[position]

    def shift(self, day: date, sessions: int) -> TradingSession:
        """The session exactly ``sessions`` trading sessions after (positive) or before
        (negative) the session on ``day``. ``shift(day, 0)`` is the session on ``day``.

        ``day`` must itself be a session. Shifting from a non-trading day is ambiguous, so
        it is rejected. Raises ``InsufficientCoverageError`` when the target lies beyond
        coverage.
        """
        if isinstance(sessions, bool) or not isinstance(sessions, int):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"sessions must be an int, got {type(sessions).__name__}")
        anchor = self.session(day)
        target = self._positions[anchor.session_date] + sessions
        if not 0 <= target < len(self._sessions):
            direction = "after" if sessions > 0 else "before"
            available = (
                len(self._sessions) - 1 - self._positions[anchor.session_date]
                if sessions > 0
                else self._positions[anchor.session_date]
            )
            raise InsufficientCoverageError(
                f"cannot shift {abs(sessions)} sessions {direction} {anchor.session_date}: "
                f"only {available} covered sessions {direction} it within coverage "
                f"[{self._coverage.start}, {self._coverage.end}]"
            )
        return self._sessions[target]

    # -- ranges ---------------------------------------------------------------------------

    def sessions_in_range(self, start: date, end: date) -> tuple[TradingSession, ...]:
        """Sessions with ``start <= session_date <= end`` (closed interval).

        Both bounds must be covered and ``start <= end``. An empty result means there
        were genuinely no sessions.
        """
        start = self._require_covered(start, name="start")
        end = self._require_covered(end, name="end")
        if start > end:
            raise ValueError(f"range start {start} is after end {end}")
        return self._sessions[bisect_left(self._dates, start) : bisect_right(self._dates, end)]

    def trailing_sessions(self, through: date, count: int) -> tuple[TradingSession, ...]:
        """Exactly ``count`` consecutive sessions ending **at and including** ``through``.

        ``through`` must be a session. Callers that need sessions strictly before a
        session should pass ``previous_session(...)``. Raises
        ``InsufficientCoverageError`` rather than return fewer than ``count`` sessions.
        """
        count = _require_count(count, name="count", minimum=1)
        anchor = self.session(through)
        end = self._positions[anchor.session_date] + 1
        if end < count:
            raise InsufficientCoverageError(
                f"requested {count} sessions through {anchor.session_date}, but coverage "
                f"starting {self._coverage.start} contains only {end}"
            )
        return self._sessions[end - count : end]

    # -- calendar weeks --------------------------------------------------------------------

    def week_sessions(self, day: date) -> tuple[TradingSession, ...]:
        """All sessions of the Monday-Sunday week containing ``day``.

        The whole week, Monday through Sunday, must be covered. Otherwise
        ``PartialWeekError`` is raised, so a week cut by a coverage boundary is never
        treated as complete.
        """
        monday = week_start(day)
        sunday = monday + timedelta(days=6)
        if not (self.covers(monday) and self.covers(sunday)):
            raise PartialWeekError(
                f"week {monday}..{sunday} is not fully inside coverage "
                f"[{self._coverage.start}, {self._coverage.end}]"
            )
        return self.sessions_in_range(monday, sunday)

    def final_session_of_week(self, day: date) -> TradingSession | None:
        """The last regular session of the Monday-Sunday week containing ``day``.

        This is a *scheduling* question, so it fails closed:

        * ``UnverifiedScheduleError``: closure provenance is ``UNVERIFIED``. Raised for every
          week, including empty ones.
        * ``UnscheduledClosureError``: a declared unscheduled closure falls after the
          week's last realized session. The realized calendar would then select an earlier
          session than the schedule known at that session's close, which is hindsight.

        Otherwise returns the last session, or ``None`` for a week with no sessions.
        """
        week = self.week_sessions(day)
        if self._schedule_provenance is ScheduleProvenance.UNVERIFIED:
            raise UnverifiedScheduleError(
                f"week of {week_start(day)}: calendar closure provenance is unverified, so "
                "the schedule known at the decision timestamp cannot be established"
            )
        if not week:
            return None
        final = week[-1]
        sunday = week_start(day) + timedelta(days=6)
        later_closures = sorted(
            d for d in self._unscheduled_closures if final.session_date < d <= sunday
        )
        if later_closures:
            raise UnscheduledClosureError(
                f"week of {week_start(day)}: unscheduled closure(s) {later_closures} after "
                f"the last realized session {final.session_date}; selecting "
                f"{final.session_date} would use hindsight. This week must be reported as "
                "an unresolved scheduling event"
            )
        return final
