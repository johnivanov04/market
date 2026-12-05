"""Phase 1C integration: weekly timing, causal availability and point-in-time reference data.

One synthetic calendar and one synthetic reference store, queried at the decision
timestamp of a weekly observation built from the canonical Phase-1 configuration. Every
date, identifier and record is invented.
"""

from datetime import date, datetime, time, timedelta

import pytest

from equity_research.calendar import (
    AvailabilityBasis,
    KnownAt,
    ObservationTiming,
    ScheduleProvenance,
    SessionCalendar,
    UnscheduledClosureError,
    UnverifiedScheduleError,
    is_available,
    observation_timing,
    weekly_observation_timing,
    weekly_signal,
)
from equity_research.config import load_phase1_config
from equity_research.security import (
    Assertion,
    Fact,
    InstrumentType,
    InstrumentTypeFact,
    ListingStatus,
    ListingStatusFact,
    ListingVenueFact,
    NoEligibleInformation,
    ReferenceStore,
    Resolved,
    SecurityId,
    SymbolNamespace,
    TickerFact,
    VehicleType,
    VehicleTypeFact,
    VenueId,
    require_identity,
)
from support.synthetic_accounting import BASE_YAML
from support.synthetic_calendars import ny, weekday_calendar
from support.synthetic_references import assertion, ts

CONFIG = load_phase1_config(BASE_YAML)
TARGET = CONFIG.primary_target  # the canonical five-session horizon
US = SymbolNamespace("US")
OLD, NEW = SecurityId("SEC-100"), SecurityId("SEC-200")
"""Two permanent identities. ``NEW`` later reuses ``OLD``'s original ticker."""

SIGNAL_DAY = date(2026, 10, 16)  # Friday: the final regular session of its week
EXECUTION_DAY = date(2026, 10, 19)  # Monday
DECISION = ny(SIGNAL_DAY, time(18, 30))  # explicit, after the close; never defaulted
AFTER_DECISION = ny(date(2026, 10, 20), time(10))
LONG_AGO = ts(2020, 1, 2)
TICK = timedelta(microseconds=1)
CB = AvailabilityBasis.CONSERVATIVE_BOUND
EST = AvailabilityBasis.ESTIMATED


def calendar(
    *, closures: tuple[date, ...] = (), holidays: tuple[date, ...] = ()
) -> SessionCalendar:
    return weekday_calendar(
        date(2026, 10, 5), date(2026, 11, 8), holidays=holidays, unscheduled_closures=closures
    )


def decision_timing() -> ObservationTiming:
    timing = weekly_observation_timing(calendar(), SIGNAL_DAY, DECISION, TARGET)
    assert timing is not None
    return timing


RECORDS: tuple[Assertion, ...] = (
    # Ticker change ACME -> ACMX, announced Wednesday, effective Monday (close and replace).
    assertion("tk-1", TickerFact(OLD, US, "ACME"), date(2020, 1, 1), None, LONG_AGO),
    assertion(
        "tk-2",
        TickerFact(OLD, US, "ACME"),
        date(2020, 1, 1),
        EXECUTION_DAY,
        ny(date(2026, 10, 14), time(8)),
        supersedes=["tk-1"],
    ),
    assertion(
        "tk-3", TickerFact(OLD, US, "ACMX"), EXECUTION_DAY, None, ny(date(2026, 10, 14), time(8))
    ),
    # A different security reuses "ACME" a week later (also announced before the decision).
    assertion(
        "tk-4",
        TickerFact(NEW, US, "ACME"),
        date(2026, 10, 26),
        None,
        ny(date(2026, 10, 15), time(8)),
    ),
    # A classification correction for the whole history, published after the decision.
    assertion(
        "it-1",
        InstrumentTypeFact(OLD, InstrumentType.COMMON_EQUITY),
        date(2020, 1, 1),
        None,
        LONG_AGO,
    ),
    assertion(
        "it-2",
        InstrumentTypeFact(OLD, InstrumentType.DEPOSITARY_RECEIPT),
        date(2020, 1, 1),
        None,
        AFTER_DECISION,
        supersedes=["it-1"],
    ),
    # Availability exactly at the decision, under each basis.
    assertion(
        "vt-1",
        VehicleTypeFact(OLD, VehicleType.OPERATING_COMPANY),
        date(2020, 1, 1),
        None,
        DECISION,
    ),
    assertion(
        "ls-1",
        ListingStatusFact(OLD, ListingStatus.EXCHANGE_LISTED),
        date(2020, 1, 1),
        None,
        DECISION,
        basis=CB,
    ),
    assertion(
        "lv-1",
        ListingVenueFact(OLD, VenueId("VENUE-1")),
        date(2020, 1, 1),
        None,
        LONG_AGO,
        basis=EST,
    ),
)
STORE = ReferenceStore(RECORDS)


