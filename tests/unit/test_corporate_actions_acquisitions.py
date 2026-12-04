"""Corporate actions: identity, A. cash, B. stock and C. mixed acquisitions (synthetic)."""

from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    AccountingError,
    Acquisition,
    ActionId,
    ActionStatus,
    CashTiming,
    Consideration,
    ConsiderationSettlement,
    ConsiderationSettlementError,
    CorporateActionConflictError,
    DuplicateCorporateActionError,
    DuplicateEventError,
    EventId,
    InsufficientCashError,
    InvalidAccountingInputError,
    MissingMarkError,
    OutOfOrderEventError,
    PortfolioState,
    TerminatedSecurityError,
    UnknownCorporateActionError,
    apply_event,
    apply_events,
    value_portfolio,
)
from equity_research.security import Provenance, SourceId
from support.synthetic_accounting import (
    SEC_A,
    SEC_B,
    SEC_C,
    START,
    acquisition,
    act,
    at,
    buy,
    dividend,
    entitle,
    mark,
    sell,
    settle,
)

EFF, PAID = 60, 6000
EVIDENCE = Provenance(SourceId("synthetic/vendor-b"), "ma-77", "snap-3")


def holding(a: int | Fraction = 100, cash: int = 0, **more: int) -> PortfolioState:
    extra = {SEC_B: more["b"]} if "b" in more else {}
    return PortfolioState(cash, {SEC_A: a, **extra} if a else extra, START)


# -- identity and validation ------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {},  # nothing at all: use ConfirmedWorthless for zero recovery
        {"cash_per_share": 0},
        {"cash_per_share": 5},  # cash without timing
        {"cash_timing": CashTiming.DEFERRED},  # timing without cash
        {"shares_per_share": 2},  # shares without successor
        {"successor_id": SEC_B},  # successor without shares
        {"cash_per_share": Decimal("-1"), "cash_timing": CashTiming.DEFERRED},
        {"cash_per_share": 1.5, "cash_timing": CashTiming.DEFERRED},
        {"cash_per_share": 1, "cash_timing": CashTiming.DEFERRED, "currency": "EUR"},
        {"successor_id": "SEC-B", "shares_per_share": 1},  # a ticker-like string
    ],
)
def test_consideration_terms_are_validated(kwargs: dict[str, object]) -> None:
    with pytest.raises(InvalidAccountingInputError):
        Consideration(**kwargs)  # type: ignore[arg-type]


def test_acquisition_terms_are_validated() -> None:
    into_itself = Consideration(successor_id=SEC_A, shares_per_share=1)
    with pytest.raises(InvalidAccountingInputError, match="distinct"):
        Acquisition(ActionId("M1"), SEC_A, at(EFF), into_itself, EVIDENCE)
    terms = Consideration(cash_per_share=1, cash_timing=CashTiming.AT_EFFECTIVE)
    with pytest.raises(InvalidAccountingInputError, match="naive"):
        Acquisition(ActionId("M1"), SEC_A, at(EFF).replace(tzinfo=None), terms, EVIDENCE)
    with pytest.raises(InvalidAccountingInputError):
        Acquisition("M1", SEC_A, at(EFF), terms, EVIDENCE)  # type: ignore[arg-type]


def test_economic_identity_ignores_evidence_but_not_terms() -> None:
    base = acquisition("M1", SEC_A, EFF, cash=25)
    other_source = Acquisition(base.action_id, SEC_A, at(EFF), base.consideration, EVIDENCE)
    assert base.economic_terms == other_source.economic_terms
    applied = apply_event(holding(), act("ev-1", base))
    with pytest.raises(DuplicateCorporateActionError):
        apply_event(applied, act("ev-2", other_source))  # same action, other evidence
    with pytest.raises(CorporateActionConflictError):
        apply_event(applied, act("ev-3", acquisition("M1", SEC_B, EFF + 1, cash=25)))
    with pytest.raises(DuplicateEventError):
        apply_event(applied, act("ev-1", acquisition("M2", SEC_B, EFF + 1, cash=1)))


# -- A. cash acquisitions -----------------------------------------------------------------


def test_cash_paid_at_the_boundary() -> None:
    state = apply_event(
        holding(100, cash=7, b=3), act("ev", acquisition("M1", SEC_A, EFF, cash=25))
    )
    assert state.cash == 7 + 2500
    assert dict(state.positions) == {SEC_B: 3}  # unrelated holding untouched
    record = state.corporate_actions[ActionId("M1")]
    assert (record.eligible_quantity, record.cash_amount, record.status) == (
        100,
        2500,
        ActionStatus.COMPLETED,
    )
    assert state.consideration_receivables == ()
    assert SEC_A in state.terminated_securities


