"""Cash dividends: C. valuation, and the documented worked examples (synthetic only)."""

from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    InsufficientCashError,
    InvalidAccountingInputError,
    MissingMarkError,
    PortfolioState,
    apply_event,
    apply_events,
    value_portfolio,
)
from equity_research.security import SecurityId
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
    sell,
)

EX, PAID = 60, 600
DIV = dividend("DIV-A-1", SEC_A, 1, EX)


def entitled(quantity: int = 100, cash: int = 0) -> PortfolioState:
    return apply_event(PortfolioState(cash, {SEC_A: quantity}, START), entitle("ent-1", DIV))


# -- C. valuation -------------------------------------------------------------------------


def test_outstanding_receivables_are_an_explicit_nav_component() -> None:
    state = entitled(100, cash=5)
    valuation = value_portfolio(state, [mark(SEC_A, 49, EX)], at(EX))
    assert (valuation.cash, valuation.holdings_value, valuation.receivables_value) == (5, 4900, 100)
    assert valuation.nav == 5 + 4900 + 100
    assert valuation.receivables == state.receivables


def test_receivables_are_excluded_from_spendable_cash() -> None:
    state = entitled(100, cash=0)
    valuation = value_portfolio(state, [mark(SEC_A, 49, EX)], at(EX))
    assert valuation.cash == state.cash == 0
    assert valuation.nav == 5000  # NAV is not purchasing power
    with pytest.raises(InsufficientCashError):
        apply_event(state, buy("b", SEC_B, 1, 1, EX + 1))


def test_multiple_receivables_reconcile_exactly() -> None:
    state = apply_events(
        PortfolioState(Decimal("0.01"), {SEC_A: Fraction(7, 3), SEC_B: 11}, START),
        [
            entitle("e1", dividend("DIV-A-1", SEC_A, Decimal("0.33"), EX)),
            entitle("e2", dividend("DIV-A-2", SEC_A, Decimal("0.0007"), EX)),
            entitle("e3", dividend("DIV-B-1", SEC_B, Decimal("1.11"), EX)),
        ],
    )
    valuation = value_portfolio(state, [mark(SEC_A, 3, EX), mark(SEC_B, 2, EX)], at(EX))
    expected_receivables = (
        Fraction(7, 3) * Fraction("0.33")
        + Fraction(7, 3) * Fraction("0.0007")
        + 11 * Fraction("1.11")
    )
    assert valuation.receivables_value == expected_receivables
    assert valuation.nav == Fraction("0.01") + 7 + 22 + expected_receivables


def test_receivable_needs_no_mark_once_the_holding_is_gone() -> None:
    sold = apply_event(entitled(100), sell("s1", SEC_A, 100, 49, EX + 1))
    valuation = value_portfolio(sold, [], at(EX + 1))
    assert (valuation.holdings, valuation.nav) == ((), 4900 + 100)


def test_theoretical_ex_dividend_decline_offsets_the_receivable_exactly() -> None:
    before = PortfolioState(0, {SEC_A: 100}, START)
    nav_before = value_portfolio(before, [mark(SEC_A, 50, EX - 1)], at(EX - 1)).nav
    nav_after = value_portfolio(entitled(100), [mark(SEC_A, 49, EX)], at(EX)).nav
    assert nav_before == nav_after == 5000


def test_payment_alone_leaves_nav_unchanged() -> None:
    state = entitled(100, cash=0)
    marks = [mark(SEC_A, Decimal("48.70"), PAID)]
    before = value_portfolio(state, marks, at(PAID))
    after = value_portfolio(apply_event(state, pay("p", DIV, PAID)), marks, at(PAID))
    assert after.nav == before.nav
    assert (after.cash - before.cash, before.receivables_value - after.receivables_value) == (
        100,
        100,
    )


def test_actual_price_movement_around_the_ex_date_remains_measurable() -> None:
    before = value_portfolio(
        PortfolioState(0, {SEC_A: 100}, START), [mark(SEC_A, 50, EX - 1)], at(EX - 1)
    )
    after = value_portfolio(entitled(100), [mark(SEC_A, Decimal("49.50"), EX)], at(EX))
    assert after.nav - before.nav == 100 * (Decimal("49.50") - 49)  # +$50 of market move


