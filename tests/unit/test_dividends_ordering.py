"""Cash dividends: D. event ordering, corporate-action ambiguity and duplicates."""

from decimal import Decimal

import pytest

from equity_research.accounting import (
    AmbiguousCorporateActionError,
    DividendConflictError,
    DividendId,
    DuplicateDividendError,
    DuplicateEventError,
    EventRank,
    OutOfOrderEventError,
    PortfolioState,
    apply_event,
    apply_events,
    order_key,
)
from support.synthetic_accounting import (
    SEC_A,
    SEC_B,
    SEC_C,
    START,
    Build,
    buy,
    dividend,
    entitle,
    every_labelling,
    pay,
    sell,
    split,
    unique_outcome,
)

EX, PAID = 60, 600
DIV_A = dividend("DIV-A-1", SEC_A, Decimal("0.50"), EX)
DIV_B = dividend("DIV-B-1", SEC_B, Decimal("2.00"), EX)


def state(cash: int = 0, a: int = 100, b: int = 0) -> PortfolioState:
    return PortfolioState(cash, {k: v for k, v in ((SEC_A, a), (SEC_B, b)) if v}, START)


def test_ranks_order_dividends_between_splits_and_trades_whatever_the_ids() -> None:
    events = [
        buy("a", SEC_C, 1, 1, EX),
        sell("b", SEC_B, 1, 1, EX),
        pay("c", dividend("DIV-0", SEC_C, 1, EX - 10), EX),
        entitle("d", DIV_A),
        split("e", SEC_B, 2, 1, EX),
    ]
    ranks = [order_key(e)[1] for e in sorted(events, key=order_key)]
    assert ranks == [
        EventRank.SPLIT,
        EventRank.DIVIDEND_ENTITLEMENT,
        EventRank.DIVIDEND_PAYMENT,
        EventRank.SELL,
        EventRank.BUY,
    ]


def test_entitlement_precedes_same_timestamp_trades_in_any_order_and_labelling() -> None:
    builds: list[Build] = [
        lambda i: entitle(i, DIV_A),
        lambda i: sell(i, SEC_A, 100, 10, EX),  # sold at the boundary: keeps the dividend
        lambda i: buy(i, SEC_A, 30, 10, EX),  # bought at the boundary: does not earn it
    ]
    result = unique_outcome(state(cash=0), builds)
    assert result is not None
    (record,) = result.receivables
    assert (record.eligible_quantity, record.amount) == (100, 50)
    assert (result.cash, result.quantity(SEC_A)) == (700, 30)


def test_payment_precedes_cash_consuming_trades_in_any_order_and_labelling() -> None:
    owed = apply_event(state(cash=0), entitle("ent", DIV_A))  # $50 receivable
    builds: list[Build] = [
        lambda i: pay(i, DIV_A, PAID),
        lambda i: sell(i, SEC_A, 1, 1, PAID, 5),  # net debit of $4
        lambda i: buy(i, SEC_B, 1, 46, PAID),
    ]
    result = unique_outcome(owed, builds)
    assert result is not None
    assert (result.cash, result.receivables) == (0, ())
    too_much: list[Build] = [*builds[:2], lambda i: buy(i, SEC_B, 1, 47, PAID)]
    assert unique_outcome(owed, too_much) is None


def test_split_after_entitlement_leaves_the_fixed_entitlement_unchanged() -> None:
    owed = apply_event(state(), entitle("ent", DIV_A))
    split_later = apply_events(
        owed, [split("s1", SEC_A, 3, 1, EX + 1), split("s2", SEC_A, 1, 4, EX + 2)]
    )
    assert split_later.quantity(SEC_A) == 75
    assert split_later.receivables == owed.receivables
    assert apply_event(split_later, pay("p", DIV_A, PAID)).cash == 50


def test_entitlement_after_an_earlier_split_uses_post_split_shares() -> None:
    result = apply_events(state(), [split("s1", SEC_A, 2, 1, EX - 1), entitle("ent", DIV_A)])
    assert result.receivables[0].eligible_quantity == 200


