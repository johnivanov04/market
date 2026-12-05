"""Phase 1C integration: failures propagate across components instead of being guessed away.

Synthetic data only. Each test crosses at least two layers (reference data, timing,
accounting, valuation). Unit tests already cover each layer's own rules in depth.
"""

from datetime import date, datetime, time
from fractions import Fraction

import pytest

from equity_research.accounting import (
    AccountingEvent,
    Acquisition,
    ActionId,
    AmbiguousCorporateActionError,
    CashDividend,
    CashTiming,
    ClaimResolution,
    Consideration,
    ConsiderationSettlement,
    CorporateActionEvent,
    DividendEntitlement,
    DividendId,
    DividendPayment,
    EventId,
    InvalidAccountingInputError,
    Mark,
    MissingMarkError,
    OutOfOrderEventError,
    PortfolioState,
    RestrictedSecurityError,
    Side,
    Spinoff,
    StaleMarkError,
    StockSplit,
    Trade,
    UnresolvedTerminalOutcome,
    UnresolvedTerminalOutcomeError,
    apply_event,
    apply_events,
    value_portfolio,
)
from equity_research.calendar import weekly_observation_timing
from equity_research.config import load_phase1_config
from equity_research.security import (
    AmbiguousIdentity,
    Conflict,
    InstrumentType,
    InstrumentTypeFact,
    ListingStatus,
    ListingStatusFact,
    Provenance,
    ReferenceRecord,
    ReferenceStore,
    Resolved,
    SecurityId,
    SourceId,
    SymbolNamespace,
    TickerFact,
    UnresolvedIdentityError,
    VehicleType,
    VehicleTypeFact,
    require_identity,
    require_resolved,
)
from support.synthetic_accounting import BASE_YAML
from support.synthetic_calendars import ny, weekday_calendar
from support.synthetic_references import assertion, ts

CONFIG = load_phase1_config(BASE_YAML)
CALENDAR = weekday_calendar(date(2026, 10, 5), date(2026, 11, 8))
US = SymbolNamespace("US")
SOURCE = SourceId("synthetic/integration")
SIGNAL_DAY = date(2026, 10, 16)
DECISION = ny(SIGNAL_DAY, time(18, 30))
P, Q, R, S, T = (SecurityId(f"SEC-{c}") for c in "PQRST")


def evidence(key: str) -> Provenance:
    return Provenance(SOURCE, key, "synthetic-snapshot-1")


def opening(day: date) -> datetime:
    return CALENDAR.session(day).regular_open


def marks(when: datetime, **prices: Fraction | int) -> list[Mark]:
    return [Mark(SecurityId(f"SEC-{name}"), price, when) for name, price in prices.items()]


def attach_price(store: ReferenceStore, symbol: str, day: date, price: int) -> Mark:
    """How a price row must be keyed: through the two-way identity check, never by picking a
    candidate. (Illustration only; no price ingestion exists.)"""
    security = require_identity(
        store.resolve_ticker_identity(US, symbol, on=day, decision=DECISION)
    )
    return Mark(security, price, opening(day))


# -- A. ambiguous identity ---------------------------------------------------------------------


def test_forward_ambiguity_blocks_price_attachment() -> None:
    store = ReferenceStore(
        [
            assertion("d-1", TickerFact(P, US, "DUPE"), date(2026, 1, 1), None, ts(2026, 1, 2)),
            assertion("d-2", TickerFact(Q, US, "DUPE"), date(2026, 10, 14), None, ts(2026, 10, 2)),
        ]
    )
    result = store.resolve_ticker_identity(US, "DUPE", on=SIGNAL_DAY, decision=DECISION)
    assert isinstance(result, AmbiguousIdentity)
    assert isinstance(result.forward, Conflict)
    assert result.forward.values == (P, Q)  # every candidate reported, none chosen
    with pytest.raises(UnresolvedIdentityError):
        attach_price(store, "DUPE", SIGNAL_DAY, 10)
    with pytest.raises(UnresolvedIdentityError):  # the one-way lookup refuses too
        require_resolved(store.security_for_ticker(US, "DUPE", on=SIGNAL_DAY, decision=DECISION))
    # Before the second assignment the mapping was one-to-one.
    assert attach_price(store, "DUPE", date(2026, 10, 13), 10).security_id == P


