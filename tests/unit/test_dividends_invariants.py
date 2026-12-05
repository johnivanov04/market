"""Cash dividends: direct-construction invariants, payment evidence, initialization
boundaries and simultaneous-event checks (1C.3B hardening, synthetic only).

Direct construction is checked for structural consistency with the state's own history.
That is not proof that the history happened.
"""

from datetime import UTC, datetime
from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    CashDividend,
    DividendConflictError,
    DividendEntitlement,
    DividendPayment,
    DividendRecord,
    DividendStatus,
    DuplicateDividendError,
    DuplicateEventError,
    EventId,
    EventRank,
    InsufficientCashError,
    InvalidAccountingInputError,
    OutOfOrderEventError,
    PortfolioState,
    Side,
    Trade,
    UnknownDividendError,
    apply_event,
    apply_events,
    value_portfolio,
)
from equity_research.security import Provenance, SecurityId, SourceId
from support.synthetic_accounting import (
    SEC_A,
    SEC_B,
    START,
    at,
    buy,
    dividend,
    entitle,
    mark,
    pay,
    split,
)

EX, PAID = 60, 600
DIV = dividend("DIV-A-1", SEC_A, Decimal("0.25"), EX)
PAY_EVIDENCE = Provenance(SourceId("synthetic/dividend-payments"), "pay-rec-1", "snap-9")
ENT, PAY = EventId("ent-1"), EventId("pay-1")


def restored(
    record: DividendRecord,
    as_of: int,
    last_rank: EventRank | None = None,
    splits_at_as_of: frozenset[SecurityId] = frozenset(),
) -> PortfolioState:
    """A directly constructed state whose history contains ``record``'s events."""
    ids = frozenset(i for i in (record.entitled_by, record.paid_by) if i is not None)
    return PortfolioState(
        0,
        {SEC_A: 100},
        at(as_of),
        last_rank,
        ids,
        splits_at_as_of,
        dividends={record.dividend_id: record},
    )


# -- direct-construction invariants ---------------------------------------------------


def test_record_amount_is_derived_exactly_and_cannot_contradict_the_quantity() -> None:
    record = DividendRecord(DIV, Fraction(7, 3), ENT)
    assert record.amount == Fraction(7, 12)  # never supplied by the caller
    zero = DividendRecord(DIV, 0, ENT)
    assert (zero.amount, zero.outstanding, zero.status) == (0, 0, DividendStatus.NO_ENTITLEMENT)
    with pytest.raises(InvalidAccountingInputError):
        DividendRecord(DIV, Fraction(-1, 3), ENT)


@pytest.mark.parametrize(
    "settlement",
    [
        (PAY, None, None),
        (None, at(PAID), None),
        (None, None, PAY_EVIDENCE),
        (PAY, at(PAID), None),
        (None, at(PAID), PAY_EVIDENCE),
    ],
)
def test_settlement_metadata_is_all_or_nothing(settlement: tuple[object, ...]) -> None:
    with pytest.raises(InvalidAccountingInputError, match="together"):
        DividendRecord(DIV, 1, ENT, *settlement)  # type: ignore[arg-type]


def test_settled_record_requires_payment_strictly_after_entitlement() -> None:
    for minute in (EX, EX - 1):
        with pytest.raises(InvalidAccountingInputError, match="after entitled_at"):
            DividendRecord(DIV, 1, ENT, PAY, at(minute), PAY_EVIDENCE)
    paid = DividendRecord(DIV, 1, ENT, PAY, at(PAID), PAY_EVIDENCE)
    assert (paid.status, paid.outstanding, paid.payment_provenance) == (
        DividendStatus.SETTLED,
        0,
        PAY_EVIDENCE,
    )


def test_state_rejects_lifecycle_steps_after_its_accounting_time() -> None:
    with pytest.raises(InvalidAccountingInputError, match="after the state's accounting time"):
        restored(DividendRecord(DIV, 100, ENT), EX - 1, last_rank=EventRank.BUY)
    paid = DividendRecord(DIV, 100, ENT, PAY, at(PAID), PAY_EVIDENCE)
    with pytest.raises(InvalidAccountingInputError, match="after the state's accounting time"):
        restored(paid, PAID - 1, last_rank=EventRank.BUY)
    assert restored(paid, PAID + 1).receivables == ()


