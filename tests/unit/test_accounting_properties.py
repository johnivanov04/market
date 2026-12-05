"""G. Hypothesis properties of exact portfolio accounting on synthetic events."""

from decimal import Decimal
from fractions import Fraction

from hypothesis import event, given
from hypothesis import strategies as st

from equity_research.accounting import (
    AccountingError,
    AccountingEvent,
    PortfolioState,
    Side,
    apply_event,
    apply_events,
    trade_cost,
    value_portfolio,
)
from support.synthetic_accounting import (
    SEC_A,
    SECURITIES,
    at,
    bps_values,
    buy,
    initial,
    mark,
    prices,
    quantities,
    sell,
    split,
    split_ratios,
    trade,
)

capital = st.decimals(min_value=Decimal("1000"), max_value=Decimal("10000000"), places=2)


@given(cash=capital, quantity=quantities, price=prices)
def test_zero_cost_round_trip_preserves_nav(
    cash: Decimal, quantity: Fraction, price: Decimal
) -> None:
    start = initial(Fraction(cash) + quantity * Fraction(price))
    bought = apply_event(start, buy("f1", SEC_A, quantity, price, 1))
    sold = apply_event(bought, sell("f2", SEC_A, quantity, price, 2))
    mid_nav = value_portfolio(bought, [mark(SEC_A, price, 1)], at(1)).nav
    assert sold.cash == start.cash == mid_nav
    assert dict(sold.positions) == {}


@given(cash=capital, quantity=quantities, price=prices, bps=bps_values)
def test_round_trip_with_costs_reduces_nav_by_exactly_the_costs(
    cash: Decimal, quantity: Fraction, price: Decimal, bps: Decimal
) -> None:
    cost = trade_cost(quantity, price, bps)
    start = initial(Fraction(cash) + quantity * Fraction(price) + cost)
    after = apply_events(
        start,
        [buy("f1", SEC_A, quantity, price, 1, cost), sell("f2", SEC_A, quantity, price, 2, cost)],
    )
    assert start.cash - after.cash == 2 * cost  # each leg charged exactly once


@given(quantity=quantities, price=prices, ratio=split_ratios)
def test_theoretical_split_preserves_position_value(
    quantity: Fraction, price: Decimal, ratio: tuple[int, int]
) -> None:
    new, old = ratio
    start = apply_event(initial(quantity * Fraction(price)), buy("f1", SEC_A, quantity, price, 1))
    event_ = split("s1", SEC_A, new, old, 60)
    after = apply_event(start, event_)
    before_value = value_portfolio(start, [mark(SEC_A, price, 30)], at(30)).nav
    after_value = value_portfolio(
        after, [mark(SEC_A, event_.theoretical_price_after(price), 90)], at(90)
    ).nav
    assert before_value == after_value
    assert after.cash == start.cash


@given(quantity=quantities, ratio=split_ratios)
def test_split_then_exact_inverse_restores_quantity_exactly(
    quantity: Fraction, ratio: tuple[int, int]
) -> None:
    new, old = ratio
    start = apply_event(initial(quantity), buy("f1", SEC_A, quantity, 1, 1))
    there_and_back = apply_events(
        start, [split("s1", SEC_A, new, old, 60), split("s2", SEC_A, old, new, 61)]
    )
    assert there_and_back.quantity(SEC_A) == quantity  # exact rationals: no rounding residue


@st.composite
def event_sequences(draw: st.DrawFn) -> list[AccountingEvent]:
    """Random buys, sells and splits in increasing time. Some are infeasible on purpose."""
    events: list[AccountingEvent] = []
    for index in range(draw(st.integers(1, 25))):
        minute = index + 1
        security = draw(st.sampled_from(SECURITIES))
        kind = draw(st.sampled_from(("buy", "buy", "sell", "sell", "split")))
        if kind == "split":
            new, old = draw(split_ratios)
            events.append(split(f"e{index:02d}", security, new, old, minute))
            continue
        quantity, price = draw(quantities), draw(prices)
        cost = trade_cost(quantity, price, draw(bps_values))
        side = Side.BUY if kind == "buy" else Side.SELL
        events.append(trade(f"e{index:02d}", security, side, quantity, price, minute, cost))
    return events


def apply_feasible(
    state: PortfolioState, events: list[AccountingEvent]
) -> tuple[PortfolioState, int]:
    """Apply events one by one, skipping rejected ones. Returns the result and the
    number of rejections. A rejection must leave the state exactly as it was."""
    rejected = 0
    for item in events:
        try:
            nxt = apply_event(state, item)
        except AccountingError:
            rejected += 1
            continue
        assert nxt.cash >= 0
        assert all(q > 0 for q in nxt.positions.values())
        state = nxt
    return state, rejected


@given(cash=capital, events=event_sequences())
def test_successful_events_never_create_negative_cash_or_positions(
    cash: Decimal, events: list[AccountingEvent]
) -> None:
    final, rejected = apply_feasible(initial(cash), events)
    event("some events rejected" if rejected else "all events applied")
    event("holds positions" if final.positions else "cash only")
    assert final.cash >= 0


@given(cash=capital, events=event_sequences(), data=st.data())
def test_valuation_always_reconciles(
    cash: Decimal, events: list[AccountingEvent], data: st.DataObject
) -> None:
    final, _ = apply_feasible(initial(cash), events)
    valued_at = final.as_of
    marks = {s: data.draw(prices) for s in final.positions}
    minute = int((valued_at - at(0)).total_seconds() // 60)
    valuation = value_portfolio(final, [mark(s, p, minute) for s, p in marks.items()], valued_at)
    assert valuation.nav == final.cash + sum(
        (q * Fraction(marks[s]) for s, q in final.positions.items()), Fraction(0)
    )


@given(cash=capital, events=event_sequences(), data=st.data())
def test_replaying_a_valid_sequence_is_deterministic(
    cash: Decimal, events: list[AccountingEvent], data: st.DataObject
) -> None:
    first, _ = apply_feasible(initial(cash), events)
    second, _ = apply_feasible(initial(cash), list(events))
    assert first == second
    applied = [e for e in events if e.event_id in first.applied_event_ids]
    # The same valid events as a batch, listed in any order, give the same state.
    shuffled = data.draw(st.permutations(applied))
    assert apply_events(initial(cash), shuffled) == first
