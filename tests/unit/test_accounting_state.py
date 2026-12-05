"""Exact numbers and A. portfolio state."""

from decimal import ROUND_DOWN, Decimal, localcontext
from fractions import Fraction

import pytest

from equity_research.accounting import (
    EventId,
    EventRank,
    InvalidAccountingInputError,
    PortfolioState,
    apply_event,
    exact,
    to_decimal,
)
from equity_research.security import SecurityId
from support.synthetic_accounting import SEC_A, SEC_B, START, buy, initial

# -- exact numbers -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [(7, Fraction(7)), (Decimal("0.10"), Fraction(1, 10)), (Fraction(1, 3), Fraction(1, 3))],
)
def test_exact_inputs_convert_without_loss(value: object, expected: Fraction) -> None:
    assert exact(value, name="x") == expected


@pytest.mark.parametrize(
    "value",
    [
        0.1,
        1.0,
        True,
        "1.00",
        None,
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
    ],
)
def test_floats_and_non_finite_values_rejected(value: object) -> None:
    with pytest.raises(InvalidAccountingInputError):
        exact(value, name="x")


def test_to_decimal_rounds_half_even_and_ignores_caller_context() -> None:
    assert to_decimal(Fraction(1, 8), Decimal("0.01")) == Decimal("0.12")  # 0.125 -> even
    assert to_decimal(Fraction(3, 8), Decimal("0.01")) == Decimal("0.38")  # 0.375 -> even
    assert to_decimal(Fraction(100, 3), Decimal("0.000001")) == Decimal("33.333333")
    huge = Fraction(10**40 + 5, 10)
    with localcontext() as ctx:
        ctx.prec = 3
        ctx.rounding = ROUND_DOWN
        # A 3-digit, round-down caller context would truncate this; to_decimal does not.
        assert to_decimal(huge, Decimal("0.1")) == Decimal("1" + "0" * 39 + ".5")
        assert to_decimal(Fraction(1, 8), Decimal("0.01")) == Decimal("0.12")


# -- A. portfolio state ----------------------------------------------------------------------------


def test_valid_initial_capital() -> None:
    state = initial(Decimal("100000.00"))
    assert state.cash == 100_000
    assert dict(state.positions) == {}
    assert state.as_of == START
    assert state.applied_event_ids == frozenset()


def test_initial_capital_is_explicit_and_validated() -> None:
    with pytest.raises(InvalidAccountingInputError, match="nonnegative"):
        PortfolioState.initial(Decimal("-0.01"), START)
    with pytest.raises(InvalidAccountingInputError, match="float"):
        PortfolioState.initial(100000.0, START)  # type: ignore[arg-type]
    with pytest.raises(InvalidAccountingInputError, match="naive"):
        PortfolioState.initial(1, START.replace(tzinfo=None))


def test_negative_or_zero_positions_rejected() -> None:
    with pytest.raises(InvalidAccountingInputError, match="positive"):
        PortfolioState(0, {SEC_A: -1}, START)
    with pytest.raises(InvalidAccountingInputError, match="positive"):
        PortfolioState(0, {SEC_A: 0}, START)  # zero positions are never stored


def test_positions_are_keyed_by_security_id_not_ticker() -> None:
    with pytest.raises(InvalidAccountingInputError, match="SecurityId"):
        PortfolioState(0, {"ABC": 1}, START)  # type: ignore[dict-item]


def test_distinct_securities_remain_distinct_positions() -> None:
    # Two share classes of one issuer are two SecurityIds, hence two positions.
    class_a, class_b = SecurityId("XYZ-CLASS-A"), SecurityId("XYZ-CLASS-B")
    state = initial()
    state = apply_event(state, buy("f1", class_a, 10, Decimal("100"), 1))
    state = apply_event(state, buy("f2", class_b, 5, Decimal("90"), 2))
    assert dict(state.positions) == {class_a: 10, class_b: 5}
    assert state.quantity(SEC_B) == 0


def test_caller_mutation_cannot_alter_state() -> None:
    source = {SEC_A: Decimal("10")}
    state = PortfolioState(Decimal("5"), source, START)
    source[SEC_A] = Decimal("999")
    source[SEC_B] = Decimal("1")
    assert dict(state.positions) == {SEC_A: 10}
    positions: object = state.positions
    with pytest.raises(TypeError):
        positions[SEC_A] = 1  # type: ignore[index]
    with pytest.raises(AttributeError):
        state.cash = Fraction(0)  # type: ignore[misc]


def test_applied_event_ids_must_be_event_ids() -> None:
    with pytest.raises(InvalidAccountingInputError, match="EventId"):
        PortfolioState(0, {}, START, applied_event_ids=frozenset({"fill-1"}))  # type: ignore[arg-type]
    assert PortfolioState(0, {}, START, applied_event_ids=frozenset({EventId("fill-1")}))


def test_split_cursor_must_hold_security_ids_and_follow_an_applied_event() -> None:
    with pytest.raises(InvalidAccountingInputError, match="SecurityId"):
        PortfolioState(0, {}, START, EventRank.SPLIT, splits_at_as_of=frozenset({"SEC-A"}))  # type: ignore[arg-type]
    with pytest.raises(InvalidAccountingInputError, match="applied event"):
        PortfolioState(0, {}, START, None, splits_at_as_of=frozenset({SEC_A}))
    assert PortfolioState(0, {}, START, EventRank.SPLIT, splits_at_as_of=frozenset({SEC_A}))
