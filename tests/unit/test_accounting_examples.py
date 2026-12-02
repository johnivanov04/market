"""The four worked examples of docs/portfolio_accounting.md, reproduced exactly."""

from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    MissingMarkError,
    apply_event,
    apply_events,
    to_decimal,
    trade_cost,
    value_portfolio,
)
from equity_research.security import SecurityId
from support.synthetic_accounting import BPS, at, buy, initial, mark, sell, split

SEC_001, SEC_002 = SecurityId("SEC-001"), SecurityId("SEC-002")
CENT = Decimal("0.01")


def test_example_1_buy_and_sell_with_base_costs() -> None:
    buy_cost = trade_cost(100, Decimal("250.00"), BPS["base"])
    sell_cost = trade_cost(100, Decimal("260.00"), BPS["base"])
    assert (to_decimal(buy_cost, CENT), to_decimal(sell_cost, CENT)) == (
        Decimal("25.00"),
        Decimal("26.00"),
    )
    start = initial(Decimal("100000.00"))
    bought = apply_event(start, buy("fill-1", SEC_001, 100, Decimal("250.00"), 1, buy_cost))
    assert bought.cash == Decimal("74975.00")
    sold = apply_event(bought, sell("fill-2", SEC_001, 100, Decimal("260.00"), 2, sell_cost))
    assert sold.cash == Decimal("100949.00")
    assert dict(sold.positions) == {}
    assert sold.cash - start.cash == Decimal("1000") - Decimal("51")


def test_example_2_four_for_one_split() -> None:
    held = apply_event(initial(Decimal("10000")), buy("fill-1", SEC_001, 25, Decimal("400"), 1))
    event = split("split-1", SEC_001, 4, 1, 60)
    after = apply_event(held, event)
    assert after.quantity(SEC_001) == 100
    assert after.cash == held.cash
    assert event.theoretical_price_after(Decimal("400")) == 100
    nav_before = value_portfolio(held, [mark(SEC_001, Decimal("400"), 30)], at(30)).nav
    nav_theoretical = value_portfolio(after, [mark(SEC_001, Decimal("100"), 90)], at(90)).nav
    nav_observed = value_portfolio(after, [mark(SEC_001, Decimal("102"), 90)], at(90)).nav
    assert nav_before == nav_theoretical == 10_000
    assert nav_observed - nav_before == 200


def test_example_3_reverse_split_to_fractional_shares() -> None:
    held = apply_event(initial(Decimal("250")), buy("fill-1", SEC_001, 100, Decimal("2.50"), 1))
    reversed_ = apply_event(held, split("rsplit-1", SEC_001, 1, 3, 60))
    assert reversed_.quantity(SEC_001) == Fraction(100, 3)
    assert to_decimal(reversed_.quantity(SEC_001), Decimal("0.000001")) == Decimal("33.333333")
    restored = apply_event(reversed_, split("split-2", SEC_001, 3, 1, 120))
    assert restored.quantity(SEC_001) == 100


def test_example_4_failed_valuation_for_missing_price() -> None:
    state = apply_events(
        initial(Decimal("1000")),
        [buy("fill-1", SEC_001, 1, 100, 1), buy("fill-2", SEC_002, 1, 100, 1)],
    )
    with pytest.raises(MissingMarkError, match=r"\['SEC-002'\]"):
        value_portfolio(state, [mark(SEC_001, 100, 30)], at(30))