def test_reverse_ambiguity_blocks_price_attachment_although_one_way_lookup_resolves() -> None:
    store = ReferenceStore(
        [
            assertion("o-1", TickerFact(R, US, "ONE"), date(2026, 1, 1), None, ts(2026, 1, 2)),
            assertion("o-2", TickerFact(R, US, "TWO"), date(2026, 1, 1), None, ts(2026, 1, 2)),
        ]
    )
    forward = store.security_for_ticker(US, "ONE", on=SIGNAL_DAY, decision=DECISION)
    assert isinstance(forward, Resolved)
    assert forward.value == R  # one-way looks fine
    with pytest.raises(UnresolvedIdentityError):
        attach_price(store, "ONE", SIGNAL_DAY, 10)


# -- B. unresolved terminal outcome ------------------------------------------------------------

T1, T2, T3, T4, T5, T6 = (opening(date(2026, 10, d)) for d in (12, 13, 14, 15, 16, 19))
DIV_Q = CashDividend(DividendId("DIV-Q"), Q, 2, T1, evidence("DIV-Q"))
DEAL_R = Acquisition(
    ActionId("MA-R"),
    R,
    T2,
    Consideration(
        cash_per_share=3, cash_timing=CashTiming.DEFERRED, successor_id=None, shares_per_share=0
    ),
    evidence("MA-R"),
)
CLAIM = UnresolvedTerminalOutcome(ActionId("UT-P"), P, T3, evidence("UT-P"))
BEFORE_CLAIM: tuple[AccountingEvent, ...] = (
    DividendEntitlement(EventId("ent-q"), DIV_Q),
    CorporateActionEvent(EventId("deal-r"), DEAL_R),
)


def frozen_portfolio() -> PortfolioState:
    start = PortfolioState(100, {P: 10, Q: 5, R: 4}, ny(date(2026, 10, 9), time(18, 30)))
    return apply_events(start, [*BEFORE_CLAIM, CorporateActionEvent(EventId("claim-p"), CLAIM)])


def test_unresolved_outcome_preserves_ownership_and_blocks_complete_nav() -> None:
    frozen = frozen_portfolio()
    assert frozen.quantity(P) == 10  # ownership preserved, not written off
    with pytest.raises(UnresolvedTerminalOutcomeError) as failure:
        value_portfolio(frozen, marks(T3, P=1, Q=20), T3)  # a mark cannot bypass it
    assert (failure.value.security_id, failure.value.action_id) == (P, CLAIM.action_id)
    with pytest.raises(RestrictedSecurityError):
        apply_event(frozen, Trade(EventId("sell-p"), P, Side.SELL, 1, 1, T4, 0))


def test_unrelated_payments_proceed_but_nav_stays_unavailable() -> None:
    paid = apply_events(
        frozen_portfolio(),
        [
            DividendPayment(EventId("pay-q"), DIV_Q, T4, evidence("pay-q")),
            ConsiderationSettlement(EventId("set-r"), DEAL_R, T5, evidence("set-r")),
        ],
    )
    assert paid.cash == 100 + 5 * 2 + 4 * 3  # 122: both receivables became cash
    assert paid.receivables_total == paid.consideration_receivables_total == 0
    with pytest.raises(UnresolvedTerminalOutcomeError):
        value_portfolio(paid, marks(T5, P=1, Q=20), T5)


def test_later_resolution_values_only_from_the_later_state() -> None:
    frozen = frozen_portfolio()
    outcome = Acquisition(
        ActionId("MA-P"),
        P,
        T6,
        Consideration(
            cash_per_share=Fraction(3, 2),
            cash_timing=CashTiming.AT_EFFECTIVE,
            successor_id=None,
            shares_per_share=0,
        ),
        evidence("MA-P"),
    )
    resolved = apply_event(frozen, ClaimResolution(EventId("res-p"), CLAIM.action_id, outcome))
    # cash 100 + 15 from P; Q 5 x 20; dividend receivable 10; consideration receivable 12
    assert value_portfolio(resolved, marks(T6, Q=20), T6).nav == 115 + 100 + 10 + 12
    with pytest.raises(InvalidAccountingInputError):  # never back-dated to the claim period
        value_portfolio(resolved, marks(T5, Q=20), T5)
    with pytest.raises(UnresolvedTerminalOutcomeError):  # the earlier state is unchanged
        value_portfolio(frozen, marks(T6, P=1, Q=20), T6)
    assert frozen.quantity(P) == 10
    assert P not in resolved.positions


