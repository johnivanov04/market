"""Exceptions raised by the calendar and causal-timing layer.

Every failure mode is a distinct type so callers can never mistake, for example, "this
date is outside the calendar's known coverage" for "this date is a holiday".
"""


class TemporalError(ValueError):
    """Base class for all calendar and timing errors."""


class NaiveTimestampError(TemporalError):
    """A timestamp without a UTC offset was supplied where an instant is required."""


class AmbiguousTimestampError(TemporalError):
    """A local wall-clock time is repeated or skipped by a DST transition in its zone."""


class InvalidSessionError(TemporalError):
    """A trading session's fields are internally inconsistent."""


class InvalidCalendarError(TemporalError):
    """A calendar's sessions or coverage are inconsistent (duplicates, ordering, bounds)."""


class CoverageError(TemporalError):
    """Base class for answers the calendar cannot give from its declared coverage."""


class OutsideCoverageError(CoverageError):
    """A requested date lies outside the calendar's declared coverage interval."""


class InsufficientCoverageError(CoverageError):
    """The answer depends on sessions beyond the calendar's coverage (no truncation)."""


class PartialWeekError(CoverageError):
    """A calendar week is only partially inside coverage, so it cannot be treated as complete."""


class NotATradingSessionError(TemporalError):
    """A covered date that is not a regular trading session was used as a session."""


class UnresolvedScheduleError(TemporalError):
    """Point-in-time scheduling correctness cannot be established for a week. This must be
    reported explicitly. It is never resolved from the realized calendar
    (``docs/research_contract_amendments.md``, amendment B)."""


class UnscheduledClosureError(UnresolvedScheduleError):
    """A week's final scheduled session was closed unexpectedly; using the realized
    calendar would move the signal earlier with hindsight."""


class UnverifiedScheduleError(UnresolvedScheduleError):
    """The calendar's closure provenance is not established, so the schedule known at a
    decision timestamp cannot be distinguished from the realized calendar."""


class TimingViolationError(TemporalError):
    """Signal, decision, execution or label timestamps violate the timing contract."""


class InformationUnavailableError(TemporalError):
    """An observation was not available at the decision timestamp."""