def test_deferred_cash_is_a_receivable_not_cash_until_settled() -> None:
    deal = acquisition("M1", SEC_A, EFF, cash=25, deferred=True)
    state = apply_event(holding(100, cash=0), act("ev", deal))
    assert (state.cash, state.consideration_receivables_total) == (0, 2500)
    assert state.corporate_actions[ActionId("M1")].status is ActionStatus.CONSIDERATION_PENDING
    with pytest.raises(InsufficientCashError):  # unpaid consideration cannot fund a buy
        apply_event(state, buy("b1", SEC_B, 1, 1, EFF + 1))
    paid = apply_event(state, settle("set-1", deal, PAID))
    assert (paid.cash, paid.consideration_receivables_total) == (2500, 0)
    record = paid.corporate_actions[ActionId("M1")]
    assert record.status is ActionStatus.CONSIDERATION_SETTLED
    assert (record.settled_by, record.settled_at) == (EventId("set-1"), at(PAID))
    assert record.provenance == deal.provenance  # action evidence
    assert record.settlement_provenance is not None  # settlement evidence
    assert apply_event(paid, buy("b1", SEC_B, 1, 2500, PAID + 1)).cash == 0


def test_settlement_failures_leave_the_state_unchanged() -> None:
    deal = acquisition("M1", SEC_A, EFF, cash=25, deferred=True)
    owed = apply_event(holding(100), act("ev", deal))
    snapshot = apply_event(holding(100), act("ev", deal))
    with pytest.raises(UnknownCorporateActionError):
        apply_event(owed, settle("s", acquisition("M9", SEC_B, EFF, cash=1, deferred=True), PAID))
    with pytest.raises(CorporateActionConflictError):
        apply_event(owed, settle("s", acquisition("M1", SEC_A, EFF, cash=26, deferred=True), PAID))
    with pytest.raises(ConsiderationSettlementError):
        apply_event(owed, settle("s", deal, PAID, amount=Decimal("2499.99")))
    paid = apply_event(owed, settle("s", deal, PAID, amount=2500))
    with pytest.raises(DuplicateCorporateActionError):
        apply_event(paid, settle("s2", deal, PAID + 1))  # a second settlement, new event ID
    with pytest.raises(OutOfOrderEventError):
        apply_event(paid, settle("s3", deal, PAID - 1))
    assert owed == snapshot


def test_settlement_chronology_and_kind_are_validated() -> None:
    deal = acquisition("M1", SEC_A, EFF, cash=25, deferred=True)
    for minute in (EFF, EFF - 1):
        with pytest.raises(InvalidAccountingInputError, match="strictly after"):
            settle("s", deal, minute)
    with pytest.raises(InvalidAccountingInputError, match="no deferred cash"):
        settle("s", acquisition("M2", SEC_A, EFF, cash=25), PAID)
    with pytest.raises(InvalidAccountingInputError, match="only acquisitions"):
        ConsiderationSettlement(EventId("s"), "M1", at(PAID), EVIDENCE)  # type: ignore[arg-type]


def test_settlement_with_other_evidence_settles_the_same_action() -> None:
    deal = acquisition("M1", SEC_A, EFF, cash=25, deferred=True)
    owed = apply_event(holding(100), act("ev", deal))
    same_deal_other_source = Acquisition(
        deal.action_id, SEC_A, at(EFF), deal.consideration, EVIDENCE
    )
    assert apply_event(owed, settle("s", same_deal_other_source, PAID)).cash == 2500


def test_dividend_receivables_survive_the_acquisition() -> None:
    div = dividend("DIV-A-1", SEC_A, Decimal("0.50"), EFF - 10)
    state = apply_events(
        holding(100), [entitle("d1", div), act("ev", acquisition("M1", SEC_A, EFF, cash=25))]
    )
    assert state.receivables_total == 50
    assert state.dividends[div.dividend_id].eligible_quantity == 100


def test_zero_affected_holding_records_the_action_without_value() -> None:
    state = apply_event(
        holding(0, cash=10, b=1), act("ev", acquisition("M1", SEC_A, EFF, cash=25, deferred=True))
    )
    record = state.corporate_actions[ActionId("M1")]
    assert (record.eligible_quantity, record.cash_amount, record.outstanding) == (0, 0, 0)
    assert (state.cash, state.consideration_receivables) == (10, ())
    with pytest.raises(TerminatedSecurityError):  # the security no longer exists
        apply_event(state, buy("b1", SEC_A, 1, 1, EFF + 1))