# -- C. missing successor or child mark --------------------------------------------------------


def test_received_securities_cannot_be_omitted_from_valuation() -> None:
    start = PortfolioState(0, {P: 10}, T1)
    spun = apply_event(
        start,
        CorporateActionEvent(
            EventId("sp"), Spinoff(ActionId("SP"), P, S, Fraction(1, 2), T2, evidence("SP"))
        ),
    )
    with pytest.raises(MissingMarkError, match="SEC-S"):
        value_portfolio(spun, marks(T2, P=9), T2)
    assert value_portfolio(spun, marks(T2, P=9, S=2), T2).nav == 90 + 10
    stock_deal = Acquisition(
        ActionId("MA-PT"),
        P,
        T2,
        Consideration(cash_per_share=0, cash_timing=None, successor_id=T, shares_per_share=2),
        evidence("MA-PT"),
    )
    merged = apply_event(start, CorporateActionEvent(EventId("ma"), stock_deal))
    with pytest.raises(MissingMarkError, match="SEC-T"):
        value_portfolio(merged, marks(T2, P=9), T2)  # the old target's mark is no substitute
    with pytest.raises(StaleMarkError):
        value_portfolio(merged, marks(T1, T=5), T2)  # nor is a pre-deal successor mark


# -- D. invalid simultaneous corporate actions -------------------------------------------------


@pytest.mark.parametrize(
    "second",
    [
        Spinoff(ActionId("SP-Q"), Q, S, 1, T2, evidence("SP-Q")),  # touches the successor
        Acquisition(
            ActionId("MA-S"),
            S,
            T2,
            Consideration(
                cash_per_share=1,
                cash_timing=CashTiming.AT_EFFECTIVE,
                successor_id=None,
                shares_per_share=0,
            ),
            evidence("MA-S"),
        ),  # touches the child below
    ],
)
def test_overlapping_simultaneous_transformations_fail_atomically(
    second: Spinoff | Acquisition,
) -> None:
    start = PortfolioState(50, {P: 10, Q: 3, S: 1}, T1)
    if isinstance(second, Spinoff):
        first: Acquisition | Spinoff = Acquisition(
            ActionId("MA-PQ"),
            P,
            T2,
            Consideration(cash_per_share=0, cash_timing=None, successor_id=Q, shares_per_share=1),
            evidence("MA-PQ"),
        )
    else:
        first = Spinoff(ActionId("SP-PS"), P, S, 1, T2, evidence("SP-PS"))
    batch: list[AccountingEvent] = [
        CorporateActionEvent(EventId("e1"), first),
        CorporateActionEvent(EventId("e2"), second),
        Trade(EventId("e3"), R, Side.BUY, 1, 1, T2, 0),
    ]
    for order in (batch, batch[::-1]):
        with pytest.raises(AmbiguousCorporateActionError):
            apply_events(start, order)
    with pytest.raises(AmbiguousCorporateActionError):  # no incremental bypass
        apply_event(apply_event(start, batch[0]), batch[1])
    assert dict(start.positions) == {P: 10, Q: 3, S: 1}
    assert start.cash == 50


def test_split_of_a_spinoff_child_at_the_spinoff_instant_is_ambiguous() -> None:
    start = PortfolioState(0, {P: 10, S: 2}, T1)
    batch: list[AccountingEvent] = [
        CorporateActionEvent(EventId("sp"), Spinoff(ActionId("SP"), P, S, 1, T2, evidence("SP"))),
        StockSplit(EventId("split-s"), S, 2, 1, T2, evidence("split-s")),
    ]
    with pytest.raises(AmbiguousCorporateActionError):
        apply_events(start, batch)


# -- E. future information -----------------------------------------------------------------------

