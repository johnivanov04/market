"""D. Valuation from contemporaneous, unadjusted marks."""

from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    FutureMarkError,
    InvalidAccountingInputError,
    Mark,
    MissingMarkError,
    PortfolioState,
    StaleMarkError,
    apply_event,
    apply_events,
    value_portfolio,
)
from support.synthetic_accounting import SEC_A, SEC_B, SEC_C, at, buy, initial, mark, split

CLOSE = 390  # minutes after START: a synthetic valuation time


def holding_two() -> PortfolioState:
    return apply_events(
        initial(Decimal("10000")),
        [
            buy("f1", SEC_A, 10, Decimal("100"), 1),
            buy("f2", SEC_B, Fraction(5, 2), Decimal("40"), 2),
        ],
    )


def test_cash_only_portfolio() -> None:
    valuation = value_portfolio(initial(Decimal("2500.50")), [], at(CLOSE))
    assert valuation.nav == Decimal("2500.50")
    assert valuation.holdings == ()


def test_single_position() -> None:
    state = apply_events(initial(Decimal("1000")), [buy("f1", SEC_A, 3, Decimal("100"), 1)])
    valuation = value_portfolio(state, [mark(SEC_A, Decimal("105.25"), CLOSE)], at(CLOSE))
    assert valuation.nav == Decimal("700") + 3 * Decimal("105.25")


def test_multiple_positions_reconcile_exactly() -> None:
    state = holding_two()
    marks = [mark(SEC_A, Decimal("101"), CLOSE), mark(SEC_B, Decimal("39.99"), CLOSE)]
    valuation = value_portfolio(state, marks, at(CLOSE))
    assert valuation.cash == Decimal("8900")
    assert [h.value for h in valuation.holdings] == [
        1010,
        Fraction(5, 2) * Fraction(Decimal("39.99")),
    ]
    assert valuation.nav == valuation.cash + sum(h.value for h in valuation.holdings)
    assert valuation.nav == Decimal("8900") + Decimal("1010") + Decimal("99.975")


def test_missing_mark_fails_explicitly() -> None:
    with pytest.raises(MissingMarkError, match="SEC-B"):
        value_portfolio(holding_two(), [mark(SEC_A, Decimal("101"), CLOSE)], at(CLOSE))


def test_marks_for_unheld_securities_are_validated_but_not_required() -> None:
    state = holding_two()
    marks = [mark(SEC_A, 1, CLOSE), mark(SEC_B, 1, CLOSE), mark(SEC_C, 1, CLOSE)]
    assert len(value_portfolio(state, marks, at(CLOSE)).holdings) == 2
    with pytest.raises(FutureMarkError):
        value_portfolio(state, [*marks[:2], mark(SEC_C, 1, CLOSE + 1)], at(CLOSE))


@pytest.mark.parametrize("price", [0, Decimal("-1"), Decimal("NaN"), Decimal("Infinity"), 1.0])
def test_invalid_marks_rejected(price: object) -> None:
    with pytest.raises(InvalidAccountingInputError):
        Mark(SEC_A, price, at(CLOSE))  # type: ignore[arg-type]


def test_future_and_stale_marks_rejected() -> None:
    state = holding_two()
    with pytest.raises(FutureMarkError):
        value_portfolio(state, [mark(SEC_A, 1, CLOSE + 1), mark(SEC_B, 1, CLOSE)], at(CLOSE))
    with pytest.raises(StaleMarkError):
        value_portfolio(state, [mark(SEC_A, 1, CLOSE - 1), mark(SEC_B, 1, CLOSE)], at(CLOSE))


def test_duplicate_marks_and_naive_times_rejected() -> None:
    state = holding_two()
    for repeated in (2, 1):  # conflicting and identical duplicates alike
        with pytest.raises(InvalidAccountingInputError, match="several marks"):
            value_portfolio(
                state,
                [mark(SEC_A, 1, CLOSE), mark(SEC_A, repeated, CLOSE), mark(SEC_B, 1, CLOSE)],
                at(CLOSE),
            )
    with pytest.raises(InvalidAccountingInputError, match="naive"):
        value_portfolio(state, [], at(CLOSE).replace(tzinfo=None))


def test_cannot_value_before_the_states_accounting_time() -> None:
    state = holding_two()
    with pytest.raises(InvalidAccountingInputError, match="before the state"):
        value_portfolio(state, [mark(SEC_A, 1, 1), mark(SEC_B, 1, 1)], at(1))


def test_fractional_quantities_are_valued_exactly() -> None:
    state = apply_event(PortfolioState(0, {SEC_A: 100}, at(0)), split("rs", SEC_A, 1, 3, 1))
    assert state.quantity(SEC_A) == Fraction(100, 3)
    valuation = value_portfolio(state, [mark(SEC_A, Decimal("3.00"), CLOSE)], at(CLOSE))
    assert valuation.nav == 100  # 100/3 x 3, with no rounding residue


def test_a_mark_is_matched_only_by_security_id() -> None:
    # A price for one security never values another, whatever their tickers or issuer.
    state = apply_events(initial(Decimal("1000")), [buy("f1", SEC_A, 1, 100, 1)])
    with pytest.raises(MissingMarkError, match="SEC-A"):
        value_portfolio(state, [mark(SEC_B, 100, CLOSE)], at(CLOSE))


def test_valuation_at_a_split_time_uses_post_split_units() -> None:
    after = apply_event(PortfolioState(0, {SEC_A: 25}, at(0)), split("s1", SEC_A, 4, 1, CLOSE))
    valuation = value_portfolio(after, [mark(SEC_A, 100, CLOSE)], at(CLOSE))
    assert [(h.quantity, h.value) for h in valuation.holdings] == [(100, 10_000)]