def test_sale_at_the_boundary_cannot_avoid_the_acquisition() -> None:
    deal = act("ev", acquisition("M1", SEC_A, EFF, cash=25))
    for batch in ([sell("s1", SEC_A, 100, 30, EFF), deal], [deal, sell("s1", SEC_A, 100, 30, EFF)]):
        with pytest.raises(TerminatedSecurityError):
            apply_events(holding(100), batch)
    before = apply_events(holding(100), [sell("s1", SEC_A, 100, 30, EFF - 1), deal])
    assert (before.cash, before.corporate_actions[ActionId("M1")].eligible_quantity) == (3000, 0)


# -- B. stock acquisitions ---------------------------------------------------------------


def test_stock_exchange_uses_the_exact_ratio_and_adds_to_the_successor() -> None:
    deal = acquisition("M1", SEC_A, EFF, successor=SEC_B, shares=Fraction(2, 3))
    state = apply_event(holding(100, cash=5, b=10), act("ev", deal))
    assert dict(state.positions) == {SEC_B: 10 + Fraction(200, 3)}  # fractional, exact
    assert state.cash == 5
    assert state.corporate_actions[ActionId("M1")].share_amount == Fraction(200, 3)


def test_extinguished_security_cannot_be_repurchased_or_resurrected() -> None:
    state = apply_event(
        holding(100, cash=1000), act("ev", acquisition("M1", SEC_A, EFF, successor=SEC_B, shares=1))
    )
    with pytest.raises(TerminatedSecurityError):
        apply_event(state, buy("b1", SEC_A, 1, 1, EFF + 1))
    with pytest.raises(TerminatedSecurityError):  # no shares can be delivered into it
        apply_event(state, act("ev2", acquisition("M2", SEC_C, EFF + 1, successor=SEC_A, shares=1)))
    with pytest.raises(TerminatedSecurityError):  # nor can it be acquired twice
        apply_event(state, act("ev3", acquisition("M3", SEC_A, EFF + 1, cash=1)))
    assert SEC_A != SEC_B  # distinct historical identities, never merged


def test_missing_successor_mark_fails_valuation() -> None:
    state = apply_event(
        holding(100), act("ev", acquisition("M1", SEC_A, EFF, successor=SEC_B, shares=1))
    )
    with pytest.raises(MissingMarkError, match="SEC-B"):
        value_portfolio(state, [mark(SEC_A, 10, EFF)], at(EFF))  # the old mark is useless
    assert value_portfolio(state, [mark(SEC_B, 10, EFF)], at(EFF)).nav == 1000


# -- C. mixed acquisitions ---------------------------------------------------------------


def test_mixed_consideration_applies_both_legs_once_from_the_original_holding() -> None:
    deal = acquisition(
        "M1",
        SEC_A,
        EFF,
        cash=Decimal("12.50"),
        deferred=True,
        successor=SEC_B,
        shares=Fraction(1, 2),
    )
    state = apply_event(holding(100, cash=3), act("ev", deal))
    assert dict(state.positions) == {SEC_B: 50}
    assert (state.cash, state.consideration_receivables_total) == (3, 1250)
    valuation = value_portfolio(state, [mark(SEC_B, 20, EFF)], at(EFF))
    assert (valuation.cash, valuation.holdings_value, valuation.consideration_value) == (
        3,
        1000,
        1250,
    )
    assert valuation.nav == 3 + 1000 + 1250
    with pytest.raises(TerminatedSecurityError):  # no double extinguishment
        apply_event(state, act("ev2", acquisition("M2", SEC_A, EFF + 1, cash=1)))
    with pytest.raises(DuplicateCorporateActionError):  # no double consideration
        apply_event(state, act("ev3", deal))


def test_failed_mixed_batch_is_atomic() -> None:
    deal = acquisition("M1", SEC_A, EFF, cash=25, successor=SEC_B, shares=1)
    base = holding(100, cash=0)
    with pytest.raises(AccountingError):
        apply_events(base, [act("ev", deal), buy("b1", SEC_C, 1, 2501, EFF)])
    assert base == holding(100, cash=0)
    ok = apply_events(base, [act("ev", deal), buy("b1", SEC_C, 1, 2500, EFF)])
    assert (ok.cash, dict(ok.positions)) == (0, {SEC_B: 100, SEC_C: 1})
