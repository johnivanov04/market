"""E. Stock splits and F. event ordering / duplicate prevention."""

from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    DuplicateEventError,
    EventId,
    EventRank,
    ExactInput,
    InsufficientCashError,
    InvalidAccountingInputError,
    OutOfOrderEventError,
    PortfolioState,
    StockSplit,
    apply_event,
    apply_events,
    exact,
    order_key,
    value_portfolio,
)
from equity_research.security import Provenance, SourceId
from support.synthetic_accounting import (
    SEC_A,
    SEC_B,
    at,
    buy,
    initial,
    mark,
    sell,
    split,
)


def holding(quantity: ExactInput = 100, cash: Decimal = Decimal("1000")) -> PortfolioState:
    """``quantity`` shares of SEC_A bought at 1, plus 10 shares of SEC_B bought at 1000."""
    return apply_events(
        initial(Fraction(cash) + exact(quantity, name="quantity") + 10_000),
        [buy("f-a", SEC_A, quantity, 1, 1), buy("f-b", SEC_B, 10, 1000, 1)],
    )


# -- E. stock splits ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("new", "old", "before", "after"),
    [
        (2, 1, 100, 200),
        (4, 1, 25, 100),
        (1, 8, 80, 10),  # reverse split
        (3, 2, 7, Fraction(21, 2)),  # non-integer ratio, fractional result
        (1, 3, 100, Fraction(100, 3)),  # reverse split, fractional shares kept exactly
        (Decimal("1.5"), 1, 10, 15),
    ],
)
def test_split_quantities(
    new: ExactInput, old: ExactInput, before: ExactInput, after: ExactInput
) -> None:
    state = holding(before)
    result = apply_event(state, split("s1", SEC_A, new, old, 60))
    assert result.quantity(SEC_A) == after
    assert result.quantity(SEC_B) == 10  # only the intended security
    assert result.cash == state.cash  # cash unchanged, no fee


def test_split_is_not_a_trade_and_charges_nothing() -> None:
    state = holding(100)
    result = apply_event(state, split("s1", SEC_A, 2, 1, 60))
    assert result.cash == state.cash
    assert result.last_rank is EventRank.SPLIT
    provenance = Provenance(SourceId("x/y"), "r", "s")
    with pytest.raises(TypeError):
        StockSplit(EventId("s2"), SEC_A, 2, 1, at(60), provenance, cost=1)  # type: ignore[call-arg]  # pyright: ignore[reportCallIssue]


def test_split_of_unheld_security_is_recorded_without_creating_a_position() -> None:
    state = initial()
    result = apply_event(state, split("s1", SEC_A, 2, 1, 60))
    assert dict(result.positions) == {}
    assert EventId("s1") in result.applied_event_ids


def test_duplicate_split_cannot_multiply_holdings_twice() -> None:
    once = apply_event(holding(100), split("s1", SEC_A, 2, 1, 60))
    with pytest.raises(DuplicateEventError):
        apply_event(once, split("s1", SEC_A, 2, 1, 60))
    with pytest.raises(DuplicateEventError):
        apply_events(holding(100), [split("s1", SEC_A, 2, 1, 60), split("s1", SEC_A, 2, 1, 61)])
    assert once.quantity(SEC_A) == 200


def test_theoretical_split_neutrality() -> None:
    four_for_one = split("s1", SEC_A, 4, 1, 60)
    assert four_for_one.theoretical_price_after(Decimal("400")) == 100
    before = holding(25)
    after = apply_event(before, four_for_one)
    marks_before = [mark(SEC_A, Decimal("400"), 50), mark(SEC_B, 1000, 50)]
    marks_after = [
        mark(SEC_A, four_for_one.theoretical_price_after(Decimal("400")), 70),
        mark(SEC_B, 1000, 70),
    ]
    assert (
        value_portfolio(before, marks_before, at(50)).nav
        == value_portfolio(after, marks_after, at(70)).nav
    )


