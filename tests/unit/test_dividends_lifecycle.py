"""Cash dividends: A. entitlement, B. payment, E. cash restrictions (synthetic only)."""

from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    AccountingError,
    CashDividend,
    DividendConflictError,
    DividendEntitlement,
    DividendId,
    DividendPaymentError,
    DividendRecord,
    DividendStatus,
    DuplicateDividendError,
    DuplicateEventError,
    EventId,
    InsufficientCashError,
    InvalidAccountingInputError,
    OutOfOrderEventError,
    PortfolioState,
    Trade,
    UnknownDividendError,
    apply_event,
    apply_events,
)
from equity_research.security import Provenance, SourceId
from support.synthetic_accounting import (
    SEC_A,
    SEC_B,
    START,
    at,
    buy,
    dividend,
    entitle,
    pay,
    sell,
)

EX = 60  # the normalized entitlement boundary, minutes after START
PAID = 600  # the actual payment time
DIV = dividend("DIV-A-1", SEC_A, Decimal("0.25"), EX)


def holding(quantity: int | Fraction = 100, cash: int | Decimal = 0) -> PortfolioState:
    return PortfolioState(cash, {SEC_A: quantity} if quantity else {}, START)


def entitled(quantity: int | Fraction = 100, cash: int | Decimal = 0) -> PortfolioState:
    return apply_event(holding(quantity, cash), entitle("ent-1", DIV))


# -- representation -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("amount_per_share", 0),
        ("amount_per_share", Decimal("-0.01")),
        ("amount_per_share", Decimal("NaN")),
        ("amount_per_share", Decimal("Infinity")),
        ("amount_per_share", 0.25),
        ("currency", "EUR"),
        ("currency", "usd"),
        ("security_id", "ABC"),  # a ticker is never an identity
        ("entitled_at", at(EX).replace(tzinfo=None)),
        ("provenance", None),
        ("dividend_id", "DIV-A-1"),
    ],
)
def test_cash_dividend_terms_are_validated(field: str, value: object) -> None:
    terms: dict[str, object] = {
        "dividend_id": DividendId("DIV-A-1"),
        "security_id": SEC_A,
        "amount_per_share": Decimal("0.25"),
        "entitled_at": at(EX),
        "provenance": Provenance(SourceId("synthetic/dividends"), "r1", "snap-1"),
        "currency": "USD",
    }
    terms[field] = value
    with pytest.raises(InvalidAccountingInputError):
        CashDividend(**terms)  # type: ignore[arg-type]


def test_dividend_identity_is_distinct_from_accounting_event_identity() -> None:
    state = entitled()
    (record,) = state.receivables
    assert record.dividend_id == DividendId("DIV-A-1")
    assert record.entitled_by == EventId("ent-1")
    assert EventId("ent-1") in state.applied_event_ids
    with pytest.raises(InvalidAccountingInputError):
        DividendEntitlement("ent-1", DIV)  # type: ignore[arg-type]


# -- A. entitlement -------------------------------------------------------------------


def test_ordinary_100_share_entitlement() -> None:
    before = holding(100, cash=7)
    after = apply_event(before, entitle("ent-1", DIV))
    (record,) = after.receivables
    assert (record.eligible_quantity, record.amount) == (100, 25)
    assert record.status is DividendStatus.OUTSTANDING
    assert (record.security_id, record.amount_per_share) == (SEC_A, Fraction(1, 4))
    assert (record.entitled_at, record.provenance) == (at(EX), DIV.provenance)
    assert after.cash == before.cash == 7  # recognition moves no cash
    assert after.positions == before.positions
    assert after.receivables_total == 25


def test_fractional_shares_earn_exact_proportionate_entitlements() -> None:
    (record,) = entitled(Fraction(100, 3)).receivables
    assert record.amount == Fraction(25, 3)  # 100/3 x 1/4, no rounding