def test_same_security_split_and_entitlement_at_one_timestamp_rejected() -> None:
    base = state()
    same_time_split = split("s1", SEC_A, 2, 1, EX)
    for builds in every_labelling(
        [lambda i: split(i, SEC_A, 2, 1, EX), lambda i: entitle(i, DIV_A)]
    ):
        with pytest.raises(AmbiguousCorporateActionError):
            apply_events(base, builds)
    # Incrementally, in either order, it cannot slip through.
    with pytest.raises(AmbiguousCorporateActionError):
        apply_event(apply_event(base, same_time_split), entitle("ent", DIV_A))
    with pytest.raises(OutOfOrderEventError):
        apply_event(apply_event(base, entitle("ent", DIV_A)), same_time_split)
    # Even with other same-timestamp events applied in between.
    with pytest.raises(AmbiguousCorporateActionError):
        apply_events(
            apply_events(base, [same_time_split, split("s2", SEC_B, 2, 1, EX)]),
            [entitle("ent-b", DIV_B), entitle("ent-a", DIV_A)],
        )
    assert base == state()


def test_distinct_security_corporate_actions_at_one_timestamp_remain_valid() -> None:
    builds: list[Build] = [
        lambda i: split(i, SEC_A, 2, 1, EX),
        lambda i: entitle(i, DIV_B),
        lambda i: split(i, SEC_C, 3, 1, EX),
    ]
    result = unique_outcome(state(a=100, b=10), builds)
    assert result is not None
    assert result.quantity(SEC_A) == 200
    (record,) = result.receivables
    assert (record.security_id, record.amount) == (SEC_B, 20)


def test_multiple_entitlements_and_payments_at_one_timestamp() -> None:
    early_a = dividend("DIV-A-0", SEC_A, 1, EX - 30)
    early_b = dividend("DIV-B-0", SEC_B, 1, EX - 30)
    owed = apply_events(state(a=10, b=20), [entitle("prep-1", early_a), entitle("prep-2", early_b)])
    builds: list[Build] = [
        lambda i: entitle(i, DIV_A),
        lambda i: entitle(i, DIV_B),
        lambda i: pay(i, early_a, EX),
        lambda i: pay(i, early_b, EX),
    ]
    result = unique_outcome(owed, builds)
    assert result is not None
    assert result.cash == 30
    assert [(str(r.dividend_id), r.amount) for r in result.receivables] == [
        ("DIV-A-1", 5),
        ("DIV-B-1", 40),
    ]


def test_duplicate_entitlement_rejected_by_dividend_identity() -> None:
    owed = apply_event(state(), entitle("ent-1", DIV_A))
    with pytest.raises(DuplicateEventError):
        apply_event(owed, entitle("ent-1", DIV_A))
    with pytest.raises(DuplicateDividendError):
        apply_event(owed, entitle("ent-2", DIV_A))  # different event ID, same dividend
    with pytest.raises(DuplicateDividendError):
        apply_events(state(), [entitle("ent-1", DIV_A), entitle("ent-2", DIV_A)])
    paid = apply_event(owed, pay("p", DIV_A, PAID))
    # A settled dividend cannot come back: with its own terms it is in the past, and
    # reusing its identity at a later time is a conflict, not a new dividend.
    with pytest.raises(OutOfOrderEventError):
        apply_event(paid, entitle("ent-3", DIV_A))
    with pytest.raises(DividendConflictError):
        apply_event(paid, entitle("ent-4", dividend("DIV-A-1", SEC_A, Decimal("0.50"), PAID + 1)))
    assert paid.dividends[DividendId("DIV-A-1")].amount == 50


def test_out_of_order_dividend_events_rejected() -> None:
    traded = apply_event(state(cash=100), buy("b", SEC_A, 1, 1, EX))
    with pytest.raises(OutOfOrderEventError):
        apply_event(traded, entitle("ent", DIV_A))  # after a same-timestamp trade
    owed = apply_event(state(cash=100), entitle("ent", DIV_A))
    bought = apply_event(owed, buy("b", SEC_B, 1, 1, PAID))
    with pytest.raises(OutOfOrderEventError):
        apply_event(bought, pay("p", DIV_A, PAID))  # after a same-timestamp buy
    with pytest.raises(OutOfOrderEventError):
        apply_event(apply_event(owed, sell("s", SEC_A, 1, 1, EX + 1)), entitle("x", DIV_B))


def test_failed_dividend_batches_are_atomic() -> None:
    base = state(cash=5)
    batch = [
        entitle("ent-1", DIV_A),
        buy("b1", SEC_B, 1, 5, EX + 1),
        pay("p1", DIV_A, PAID),
        pay("p2", DIV_A, PAID + 1),
    ]
    with pytest.raises(DuplicateDividendError):
        apply_events(base, batch)
    assert base == state(cash=5)
    assert base.dividends == {}