def test_canonical_timing_anchors_the_reference_queries() -> None:
    timing = decision_timing()
    assert TARGET.horizon_sessions == 5
    assert timing.signal_session.session_date == SIGNAL_DAY
    assert timing.signal_boundary < timing.decision_timestamp < timing.execution_timestamp
    assert timing.execution_session.session_date == EXECUTION_DAY
    assert timing.label_start_timestamp == timing.execution_timestamp
    assert timing.label_end_session.session_date == date(2026, 10, 26)  # five sessions later
    assert timing.decision_timestamp == DECISION  # normalized to UTC, the same instant


def test_effective_date_and_knowledge_cutoff_are_both_respected() -> None:
    decision = decision_timing().decision_timestamp
    signal_day, execution_day = SIGNAL_DAY, EXECUTION_DAY
    # Known before the decision, but effective only from Monday: not yet on the signal day.
    assert STORE.ticker_of(OLD, US, on=signal_day, decision=decision) == Resolved(
        "ACME", (RECORDS[1],)
    )
    assert STORE.ticker_of(OLD, US, on=execution_day, decision=decision) == Resolved(
        "ACMX", (RECORDS[2],)
    )
    # Before the announcement was available, the change is invisible on every date.
    before = ny(date(2026, 10, 13), time(18, 30))
    assert STORE.ticker_of(OLD, US, on=execution_day, decision=before) == Resolved(
        "ACME", (RECORDS[0],)
    )
    # The old ticker no longer identifies anything from Monday until it is reused.
    assert STORE.resolve_ticker_identity(US, "ACME", on=execution_day, decision=decision) == (
        NoEligibleInformation()
    )


def test_ticker_reuse_never_merges_permanent_identities() -> None:
    decision = decision_timing().decision_timestamp
    friday = require_identity(
        STORE.resolve_ticker_identity(US, "ACME", on=SIGNAL_DAY, decision=decision)
    )
    reused = require_identity(
        STORE.resolve_ticker_identity(US, "ACME", on=date(2026, 10, 26), decision=decision)
    )
    renamed = require_identity(
        STORE.resolve_ticker_identity(US, "ACMX", on=date(2026, 10, 26), decision=decision)
    )
    assert (friday, reused, renamed) == (OLD, NEW, OLD)
    assert friday != reused


def test_correction_published_after_the_decision_cannot_alter_it() -> None:
    decision = decision_timing().decision_timestamp
    at_decision = STORE.instrument_type(OLD, on=SIGNAL_DAY, decision=decision)
    assert isinstance(at_decision, Resolved)
    assert at_decision.value is InstrumentType.COMMON_EQUITY
    corrected = STORE.instrument_type(OLD, on=SIGNAL_DAY, decision=AFTER_DECISION)
    assert isinstance(corrected, Resolved)
    assert corrected.value is InstrumentType.DEPOSITARY_RECEIPT
    # Removing every record unavailable at the decision changes no query at the decision.
    known = ReferenceStore(r for r in RECORDS if is_available(r.known_at, decision))
    assert len(known.records) < len(STORE.records)
    assert known.current(decision) == STORE.current(decision)
    for day in (SIGNAL_DAY, EXECUTION_DAY, date(2026, 10, 26)):
        for security in (OLD, NEW):
            assert known.instrument_type(security, on=day, decision=decision) == (
                STORE.instrument_type(security, on=day, decision=decision)
            )
            assert known.ticker_of(security, US, on=day, decision=decision) == STORE.ticker_of(
                security, US, on=day, decision=decision
            )


