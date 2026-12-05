"""A. Trading-session validation and instant normalization."""

import dataclasses
from datetime import UTC, date, datetime, time, timedelta, timezone
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from equity_research.calendar import (
    AmbiguousTimestampError,
    InvalidSessionError,
    NaiveTimestampError,
    TradingSession,
    market_date,
    utc_instant,
)
from support.synthetic_calendars import NY, ny, session

DAY = date(2026, 9, 8)  # an EDT date (UTC-4)


def test_regular_session_is_stored_as_utc_instants() -> None:
    s = session(DAY)
    assert s.regular_open == datetime(2026, 9, 8, 13, 30, tzinfo=UTC)
    assert s.regular_close == datetime(2026, 9, 8, 20, 0, tzinfo=UTC)
    assert s.regular_open.tzinfo is UTC
    assert s.regular_open_local == ny(DAY, time(9, 30))
    assert s.regular_open_local.tzinfo == NY


@pytest.mark.parametrize("field", ["regular_open", "regular_close"])
def test_naive_timestamps_rejected(field: str) -> None:
    fields: dict[str, Any] = {
        "session_date": DAY,
        "regular_open": ny(DAY, time(9, 30)),
        "regular_close": ny(DAY, time(16)),
    }
    fields[field] = fields[field].replace(tzinfo=None)
    with pytest.raises(NaiveTimestampError, match=field):
        TradingSession(**fields)


@pytest.mark.parametrize("close_at", [time(9, 30), time(9, 29), time(4)])
def test_close_at_or_before_open_rejected(close_at: time) -> None:
    with pytest.raises(InvalidSessionError, match="strictly precede"):
        session(DAY, open_at=time(9, 30), close_at=close_at)


def test_session_date_mismatch_rejected() -> None:
    # 00:30 UTC on Sep 8 is 20:30 ET on Sep 7.
    with pytest.raises(InvalidSessionError, match="2026-09-07"):
        TradingSession(
            session_date=DAY,
            regular_open=datetime(2026, 9, 8, 0, 30, tzinfo=UTC),
            regular_close=datetime(2026, 9, 8, 20, 0, tzinfo=UTC),
        )
    with pytest.raises(InvalidSessionError):
        TradingSession(
            session_date=DAY + timedelta(days=1),
            regular_open=ny(DAY, time(9, 30)),
            regular_close=ny(DAY, time(16)),
        )


def test_session_date_is_new_york_date_even_when_utc_date_differs() -> None:
    # A 20:00 ET close is 00:00 UTC on the next UTC date, yet belongs to the ET session date.
    s = session(DAY, close_at=time(20))
    assert s.regular_close == datetime(2026, 9, 9, 0, 0, tzinfo=UTC)
    assert s.session_date == DAY
    assert market_date(s.regular_close) == DAY


def test_early_close_accepted() -> None:
    s = session(date(2026, 11, 27), close_at=time(13))
    assert s.regular_close_local.time() == time(13)
    assert s.regular_close - s.regular_open == timedelta(hours=3, minutes=30)


def test_non_standard_open_is_representable() -> None:
    s = session(DAY, open_at=time(10, 30))
    assert s.regular_open_local.time() == time(10, 30)


def test_session_date_must_be_a_plain_date() -> None:
    with pytest.raises(TypeError, match="session_date"):
        TradingSession(
            session_date=datetime(2026, 9, 8, tzinfo=UTC),
            regular_open=ny(DAY, time(9, 30)),
            regular_close=ny(DAY, time(16)),
        )


def test_utc_and_new_york_inputs_are_the_same_session() -> None:
    from_ny = session(DAY)
    from_utc = TradingSession(
        session_date=DAY,
        regular_open=datetime(2026, 9, 8, 13, 30, tzinfo=UTC),
        regular_close=datetime(2026, 9, 8, 20, 0, tzinfo=UTC),
    )
    fixed = timezone(timedelta(hours=5, minutes=30))
    from_fixed = TradingSession(
        session_date=DAY,
        regular_open=datetime(2026, 9, 8, 19, 0, tzinfo=fixed),
        regular_close=datetime(2026, 9, 9, 1, 30, tzinfo=fixed),
    )
    assert from_ny == from_utc == from_fixed
    assert hash(from_ny) == hash(from_utc) == hash(from_fixed)


@pytest.mark.parametrize(
    ("day", "open_utc"),
    [
        # Spring forward on 2026-03-08: 09:30 ET is 14:30Z (EST) before, 13:30Z (EDT) after.
        (date(2026, 3, 6), time(14, 30)),
        (date(2026, 3, 9), time(13, 30)),
        # Fall back on 2026-11-01: 09:30 ET is 13:30Z (EDT) before, 14:30Z (EST) after.
        (date(2026, 10, 30), time(13, 30)),
        (date(2026, 11, 2), time(14, 30)),
    ],
)
def test_dst_transitions_shift_utc_open(day: date, open_utc: time) -> None:
    assert session(day).regular_open == datetime.combine(day, open_utc, tzinfo=UTC)


def test_session_is_immutable() -> None:
    s = session(DAY)
    with pytest.raises(dataclasses.FrozenInstanceError):
        s.regular_close = ny(DAY, time(13))  # type: ignore[misc]


def test_same_zone_comparison_trap_is_avoided() -> None:
    # Python compares same-tzinfo datetimes by wall clock, ignoring fold.
    first = datetime(2026, 11, 1, 1, 30, tzinfo=NY)
    second = first.replace(fold=1)
    assert first == second  # the trap: these are an hour apart
    assert first.astimezone(UTC) != second.astimezone(UTC)
    # The calendar layer refuses ambiguous wall times instead of guessing.
    for value in (first, second):
        with pytest.raises(AmbiguousTimestampError):
            utc_instant(value, name="t")


def test_nonexistent_local_time_rejected() -> None:
    with pytest.raises(AmbiguousTimestampError):
        utc_instant(datetime(2026, 3, 8, 2, 30, tzinfo=NY), name="t")


@pytest.mark.parametrize("value", [date(2026, 9, 8), "2026-09-08T13:30:00Z", 1_789_000_000])
def test_utc_instant_rejects_non_datetimes(value: object) -> None:
    with pytest.raises(TypeError):
        utc_instant(value, name="t")


@given(
    instant=st.datetimes(
        min_value=datetime(1990, 1, 1),
        max_value=datetime(2060, 12, 31),
        timezones=st.just(UTC),
    ),
    offset_minutes=st.integers(-14 * 60, 14 * 60),
)
def test_utc_instant_is_representation_independent(instant: datetime, offset_minutes: int) -> None:
    shifted = instant.astimezone(timezone(timedelta(minutes=offset_minutes)))
    assert utc_instant(shifted, name="t") == utc_instant(instant, name="t") == instant