def test_state_requires_record_event_ids_among_applied_events() -> None:
    record = DividendRecord(DIV, 100, ENT)
    with pytest.raises(InvalidAccountingInputError, match="not an applied event"):
        PortfolioState(0, {}, at(EX + 1), dividends={record.dividend_id: record})
    # Consistent tracking is what makes re-use of the entitling event ID detectable.
    state = restored(record, EX + 1)
    with pytest.raises(DuplicateEventError):
        apply_event(state, buy("ent-1", SEC_B, 1, 1, EX + 2))


def test_state_cursor_must_have_reached_a_step_taken_at_as_of() -> None:
    record = DividendRecord(DIV, 100, ENT)
    for rank in (None, EventRank.SPLIT):
        with pytest.raises(InvalidAccountingInputError, match="requires last_rank"):
            restored(record, EX, last_rank=rank)
    # With a consistent cursor, a same-security split at that instant still fails closed.
    state = restored(record, EX, last_rank=EventRank.DIVIDEND_ENTITLEMENT)
    with pytest.raises(OutOfOrderEventError):
        apply_event(state, split("x1", SEC_A, 2, 1, EX))
    with pytest.raises(InvalidAccountingInputError, match="ambiguous"):
        restored(
            record, EX, last_rank=EventRank.DIVIDEND_ENTITLEMENT, splits_at_as_of=frozenset({SEC_A})
        )


def test_caller_owned_inputs_cannot_alter_records_or_state() -> None:
    record = DividendRecord(DIV, 100, ENT)
    source = {record.dividend_id: record}
    ids = {ENT}
    state = PortfolioState(0, {}, at(EX + 1), applied_event_ids=frozenset(ids), dividends=source)
    source.clear()
    ids.clear()
    assert state.receivables == (record,)
    assert ENT in state.applied_event_ids
    with pytest.raises(AttributeError):
        record.eligible_quantity = Fraction(1)  # type: ignore[misc]


# -- payment identity and evidence --------------------------------------------------------


def _same_dividend_other_evidence(**changes: object) -> CashDividend:
    terms: dict[str, object] = {
        "dividend_id": DIV.dividend_id,
        "security_id": DIV.security_id,
        "amount_per_share": DIV.amount_per_share,
        "entitled_at": DIV.entitled_at,
        "provenance": Provenance(SourceId("synthetic/vendor-b"), "div-77", "snap-2"),
    }
    terms.update(changes)
    return CashDividend(**terms)  # type: ignore[arg-type]


def test_payment_with_different_valid_provenance_settles_the_receivable() -> None:
    # Defect fixed in this pass: full-record equality rejected this as a conflict.
    owed = apply_event(PortfolioState(0, {SEC_A: 100}, START), entitle("ent-1", DIV))
    payment = DividendPayment(PAY, _same_dividend_other_evidence(), at(PAID), PAY_EVIDENCE)
    paid = apply_event(owed, payment)
    record = paid.dividends[DIV.dividend_id]
    assert paid.cash == 25
    assert record.provenance == DIV.provenance  # entitlement evidence kept
    assert record.payment_provenance == PAY_EVIDENCE  # payment evidence kept
    assert DIV.economic_terms == payment.dividend.economic_terms


@pytest.mark.parametrize(
    "changes",
    [
        {"security_id": SEC_B},
        {"amount_per_share": Decimal("0.26")},
        {"entitled_at": at(EX + 1)},
    ],
    ids=["security", "rate", "entitlement-time"],
)
def test_matching_provenance_cannot_bypass_economic_conflicts(changes: dict[str, object]) -> None:
    owed = apply_event(PortfolioState(0, {SEC_A: 100}, START), entitle("ent-1", DIV))
    conflicting = _same_dividend_other_evidence(provenance=DIV.provenance, **changes)
    with pytest.raises(DividendConflictError):
        apply_event(owed, DividendPayment(PAY, conflicting, at(PAID), DIV.provenance))


