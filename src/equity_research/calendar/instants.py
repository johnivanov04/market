"""Conversion of timezone-aware datetimes into exact, comparable instants.

Every timestamp entering this layer is normalized to UTC. Comparing UTC instants is exact.
Comparing local datetimes is not: when two aware datetimes share the same ``tzinfo``
object, Python compares their *wall-clock* values and ignores ``fold``. As a result,
01:30 EDT and 01:30 EST on the day daylight saving time ends compare equal, although they
are an hour apart.

For the same reason, local wall-clock times that a DST transition repeats (ambiguous) or
skips (nonexistent) are rejected rather than resolved silently through ``fold``. Supply
such instants in UTC or as a fixed UTC offset instead.
"""

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from equity_research.calendar.errors import AmbiguousTimestampError, NaiveTimestampError
from equity_research.config.timing import MARKET_TIMEZONE

MARKET_ZONE = ZoneInfo(MARKET_TIMEZONE)
"""Exchange-local zone. Session dates are calendar dates in this zone."""


def utc_instant(value: object, *, name: str) -> datetime:
    """Return ``value`` as a UTC-normalized aware datetime.

    Raises:
        TypeError: ``value`` is not a ``datetime``.
        NaiveTimestampError: ``value`` has no UTC offset.
        AmbiguousTimestampError: ``value`` is a repeated or skipped local wall-clock time.
    """
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be a datetime, got {type(value).__name__}")
    offset = value.utcoffset()
    if offset is None:
        raise NaiveTimestampError(
            f"{name} {value.isoformat()} is naive; a timezone-aware timestamp is required"
        )
    if value.replace(fold=1 - value.fold).utcoffset() != offset:
        raise AmbiguousTimestampError(
            f"{name} {value.isoformat()} ({value.tzinfo}) is repeated or skipped by a DST "
            "transition; supply it in UTC or with a fixed UTC offset"
        )
    return value.astimezone(UTC)


def market_date(instant: datetime) -> date:
    """Exchange-local (America/New_York) calendar date of an aware instant."""
    return utc_instant(instant, name="instant").astimezone(MARKET_ZONE).date()


def require_date(value: object, *, name: str) -> date:
    """Return ``value`` if it is a calendar ``date`` (a ``datetime`` is rejected)."""
    if isinstance(value, datetime) or not isinstance(value, date):
        raise TypeError(
            f"{name} must be a datetime.date (not a datetime), got {type(value).__name__}"
        )
    return value