def test_ordinary_price_movement_after_a_split_remains_measurable() -> None:
    # The observed post-split price is 102, not the theoretical 100: a real +2% move.
    before = holding(25)
    after = apply_event(before, split("s1", SEC_A, 4, 1, 60))
    nav_before = value_portfolio(
        before, [mark(SEC_A, Decimal("400"), 50), mark(SEC_B, 1000, 50)], at(50)
    ).nav
    nav_after = value_portfolio(
        after, [mark(SEC_A, Decimal("102"), 70), mark(SEC_B, 1000, 70)], at(70)
    ).nav
    assert nav_after - nav_before == 100 * (Decimal("102") - Decimal("100"))


def test_invalid_splits_rejected() -> None:
    for new, old in ((1, 1), (0, 1), (2, 0), (-2, 1), (2.0, 1)):
        with pytest.raises(InvalidAccountingInputError):
            split("s1", SEC_A, new, old, 60)  # type: ignore[arg-type]


# -- F. event ordering ------------------------------------------------------------


def test_multiple_trades_apply_chronologically_regardless_of_listing_order() -> None:
    events = [
        buy("f1", SEC_A, 10, 10, 1),
        sell("f2", SEC_A, 4, 11, 5),
        buy("f3", SEC_B, 2, 50, 3),
    ]
    forward = apply_events(initial(Decimal("1000")), events)
    backward = apply_events(initial(Decimal("1000")), events[::-1])
    assert forward == backward
    assert forward.quantity(SEC_A) == 6
    assert forward.as_of == at(5)


def test_split_effective_before_trading_applies_before_same_timestamp_trades() -> None:
    # Trade quantities at the split's effective time are in post-split shares.
    state = holding(100)
    batch = [sell("f2", SEC_A, 150, Decimal("0.5"), 60), split("s1", SEC_A, 2, 1, 60)]
    result = apply_events(state, batch)
    assert result.quantity(SEC_A) == 50
    assert [order_key(e)[1] for e in sorted(batch, key=order_key)] == [
        EventRank.SPLIT,
        EventRank.SELL,
    ]


def test_sells_fund_buys_at_the_same_timestamp_in_any_listing_order() -> None:
    state = apply_events(initial(Decimal("100")), [buy("f1", SEC_A, 1, 100, 1)])
    assert state.cash == 0
    # The buy's ID sorts first, so only the sell-before-buy rank rule can order these.
    rebalance = [buy("a-buy", SEC_B, 1, 100, 60), sell("z-sell", SEC_A, 1, 100, 60)]
    result = apply_events(state, rebalance)
    assert dict(result.positions) == {SEC_B: 1}
    # Applied one by one in the wrong economic order, the buy is unaffordable.
    with pytest.raises(InsufficientCashError):
        apply_event(state, rebalance[0])


def test_duplicate_fill_rejected() -> None:
    state = apply_event(initial(), buy("f1", SEC_A, 1, 10, 1))
    with pytest.raises(DuplicateEventError):
        apply_event(state, buy("f1", SEC_A, 1, 10, 2))
    with pytest.raises(DuplicateEventError, match="f9"):
        apply_events(initial(), [buy("f9", SEC_A, 1, 10, 1), buy("f9", SEC_B, 1, 10, 2)])


def test_out_of_order_events_rejected() -> None:
    state = apply_event(initial(), buy("f1", SEC_A, 10, 10, 5))
    with pytest.raises(OutOfOrderEventError):
        apply_event(state, buy("f2", SEC_A, 1, 10, 4))  # earlier timestamp
    with pytest.raises(OutOfOrderEventError):
        apply_event(state, split("s1", SEC_A, 2, 1, 5))  # same time, but splits precede buys
    with pytest.raises(OutOfOrderEventError):
        apply_event(state, sell("f3", SEC_A, 1, 10, 5))  # same time, but sells precede buys
    assert apply_event(state, buy("f4", SEC_B, 1, 10, 5)).quantity(SEC_B) == 1  # same rank: fine


def test_failed_batch_applies_nothing() -> None:
    state = initial(Decimal("100"))
    with pytest.raises(InsufficientCashError):
        apply_events(state, [buy("f1", SEC_A, 1, 50, 1), buy("f2", SEC_A, 1, 51, 2)])
    assert state == initial(Decimal("100"))