def test_re_entitlement_from_another_source_is_a_duplicate_not_a_new_dividend() -> None:
    owed = apply_event(PortfolioState(0, {SEC_A: 100}, START), entitle("ent-1", DIV))
    with pytest.raises(DuplicateDividendError):
        apply_event(owed, DividendEntitlement(EventId("ent-2"), _same_dividend_other_evidence()))


# -- initialization and temporal boundaries --------------------------------------------


def _june(day: int) -> datetime:
    return datetime(2026, 6, day, 13, 30, tzinfo=UTC)


def test_new_portfolio_cannot_collect_a_dividend_entitled_before_it_existed() -> None:
    terms = CashDividend(DIV.dividend_id, SEC_A, Decimal("0.25"), _june(1), DIV.provenance)
    started = PortfolioState.initial(Decimal("1000"), _june(5))
    owns = apply_event(started, Trade(EventId("b1"), SEC_A, Side.BUY, 100, 1, _june(6), 0))
    payment = DividendPayment(PAY, terms, _june(15), PAY_EVIDENCE)
    with pytest.raises(UnknownDividendError):  # never manufactured from June 15 holdings
        apply_event(owns, payment)
    with pytest.raises(OutOfOrderEventError):  # nor can the June 1 entitlement be inserted
        apply_event(owns, DividendEntitlement(ENT, terms))
    with pytest.raises(OutOfOrderEventError):
        apply_event(started, DividendEntitlement(ENT, terms))
    assert owns.cash == 900


def test_entitlement_exactly_at_initialization_uses_the_initial_holding() -> None:
    cash_only = apply_event(PortfolioState.initial(100, at(EX)), entitle("ent-1", DIV))
    assert cash_only.dividends[DIV.dividend_id].status is DividendStatus.NO_ENTITLEMENT
    with_shares = apply_event(PortfolioState(0, {SEC_A: 100}, at(EX)), entitle("ent-1", DIV))
    assert with_shares.receivables_total == 25


def test_unapplied_future_dividend_events_do_not_enter_present_value() -> None:
    owed = apply_event(PortfolioState(0, {SEC_A: 100}, START), entitle("ent-1", DIV))
    present = value_portfolio(owed, [mark(SEC_A, 10, EX + 1)], at(EX + 1))
    assert (present.cash, present.receivables_value) == (0, 25)  # payment not yet applied
    paid = apply_event(owed, pay("pay-1", DIV, PAID))
    with pytest.raises(InvalidAccountingInputError, match="before the state"):
        value_portfolio(paid, [mark(SEC_A, 10, EX + 1)], at(EX + 1))


# -- simultaneous events ------------------------------------------------------------------


def test_same_timestamp_entitlement_cannot_fund_a_purchase() -> None:
    state = PortfolioState(0, {SEC_A: 100}, START)
    for batch in (
        [entitle("ent-1", DIV), buy("b1", SEC_B, 1, 25, EX)],
        [buy("b1", SEC_B, 1, 25, EX), entitle("ent-1", DIV)],
    ):
        with pytest.raises(InsufficientCashError):
            apply_events(state, batch)
    assert state.dividends == {}


def test_failed_batch_leaves_no_partial_credit_or_receivable() -> None:
    owed = apply_event(PortfolioState(0, {SEC_A: 100, SEC_B: 10}, START), entitle("ent-1", DIV))
    later = dividend("DIV-B-1", SEC_B, 1, PAID)
    batch = [pay("pay-1", DIV, PAID), entitle("ent-2", later), buy("b1", SEC_B, 1, 26, PAID)]
    with pytest.raises(InsufficientCashError):
        apply_events(owed, batch)
    assert owed.cash == 0
    assert [str(r.dividend_id) for r in owed.receivables] == ["DIV-A-1"]