DECISION_RECORDS: tuple[ReferenceRecord, ...] = (
    assertion(
        "it-1",
        InstrumentTypeFact(P, InstrumentType.COMMON_EQUITY),
        date(2020, 1, 1),
        None,
        ts(2020, 1, 2),
    ),
    assertion(
        "vt-1",
        VehicleTypeFact(P, VehicleType.OPERATING_COMPANY),
        date(2020, 1, 1),
        None,
        ts(2020, 1, 2),
    ),
    assertion(
        "ls-1",
        ListingStatusFact(P, ListingStatus.EXCHANGE_LISTED),
        date(2020, 1, 1),
        None,
        ts(2020, 1, 2),
    ),
)
LATER_RECORDS: tuple[ReferenceRecord, ...] = (
    # After the later acquisition, the listing is closed and replaced...
    assertion(
        "ls-2",
        ListingStatusFact(P, ListingStatus.EXCHANGE_LISTED),
        date(2020, 1, 1),
        date(2026, 10, 21),
        ny(date(2026, 10, 21), time(8)),
        supersedes=["ls-1"],
    ),
    assertion(
        "ls-3",
        ListingStatusFact(P, ListingStatus.NOT_TRADING),
        date(2026, 10, 21),
        None,
        ny(date(2026, 10, 21), time(8)),
    ),
    # ...and a retroactive reclassification is published.
    assertion(
        "vt-2",
        VehicleTypeFact(P, VehicleType.SPECIAL_PURPOSE_ACQUISITION_COMPANY),
        date(2020, 1, 1),
        None,
        ny(date(2026, 10, 23), time(8)),
        supersedes=["vt-1"],
    ),
)


def decision_inputs(store: ReferenceStore) -> tuple[object, ...]:
    """The resolved reference inputs a decision at ``DECISION`` may use (or a typed error)."""
    on = SIGNAL_DAY
    return (
        require_resolved(store.instrument_type(P, on=on, decision=DECISION)),
        require_resolved(store.vehicle_type(P, on=on, decision=DECISION)),
        require_resolved(store.listing_status(P, on=on, decision=DECISION)),
    )


def test_later_history_cannot_alter_an_earlier_decision() -> None:
    timing = weekly_observation_timing(CALENDAR, SIGNAL_DAY, DECISION, CONFIG.primary_target)
    assert timing is not None
    assert timing.decision_timestamp == DECISION
    without = decision_inputs(ReferenceStore(DECISION_RECORDS))
    with_later = decision_inputs(ReferenceStore(DECISION_RECORDS + LATER_RECORDS))
    assert (
        with_later
        == without
        == (
            InstrumentType.COMMON_EQUITY,
            VehicleType.OPERATING_COMPANY,
            ListingStatus.EXCHANGE_LISTED,
        )
    )
    # The complete economic history includes the later acquisition of P.
    start = PortfolioState(10, {P: 10}, DECISION)
    full = apply_events(
        start,
        [
            Trade(EventId("buy-q"), Q, Side.BUY, 1, 10, timing.execution_timestamp, 0),
            CorporateActionEvent(
                EventId("ma-p"),
                Acquisition(
                    ActionId("MA-P"),
                    P,
                    opening(date(2026, 10, 20)),
                    Consideration(
                        cash_per_share=50,
                        cash_timing=CashTiming.AT_EFFECTIVE,
                        successor_id=None,
                        shares_per_share=0,
                    ),
                    evidence("MA-P"),
                ),
            ),
        ],
    )
    # The full-history state cannot be valued at the decision or the execution...
    with pytest.raises(InvalidAccountingInputError):
        value_portfolio(full, marks(timing.execution_timestamp, Q=10), timing.execution_timestamp)
    # ...and its later cash cannot fund an earlier trade.
    with pytest.raises(OutOfOrderEventError):
        apply_event(
            full, Trade(EventId("early"), Q, Side.BUY, 1, 10, timing.execution_timestamp, 0)
        )
    # At the execution boundary only the events through it exist: no acquisition proceeds.
    boundary = apply_event(
        start, Trade(EventId("buy-q"), Q, Side.BUY, 1, 10, timing.execution_timestamp, 0)
    )
    assert boundary.cash == 0
    assert not boundary.corporate_actions