def test_zero_holding_is_recorded_as_processed_with_no_entitlement() -> None:
    state = apply_event(holding(0), entitle("ent-1", DIV))
    record = state.dividends[DividendId("DIV-A-1")]
    assert (record.eligible_quantity, record.amount) == (0, 0)
    assert record.status is DividendStatus.NO_ENTITLEMENT
    assert state.receivables == ()
    # Processed-with-nothing-owed is distinguishable from never processed.
    assert DividendId("DIV-B-1") not in state.dividends


def test_multiple_securities_each_earn_on_their_own_holding() -> None:
    state = PortfolioState(0, {SEC_A: 100, SEC_B: 40}, START)
    div_b = dividend("DIV-B-1", SEC_B, Decimal("1.10"), EX)
    after = apply_events(state, [entitle("e1", DIV), entitle("e2", div_b)])
    assert [(r.security_id, r.amount) for r in after.receivables] == [(SEC_A, 25), (SEC_B, 44)]


def test_multiple_dividends_of_one_security_remain_distinct() -> None:
    regular = DIV
    special = dividend("DIV-A-1S", SEC_A, Decimal("2.00"), EX)  # same ex boundary
    next_quarter = dividend("DIV-A-2", SEC_A, Decimal("0.25"), EX + 1000)
    state = apply_events(
        holding(100),
        [entitle("e1", regular), entitle("e2", special), entitle("e3", next_quarter)],
    )
    assert [(str(r.dividend_id), r.amount) for r in state.receivables] == [
        ("DIV-A-1", 25),
        ("DIV-A-1S", 200),
        ("DIV-A-2", 25),
    ]
    assert state.receivables_total == 250  # never merged, summed only for reporting


@pytest.mark.parametrize(
    ("trade", "eligible"),
    [
        (buy("t", SEC_A, 50, 1, EX - 1), 150),  # bought before the boundary: earns
        (buy("t", SEC_A, 50, 1, EX), 100),  # bought at the boundary: does not earn
        (sell("t", SEC_A, 100, 1, EX - 1), 0),  # sold before the boundary: nothing
        (sell("t", SEC_A, 40, 1, EX - 1), 60),
        (sell("t", SEC_A, 100, 1, EX), 100),  # sold at the boundary: keeps the dividend
        (sell("t", SEC_A, 100, 1, EX + 1), 100),  # sold after: keeps it
    ],
    ids=["buy-before", "buy-at", "sell-all-before", "sell-some-before", "sell-at", "sell-after"],
)
def test_entitlement_uses_the_holding_immediately_before_the_boundary(
    trade: Trade, eligible: int
) -> None:
    for batch in ([trade, entitle("ent-1", DIV)], [entitle("ent-1", DIV), trade]):
        state = apply_events(holding(100, cash=100), batch)
        record = state.dividends[DividendId("DIV-A-1")]
        assert record.eligible_quantity == eligible
        assert record.amount == eligible * Fraction(1, 4)


def test_complete_liquidation_before_payment_keeps_the_receivable() -> None:
    sold = apply_event(entitled(100), sell("s1", SEC_A, 100, 50, EX + 5))
    assert dict(sold.positions) == {}
    assert sold.cash == 5000
    (record,) = sold.receivables
    assert record.amount == 25
    paid = apply_event(sold, pay("pay-1", DIV, PAID))
    assert paid.cash == 5025
    assert paid.receivables == ()


def test_purchase_after_entitlement_does_not_increase_the_receivable() -> None:
    more = apply_event(entitled(100, cash=1000), buy("b1", SEC_A, 400, 1, EX + 5))
    assert more.quantity(SEC_A) == 500
    assert more.receivables_total == 25
    assert apply_event(more, pay("pay-1", DIV, PAID)).cash == 600 + 25