def test_missing_mark_rules_still_apply_to_held_securities() -> None:
    with pytest.raises(MissingMarkError, match="SEC-A"):
        value_portfolio(entitled(100), [], at(EX))  # the receivable does not excuse the holding


def test_zero_entitlement_contributes_nothing_and_settled_dividends_drop_out() -> None:
    nothing = apply_event(PortfolioState(10, {}, START), entitle("e", DIV))
    assert value_portfolio(nothing, [], at(EX)).receivables == ()
    paid = apply_event(entitled(100), pay("p", DIV, PAID))
    valuation = value_portfolio(paid, [mark(SEC_A, 49, PAID)], at(PAID))
    assert (valuation.receivables, valuation.cash) == ((), 100)


def test_future_dividend_events_cannot_contribute_to_present_value() -> None:
    # Applied events define the state; a state that includes a payment cannot be valued
    # at a time before that payment, and an unapplied entitlement contributes nothing.
    paid = apply_event(entitled(100), pay("p", DIV, PAID))
    with pytest.raises(InvalidAccountingInputError, match="before the state"):
        value_portfolio(paid, [mark(SEC_A, 49, PAID - 1)], at(PAID - 1))
    not_yet = PortfolioState(0, {SEC_A: 100}, START)
    assert value_portfolio(not_yet, [mark(SEC_A, 50, EX - 1)], at(EX - 1)).receivables_value == 0


# -- worked examples (docs/portfolio_accounting.md, "Dividend examples") -------------------

XYZ = SecurityId("SEC-001")
DIV_XYZ = dividend("DIV-SEC-001-Q1", XYZ, Decimal("1.00"), EX)


def test_dividend_example_1_entitlement_with_ex_dividend_mark() -> None:
    before = PortfolioState(Decimal("0"), {XYZ: 100}, START)
    after = apply_event(before, entitle("ent-1", DIV_XYZ))
    v0 = value_portfolio(before, [mark(XYZ, Decimal("50.00"), EX - 1)], at(EX - 1))
    v1 = value_portfolio(after, [mark(XYZ, Decimal("49.00"), EX)], at(EX))
    assert (v0.cash, v0.holdings_value, v0.receivables_value, v0.nav) == (0, 5000, 0, 5000)
    assert (v1.cash, v1.holdings_value, v1.receivables_value, v1.nav) == (0, 4900, 100, 5000)


def test_dividend_example_2_sell_all_before_payment() -> None:
    state = apply_event(PortfolioState(0, {XYZ: 100}, START), entitle("ent-1", DIV_XYZ))
    sold = apply_event(state, sell("fill-1", XYZ, 100, Decimal("49.00"), EX + 30))
    valuation = value_portfolio(sold, [], at(EX + 30))
    assert (sold.cash, dict(sold.positions), sold.receivables_total) == (4900, {}, 100)
    assert valuation.nav == 5000


def test_dividend_example_3_unpaid_receivable_cannot_fund_a_purchase() -> None:
    state = apply_event(PortfolioState(0, {XYZ: 100}, START), entitle("ent-1", DIV_XYZ))
    sold = apply_event(state, sell("fill-1", XYZ, 100, Decimal("49.00"), EX + 30))
    other = SecurityId("SEC-002")
    with pytest.raises(InsufficientCashError):
        apply_event(sold, buy("fill-2", other, 100, Decimal("49.50"), EX + 60))  # $4,950
    assert apply_event(sold, buy("fill-2", other, 100, Decimal("49.00"), EX + 60)).cash == 0


def test_dividend_example_4_payment_does_not_increase_nav() -> None:
    state = apply_event(PortfolioState(0, {XYZ: 100}, START), entitle("ent-1", DIV_XYZ))
    sold = apply_event(state, sell("fill-1", XYZ, 100, Decimal("49.00"), EX + 30))
    paid = apply_event(sold, pay("pay-1", DIV_XYZ, PAID))
    before, after = value_portfolio(sold, [], at(PAID)), value_portfolio(paid, [], at(PAID))
    assert (before.cash, before.receivables_value, before.nav) == (4900, 100, 5000)
    assert (after.cash, after.receivables_value, after.nav) == (5000, 0, 5000)
