"""A single regular trading session."""

from dataclasses import dataclass
from datetime import date, datetime

from equity_research.calendar.errors import InvalidSessionError
from equity_research.calendar.instants import MARKET_ZONE, market_date, require_date, utc_instant


@dataclass(frozen=True, slots=True)
class TradingSession:
    """One regular trading session of the primary U.S. equity exchanges.

    Fields:
        session_date: The exchange-local (America/New_York) calendar date of the session.
        regular_open: The regular-session open, as an instant.
        regular_close: The regular-session close, as an instant. An early-close session is
            simply an earlier close. Nothing assumes 09:30-16:00.

    Either timestamp may be given in any timezone. Both are stored UTC-normalized, so
    equality and ordering compare actual instants. Validation:

    * both timestamps are aware and unambiguous (see ``instants.utc_instant``);
    * ``regular_open < regular_close``;
    * both fall on ``session_date`` in America/New_York. The UTC date may differ, for
      example a 20:00 ET close is 00:00 UTC on the next day.
    """

    session_date: date
    regular_open: datetime
    regular_close: datetime

    def __post_init__(self) -> None:
        session_date = require_date(self.session_date, name="session_date")
        open_ = utc_instant(self.regular_open, name="regular_open")
        close = utc_instant(self.regular_close, name="regular_close")
        if not open_ < close:
            raise InvalidSessionError(
                f"session {session_date}: regular_open {open_.isoformat()} must strictly "
                f"precede regular_close {close.isoformat()}"
            )
        for label, instant in (("regular_open", open_), ("regular_close", close)):
            local_date = market_date(instant)
            if local_date != session_date:
                raise InvalidSessionError(
                    f"{label} {instant.isoformat()} falls on {local_date} in "
                    f"{MARKET_ZONE.key}, not on session_date {session_date}"
                )
        object.__setattr__(self, "regular_open", open_)
        object.__setattr__(self, "regular_close", close)

    @property
    def regular_open_local(self) -> datetime:
        """``regular_open`` expressed in America/New_York, for display."""
        return self.regular_open.astimezone(MARKET_ZONE)

    @property
    def regular_close_local(self) -> datetime:
        """``regular_close`` expressed in America/New_York, for display."""
        return self.regular_close.astimezone(MARKET_ZONE)