def test_state_owns_its_dividend_records() -> None:
    record = DividendRecord(DIV, 100, EventId("ent-1"))
    source = {DividendId("DIV-A-1"): record}
    applied = frozenset({EventId("ent-1")})
    state = PortfolioState(0, {}, at(EX + 1), applied_event_ids=applied, dividends=source)
    source.clear()
    assert state.receivables == (record,)
    with pytest.raises(TypeError):
        state.dividends[DividendId("X")] = record  # type: ignore[index]
    with pytest.raises(InvalidAccountingInputError):
        PortfolioState(
            0, {}, at(EX + 1), applied_event_ids=applied, dividends={DividendId("WRONG"): record}
        )
    with pytest.raises(InvalidAccountingInputError):
        DividendRecord(DIV, -1, EventId("ent-1"))  # no negative receivables


# -- B. payment ---------------------------------------------------------------------------


def test_payment_credits_exactly_the_recorded_receivable_and_settles_it() -> None:
    before = entitled(100, cash=10)
    after = apply_event(before, pay("pay-1", DIV, PAID))
    assert after.cash - before.cash == 25
    assert after.receivables == ()
    record = after.dividends[DividendId("DIV-A-1")]
    assert record.status is DividendStatus.SETTLED
    assert (record.paid_by, record.paid_at) == (EventId("pay-1"), at(PAID))
    assert (record.amount, record.outstanding) == (25, 0)  # kept for the record, not owed
    assert after.positions == before.positions  # payment never reads or changes holdings


def test_payment_does_not_depend_on_the_holding_at_payment_time() -> None:
    gone = apply_event(entitled(100), sell("s1", SEC_A, 100, 1, EX + 1))
    tripled = apply_event(entitled(100, cash=200), buy("b1", SEC_A, 200, 1, EX + 1))
    assert apply_event(gone, pay("p", DIV, PAID)).cash - gone.cash == 25
    assert apply_event(tripled, pay("p", DIV, PAID)).cash - tripled.cash == 25


def test_unknown_entitlement_rejected_never_treated_as_zero() -> None:
    state = holding(100)
    with pytest.raises(UnknownDividendError):
        apply_event(state, pay("pay-1", DIV, PAID))  # entitlement never supplied
    # History moved past the boundary without the entitlement: the payment is still
    # unknown, and the entitlement can no longer be inserted.
    moved_on = apply_event(state, sell("s1", SEC_A, 1, 1, EX + 1))
    with pytest.raises(UnknownDividendError):
        apply_event(moved_on, pay("pay-1", DIV, PAID))
    with pytest.raises(OutOfOrderEventError):
        apply_event(moved_on, entitle("ent-1", DIV))


def test_payment_before_or_at_entitlement_rejected() -> None:
    with pytest.raises(InvalidAccountingInputError, match="strictly after"):
        pay("pay-1", DIV, EX)  # at the entitlement instant
    with pytest.raises(InvalidAccountingInputError, match="strictly after"):
        pay("pay-1", DIV, EX - 1)
    # Once history has passed the payment time, the payment cannot be inserted.
    late = apply_event(entitled(100), sell("s0", SEC_A, 1, 1, PAID + 1))
    with pytest.raises(OutOfOrderEventError):
        apply_event(late, pay("pay-1", DIV, PAID))


def test_duplicate_payment_rejected_with_identical_or_different_event_ids() -> None:
    paid = apply_event(entitled(100), pay("pay-1", DIV, PAID))
    with pytest.raises(DuplicateEventError):
        apply_event(paid, pay("pay-1", DIV, PAID + 1))
    with pytest.raises(DuplicateDividendError):
        apply_event(paid, pay("pay-2", DIV, PAID + 1))
    with pytest.raises(DuplicateDividendError):
        apply_events(entitled(100), [pay("pay-1", DIV, PAID), pay("pay-2", DIV, PAID)])


def test_zero_entitlement_payment_produces_no_cash_and_cannot_repeat() -> None:
    nothing = apply_event(holding(0, cash=3), entitle("ent-1", DIV))
    paid = apply_event(nothing, pay("pay-1", DIV, PAID))
    assert paid.cash == 3
    assert paid.dividends[DividendId("DIV-A-1")].status is DividendStatus.SETTLED
    with pytest.raises(DuplicateDividendError):
        apply_event(paid, pay("pay-2", DIV, PAID + 1))
    with pytest.raises(DividendPaymentError):
        apply_event(nothing, pay("pay-1", DIV, PAID, amount=Decimal("0.01")))
    assert apply_event(nothing, pay("pay-1", DIV, PAID, amount=0)).cash == 3


