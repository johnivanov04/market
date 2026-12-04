"""The worked examples of docs/corporate_actions.md, reproduced exactly (synthetic)."""

from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    ActionId,
    InsufficientCashError,
    PortfolioState,
    UnresolvedTerminalOutcomeError,
    apply_event,
    value_portfolio,
)
from equity_research.security import SecurityId
from support.synthetic_accounting import (
    START,
    acquisition,
    act,
    at,
    buy,
    mark,
    settle,
    spinoff,
    unresolved,
    worthless,
)

TARGET, ACQUIRER, CHILD = SecurityId("SEC-001"), SecurityId("SEC-002"), SecurityId("SEC-003")
EFF, PAID = 60, 6000


def holding(cash: int | Decimal = 0) -> PortfolioState:
    return PortfolioState(cash, {TARGET: 100}, START)


def nav_before(price: int | Decimal, cash: int | Decimal = 0) -> Fraction:
    return value_portfolio(holding(cash), [mark(TARGET, price, EFF - 1)], at(EFF - 1)).nav


def test_example_1_cash_acquisition_at_25_dollars() -> None:
    after = apply_event(
        holding(), act("ev-1", acquisition("MA-1", TARGET, EFF, cash=Decimal("25.00")))
    )
    valuation = value_portfolio(after, [], at(EFF))
    assert (after.cash, dict(after.positions), valuation.nav) == (2500, {}, 2500)
    assert nav_before(25) == 2500


def test_example_2_stock_acquisition_100_old_for_50_new() -> None:
    deal = acquisition("MA-2", TARGET, EFF, successor=ACQUIRER, shares=Fraction(1, 2))
    after = apply_event(holding(), act("ev-1", deal))
    assert dict(after.positions) == {ACQUIRER: 50}
    valuation = value_portfolio(after, [mark(ACQUIRER, 80, EFF)], at(EFF))
    assert valuation.nav == nav_before(40) == 4000  # equivalent marks: 0.5 x $80 = $40


def test_example_3_mixed_cash_and_stock() -> None:
    deal = acquisition("MA-3", TARGET, EFF, cash=10, successor=ACQUIRER, shares=Fraction(1, 4))
    after = apply_event(holding(), act("ev-1", deal))
    assert (after.cash, dict(after.positions)) == (1000, {ACQUIRER: 25})
    valuation = value_portfolio(after, [mark(ACQUIRER, 80, EFF)], at(EFF))
    assert (valuation.cash, valuation.holdings_value, valuation.nav) == (1000, 2000, 3000)
    assert nav_before(30) == 3000  # $10 + 0.25 x $80


def test_example_4_spinoff_one_child_per_five_parent_shares() -> None:
    after = apply_event(holding(), act("ev-1", spinoff("SP-1", TARGET, CHILD, Fraction(1, 5), EFF)))
    assert dict(after.positions) == {TARGET: 100, CHILD: 20}
    marks = [mark(TARGET, 45, EFF), mark(CHILD, 25, EFF)]
    assert value_portfolio(after, marks, at(EFF)).nav == nav_before(50) == 5000


def test_example_5_deferred_cash_and_later_settlement() -> None:
    deal = acquisition("MA-5", TARGET, EFF, cash=Decimal("25.00"), deferred=True)
    owed = apply_event(holding(), act("ev-1", deal))
    v_owed = value_portfolio(owed, [], at(EFF))
    assert (v_owed.cash, v_owed.consideration_value, v_owed.nav) == (0, 2500, 2500)
    with pytest.raises(InsufficientCashError):
        apply_event(owed, buy("fill-1", ACQUIRER, 10, 25, EFF + 1))
    paid = apply_event(owed, settle("set-1", deal, PAID))
    v_paid = value_portfolio(paid, [], at(PAID))
    assert (v_paid.cash, v_paid.consideration_value, v_paid.nav) == (2500, 0, 2500)


def test_example_6_confirmed_extinguishment_with_zero_recovery() -> None:
    assert nav_before(Decimal("0.50"), cash=1000) == 1050
    after = apply_event(holding(1000), act("ev-1", worthless("WL-1", TARGET, EFF)))
    assert (dict(after.positions), value_portfolio(after, [], at(EFF)).nav) == ({}, 1000)


def test_example_7_delisting_with_unknown_terminal_proceeds() -> None:
    after = apply_event(holding(1000), act("ev-1", unresolved("UT-1", TARGET, EFF)))
    with pytest.raises(UnresolvedTerminalOutcomeError, match="SEC-001") as failure:
        value_portfolio(after, [mark(TARGET, Decimal("0.40"), EFF)], at(EFF))  # last price
    assert failure.value.action_id == ActionId("UT-1")
    assert after.quantity(TARGET) == 100