def test_availability_basis_exactly_at_the_decision() -> None:
    decision = decision_timing().decision_timestamp
    # ACTUAL at the decision: eligible; one microsecond earlier: not yet.
    assert isinstance(STORE.vehicle_type(OLD, on=SIGNAL_DAY, decision=decision), Resolved)
    assert STORE.vehicle_type(OLD, on=SIGNAL_DAY, decision=decision - TICK) == (
        NoEligibleInformation()
    )
    # CONSERVATIVE_BOUND at the decision: not eligible; strictly after it: eligible.
    assert STORE.listing_status(OLD, on=SIGNAL_DAY, decision=decision) == NoEligibleInformation()
    assert isinstance(STORE.listing_status(OLD, on=SIGNAL_DAY, decision=decision + TICK), Resolved)
    # ESTIMATED: never, however early the estimate.
    for when in (decision, AFTER_DECISION, ts(2030, 1, 1)):
        assert STORE.listing_venue(OLD, on=SIGNAL_DAY, decision=when) == NoEligibleInformation()


@pytest.mark.parametrize("basis", list(AvailabilityBasis))
@pytest.mark.parametrize("offset", [-TICK, timedelta(0), TICK])
def test_calendar_and_reference_layers_share_one_availability_rule(
    basis: AvailabilityBasis, offset: timedelta
) -> None:
    """A closing price (calendar layer) and a reference fact (reference layer) with the same
    ``known_at`` are eligible at exactly the same decisions."""
    timing = decision_timing()
    known_at = timing.decision_timestamp + offset
    close = KnownAt(known_at, basis, observed_at=timing.signal_boundary)
    fact: Fact = VehicleTypeFact(OLD, VehicleType.OPERATING_COMPANY)
    store = ReferenceStore([assertion("only", fact, date(2020, 1, 1), None, known_at, basis=basis)])
    resolved = isinstance(
        store.vehicle_type(OLD, on=SIGNAL_DAY, decision=timing.decision_timestamp), Resolved
    )
    assert is_available(close, timing.decision_timestamp) == resolved
    expected = {
        AvailabilityBasis.ACTUAL: offset <= timedelta(0),
        AvailabilityBasis.CONSERVATIVE_BOUND: offset < timedelta(0),
        AvailabilityBasis.ESTIMATED: False,
    }[basis]
    assert resolved == expected


def test_scheduled_monday_holiday_moves_execution_legitimately() -> None:
    holiday = calendar(holidays=(EXECUTION_DAY,))
    timing = weekly_observation_timing(holiday, SIGNAL_DAY, DECISION, TARGET)
    assert timing is not None
    assert timing.execution_session.session_date == date(2026, 10, 20)
    assert timing.label_end_session.session_date == date(2026, 10, 27)


def test_unexpected_closure_before_execution_is_never_shifted() -> None:
    closed = calendar(closures=(EXECUTION_DAY,))
    signal = weekly_signal(closed, SIGNAL_DAY)
    assert signal is not None
    assert signal.signal_session.session_date == SIGNAL_DAY  # the signal itself stands
    with pytest.raises(UnscheduledClosureError, match="not shifted"):
        observation_timing(closed, signal, DECISION, TARGET)


def test_unexpected_closure_of_the_signal_session_is_never_moved_earlier() -> None:
    closed = calendar(closures=(SIGNAL_DAY,))
    with pytest.raises(UnscheduledClosureError):
        weekly_signal(closed, SIGNAL_DAY)  # never Thursday by hindsight
    with pytest.raises(UnscheduledClosureError):
        weekly_observation_timing(closed, SIGNAL_DAY, DECISION, TARGET)


def test_unverified_schedule_fails_closed() -> None:
    realized = calendar()
    unverified = SessionCalendar(
        realized.sessions, realized.coverage, schedule_provenance=ScheduleProvenance.UNVERIFIED
    )
    with pytest.raises(UnverifiedScheduleError):
        weekly_observation_timing(unverified, SIGNAL_DAY, DECISION, TARGET)


def test_decision_is_explicit_and_bounded_by_the_execution_open() -> None:
    """The reference cutoff is the explicit decision, which cannot reach the execution open."""
    late: datetime = ny(EXECUTION_DAY, time(9, 30))
    with pytest.raises(ValueError, match="not before the next session's open"):
        weekly_observation_timing(calendar(), SIGNAL_DAY, late, TARGET)