def test_wrong_security_or_conflicting_dividend_identity_rejected() -> None:
    state = entitled(100)
    wrong_security = dividend("DIV-A-1", SEC_B, Decimal("0.25"), EX)
    revised_rate = dividend("DIV-A-1", SEC_A, Decimal("0.30"), EX)
    for terms in (wrong_security, revised_rate):
        with pytest.raises(DividendConflictError):
            apply_event(state, pay("pay-1", terms, PAID))
    # Reusing the identity for another security's entitlement is a conflict too.
    reuse = dividend("DIV-A-1", SEC_B, Decimal("0.25"), EX + 1)
    with pytest.raises(DividendConflictError):
        apply_event(state, entitle("ent-2", reuse))


def test_supplied_payment_amount_must_equal_the_receivable() -> None:
    state = entitled(100)
    for amount in (Decimal("24.99"), Decimal("25.01"), 0):
        with pytest.raises(DividendPaymentError):
            apply_event(state, pay("pay-1", DIV, PAID, amount=amount))
    assert apply_event(state, pay("pay-1", DIV, PAID, amount=Decimal("25.00"))).cash == 25
    with pytest.raises(InvalidAccountingInputError):
        pay("pay-1", DIV, PAID, amount=Decimal("-25"))


def test_failed_payments_leave_the_original_state_unchanged() -> None:
    state = entitled(100, cash=50)
    snapshot = entitled(100, cash=50)
    failures = [
        [pay("p", dividend("DIV-X", SEC_A, 1, EX), PAID)],  # unknown
        [pay("p", DIV, PAID, amount=1)],  # mismatched
        [buy("b", SEC_B, 1, 10, PAID - 1), pay("p", DIV, PAID), pay("q", DIV, PAID)],  # duplicate
    ]
    for batch in failures:
        with pytest.raises(AccountingError):  # each fails for its own reason
            apply_events(state, batch)
        assert state == snapshot


# -- E. cash restrictions -----------------------------------------------------------------


def test_unpaid_receivable_cannot_fund_a_purchase_until_paid() -> None:
    state = entitled(100, cash=0)
    purchase = buy("b1", SEC_B, 1, 25, PAID + 1)
    with pytest.raises(InsufficientCashError):
        apply_event(state, purchase)  # $25 receivable, $0 cash
    paid = apply_event(state, pay("pay-1", DIV, PAID))
    assert apply_event(paid, purchase).quantity(SEC_B) == 1


def test_same_timestamp_payment_funds_a_purchase_in_any_listing_order() -> None:
    state = entitled(100, cash=0)
    purchase = buy("a-buy", SEC_B, 1, 25, PAID)  # ID sorts before the payment's
    payment = pay("z-pay", DIV, PAID)
    for batch in ([purchase, payment], [payment, purchase]):
        assert apply_events(state, batch).quantity(SEC_B) == 1
    with pytest.raises(InsufficientCashError):
        apply_event(state, purchase)  # supplied alone, before the payment


def test_future_payment_cannot_fund_an_earlier_purchase() -> None:
    state = entitled(100, cash=0)
    with pytest.raises(InsufficientCashError):
        apply_events(state, [pay("p", DIV, PAID + 1), buy("b", SEC_B, 1, 25, PAID)])


def test_delayed_payment_leaves_the_receivable_outstanding() -> None:
    state = entitled(100, cash=1000)
    much_later = 60 * 24 * 365  # a year of minutes, with unrelated activity
    later = apply_events(
        state, [buy("b1", SEC_B, 1, 1, much_later), sell("s1", SEC_B, 1, 1, much_later + 1)]
    )
    assert later.receivables == state.receivables  # never paid or written off by time
    assert later.cash == 1000
