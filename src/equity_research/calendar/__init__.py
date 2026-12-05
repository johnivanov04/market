"""Vendor-independent exchange calendar and causal timing arithmetic.

Sessions are supplied explicitly. Nothing here downloads, infers or hard-codes a real
exchange calendar. See ``docs/calendar_and_timing.md``.
"""

from equity_research.calendar.availability import (
    AvailabilityBasis,
    KnownAt,
    is_available,
    require_available,
)
from equity_research.calendar.errors import (
    AmbiguousTimestampError,
    CoverageError,
    InformationUnavailableError,
    InsufficientCoverageError,
    InvalidCalendarError,
    InvalidSessionError,
    NaiveTimestampError,
    NotATradingSessionError,
    OutsideCoverageError,
    PartialWeekError,
    TemporalError,
    TimingViolationError,
    UnresolvedScheduleError,
    UnscheduledClosureError,
    UnverifiedScheduleError,
)
from equity_research.calendar.exchange_calendar import (
    ScheduleProvenance,
    SessionCalendar,
    week_start,
)
from equity_research.calendar.instants import MARKET_ZONE, market_date, utc_instant
from equity_research.calendar.sessions import TradingSession
from equity_research.calendar.weekly import (
    ObservationTiming,
    WeeklySignal,
    observation_timing,
    require_execution_after_decision,
    weekly_observation_timing,
    weekly_signal,
)

__all__ = [
    "MARKET_ZONE",
    "AmbiguousTimestampError",
    "AvailabilityBasis",
    "CoverageError",
    "InformationUnavailableError",
    "InsufficientCoverageError",
    "InvalidCalendarError",
    "InvalidSessionError",
    "KnownAt",
    "NaiveTimestampError",
    "NotATradingSessionError",
    "ObservationTiming",
    "OutsideCoverageError",
    "PartialWeekError",
    "ScheduleProvenance",
    "SessionCalendar",
    "TemporalError",
    "TimingViolationError",
    "TradingSession",
    "UnresolvedScheduleError",
    "UnscheduledClosureError",
    "UnverifiedScheduleError",
    "WeeklySignal",
    "is_available",
    "market_date",
    "observation_timing",
    "require_available",
    "require_execution_after_decision",
    "utc_instant",
    "week_start",
    "weekly_observation_timing",
    "weekly_signal",
]
