"""E. Causal information-availability checks.

Rules under test (``equity_research.calendar.availability``):
    ACTUAL               eligible iff known_at <= decision
    CONSERVATIVE_BOUND   eligible iff known_at <  decision
    ESTIMATED            never eligible
    missing (None)       never eligible
"""

from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from equity_research.calendar import (
    AvailabilityBasis,
    InformationUnavailableError,
    KnownAt,
    NaiveTimestampError,
    TimingViolationError,
    is_available,
    require_available,
)
from support.synthetic_calendars import ny

ACTUAL = AvailabilityBasis.ACTUAL
BOUND = AvailabilityBasis.CONSERVATIVE_BOUND
ESTIMATED = AvailabilityBasis.ESTIMATED
DECISION = ny(date(2026, 9, 4), time(18, 30))  # Friday evening decision
TICK = timedelta(microseconds=1)


def known(at: datetime, basis: AvailabilityBasis = ACTUAL) -> KnownAt:
    return KnownAt(timestamp=at, basis=basis)


# -- ACTUAL ------------------------------------------------------------------------------


def test_actual_before_or_at_decision_is_eligible() -> None:
    assert is_available(known(DECISION - timedelta(hours=1)), DECISION)
    assert is_available(known(DECISION), DECISION)  # equality allowed for ACTUAL only
    require_available(known(DECISION), DECISION)


def test_actual_after_decision_is_rejected() -> None:
    later = known(DECISION + TICK)
    assert not is_available(later, DECISION)
    with pytest.raises(InformationUnavailableError):
        require_available(later, DECISION)


# -- CONSERVATIVE_BOUND ------------------------------------------------------------------


def test_conservative_bound_strictly_before_decision_is_eligible() -> None:
    assert is_available(known(DECISION - TICK, BOUND), DECISION)
    assert is_available(known(DECISION - timedelta(days=3), BOUND), DECISION)


@pytest.mark.parametrize("delta", [timedelta(0), TICK, timedelta(hours=6)])
def test_conservative_bound_at_or_after_decision_is_rejected(delta: timedelta) -> None:
    bound = known(DECISION + delta, BOUND)
    assert not is_available(bound, DECISION)
    with pytest.raises(InformationUnavailableError):
        require_available(bound, DECISION)


# -- ESTIMATED (leakage regression) ---------------------------------------------------------


@pytest.mark.parametrize(
    "delta",
    [-timedelta(days=30), -timedelta(hours=1), -TICK, timedelta(0), TICK, timedelta(days=1)],
    ids=["month-before", "hour-before", "tick-before", "at", "tick-after", "day-after"],
)
def test_estimates_are_never_eligible(delta: timedelta) -> None:
    estimate = known(DECISION + delta, ESTIMATED)
    assert not is_available(estimate, DECISION)
    with pytest.raises(InformationUnavailableError):
        require_available(estimate, DECISION)


def test_early_estimate_cannot_authorize_a_late_publication() -> None:
    # One fact: an estimated publication of 17:00 ET (before the 18:30 decision), but it
    # was actually published at 19:15 ET. The old rule (estimate < decision) leaked it.
    observed = ny(date(2026, 9, 4), time(16))
    estimate = KnownAt(
        timestamp=ny(date(2026, 9, 4), time(17)), basis=ESTIMATED, observed_at=observed
    )
    actual = KnownAt(
        timestamp=ny(date(2026, 9, 4), time(19, 15)), basis=ACTUAL, observed_at=observed
    )
    assert estimate.timestamp < DECISION < actual.timestamp
    assert not is_available(estimate, DECISION)
    assert not is_available(actual, DECISION)


# -- missing, invalid, representation -----------------------------------------------------


def test_missing_availability_is_rejected() -> None:
    assert not is_available(None, DECISION)
    with pytest.raises(InformationUnavailableError):
        require_available(None, DECISION)


def test_naive_timestamps_rejected() -> None:
    with pytest.raises(NaiveTimestampError, match="known_at"):
        known(datetime(2026, 9, 4, 17))
    with pytest.raises(NaiveTimestampError, match="observed_at"):
        KnownAt(timestamp=DECISION, basis=ACTUAL, observed_at=datetime(2026, 9, 4, 16))
    for stamp in (known(DECISION), None):
        with pytest.raises(NaiveTimestampError, match="decision_timestamp"):
            is_available(stamp, datetime(2026, 9, 4, 18, 30))


def test_basis_must_be_explicit_enum() -> None:
    with pytest.raises(TypeError, match="AvailabilityBasis"):
        KnownAt(timestamp=DECISION, basis="actual")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        is_available(DECISION, DECISION)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        known(date(2026, 9, 4))  # type: ignore[arg-type]


def test_delayed_release_of_earlier_observation_is_rejected() -> None:
    # Fact refers to Thursday's close (before the signal) but was published Saturday.
    stamp = KnownAt(
        timestamp=ny(date(2026, 9, 5), time(9)),
        basis=ACTUAL,
        observed_at=ny(date(2026, 9, 3), time(16)),
    )
    assert stamp.observed_at is not None
    assert stamp.observed_at < DECISION < stamp.timestamp
    assert not is_available(stamp, DECISION)


def test_close_timestamp_does_not_imply_close_data_arrived() -> None:
    # The session closes at 16:00 ET, but the EOD record lands at 18:45 ET.
    close = ny(date(2026, 9, 4), time(16))
    eod = KnownAt(timestamp=ny(date(2026, 9, 4), time(18, 45)), basis=ACTUAL, observed_at=close)
    assert not is_available(eod, close)
    assert not is_available(eod, DECISION)  # 18:30 is still too early
    assert is_available(eod, ny(date(2026, 9, 4), time(19)))


def test_observation_cannot_postdate_availability() -> None:
    with pytest.raises(TimingViolationError, match="observed_at"):
        KnownAt(timestamp=DECISION, basis=ACTUAL, observed_at=DECISION + timedelta(seconds=1))


def test_known_at_is_normalized_and_immutable() -> None:
    k = known(DECISION)
    assert k.timestamp == DECISION
    assert k.timestamp.tzinfo is UTC
    with pytest.raises(AttributeError):
        k.timestamp = DECISION  # type: ignore[misc]


def expected(delta_ms: int, basis: AvailabilityBasis) -> bool:
    match basis:
        case AvailabilityBasis.ACTUAL:
            return delta_ms <= 0
        case AvailabilityBasis.CONSERVATIVE_BOUND:
            return delta_ms < 0
        case AvailabilityBasis.ESTIMATED:
            return False


offsets = st.integers(-14 * 60, 14 * 60).map(lambda m: timezone(timedelta(minutes=m)))


@given(
    known_delta=st.integers(-(10**6), 10**6) | st.just(0),
    basis=st.sampled_from(AvailabilityBasis),
    known_zone=offsets,
    decision_zone=offsets,
)
def test_rules_hold_and_are_independent_of_timezone_representation(
    known_delta: int,
    basis: AvailabilityBasis,
    known_zone: timezone,
    decision_zone: timezone,
) -> None:
    known_at = DECISION + timedelta(milliseconds=known_delta)
    reference = is_available(known(known_at, basis), DECISION)
    expressed = is_available(
        known(known_at.astimezone(known_zone), basis), DECISION.astimezone(decision_zone)
    )
    assert expressed == reference == expected(known_delta, basis)
