"""B. Trade accounting and C. transaction costs."""

from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest

from equity_research.accounting import (
    EventId,
    InsufficientCashError,
    InsufficientPositionError,
    InvalidAccountingInputError,
    Side,
    Trade,
    apply_event,
    one_way_cost,
    scenario_bps,
    trade_cost,
)
from equity_research.config import CostScenario
from support.synthetic_accounting import BPS, COST_MODEL, SEC_A, SEC_B, at, buy, initial, sell

# -- B. trades ------------------------------------------------------------------------------------


def test_ordinary_buy() -> None:
    state = apply_event(
        initial(Decimal("10000")), buy("f1", SEC_A, 10, Decimal("123.45"), 1, Decimal("1.23"))
    )
    assert state.cash == Decimal("10000") - Decimal("1234.50") - Decimal("1.23")
    assert state.quantity(SEC_A) == 10
    assert state.as_of == at(1)
    assert state.applied_event_ids == {EventId("f1")}


def test_ordinary_sell() -> None:
    state = apply_event(initial(Decimal("10000")), buy("f1", SEC_A, 10, Decimal("100"), 1))
    state = apply_event(state, sell("f2", SEC_A, 4, Decimal("110"), 2, Decimal("0.44")))
    assert state.cash == Decimal("9000") + Decimal("440") - Decimal("0.44")
    assert state.quantity(SEC_A) == 6


def test_complete_liquidation_removes_the_position() -> None:
    state = apply_event(
        initial(Decimal("10000")), buy("f1", SEC_A, Fraction(7, 3), Decimal("30"), 1)
    )
    state = apply_event(state, sell("f2", SEC_A, Fraction(7, 3), Decimal("30"), 2))
    assert SEC_A not in state.positions
    assert state.quantity(SEC_A) == 0
    assert state.cash == 10000


def test_insufficient_cash_is_rejected_not_resized() -> None:
    start = initial(Decimal("1000"))
    exactly_affordable = buy("f1", SEC_A, 10, Decimal("99.90"), 1, Decimal("1.00"))
    assert apply_event(start, exactly_affordable).cash == 0
    one_cent_short = buy("f2", SEC_A, 10, Decimal("99.90"), 1, Decimal("1.01"))
    with pytest.raises(InsufficientCashError):
        apply_event(start, one_cent_short)


def test_overselling_and_shorting_rejected() -> None:
    state = apply_event(initial(), buy("f1", SEC_A, 10, Decimal("50"), 1))
    with pytest.raises(InsufficientPositionError):
        apply_event(state, sell("f2", SEC_A, Fraction(10) + Fraction(1, 10**9), Decimal("50"), 2))
    with pytest.raises(InsufficientPositionError):
        apply_event(state, sell("f3", SEC_B, 1, Decimal("50"), 2))  # never held: no short


def test_sale_whose_cost_exceeds_proceeds_and_cash_is_rejected() -> None:
    state = apply_event(initial(Decimal("10")), buy("f1", SEC_A, 1, Decimal("10"), 1))
    with pytest.raises(InsufficientCashError):
        apply_event(state, sell("f2", SEC_A, 1, Decimal("1"), 2, Decimal("1.01")))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("quantity", 0),
        ("quantity", -1),
        ("quantity", 1.5),
        ("price", 0),
        ("price", Decimal("-1")),
        ("price", Decimal("NaN")),
        ("price", Decimal("Infinity")),
        ("cost", Decimal("-0.01")),
        ("cost", 0.1),
    ],
)
def test_invalid_trade_values_rejected(field: str, value: object) -> None:
    fields: dict[str, Any] = {"quantity": 1, "price": Decimal("10"), "cost": 0}
    fields[field] = value
    with pytest.raises(InvalidAccountingInputError):
        Trade(
            EventId("f1"),
            SEC_A,
            Side.BUY,
            fields["quantity"],
            fields["price"],
            at(1),
            fields["cost"],
        )  # type: ignore[arg-type]


def test_invalid_trade_identity_and_time_rejected() -> None:
    with pytest.raises(InvalidAccountingInputError, match="SecurityId"):
        Trade(EventId("f1"), "ABC", Side.BUY, 1, 1, at(1), 0)  # type: ignore[arg-type]
    with pytest.raises(InvalidAccountingInputError, match="naive"):
        Trade(EventId("f1"), SEC_A, Side.BUY, 1, 1, at(1).replace(tzinfo=None), 0)
    with pytest.raises(InvalidAccountingInputError, match="Side"):
        Trade(EventId("f1"), SEC_A, "buy", 1, 1, at(1), 0)  # type: ignore[arg-type]


def test_explicit_cost_deducted_once_and_zero_cost_trade() -> None:
    cost = trade_cost(10, Decimal("100"), BPS["base"])
    assert cost == 1
    with_cost = apply_event(initial(Decimal("5000")), buy("f1", SEC_A, 10, Decimal("100"), 1, cost))
    without_cost = apply_event(initial(Decimal("5000")), buy("f1", SEC_A, 10, Decimal("100"), 1))
    assert without_cost.cash - with_cost.cash == cost  # exactly once
    assert without_cost.cash == 4000


def test_failed_event_leaves_state_unchanged() -> None:
    state = apply_event(initial(Decimal("1000")), buy("f1", SEC_A, 5, Decimal("100"), 1))
    snapshot = (
        state.cash,
        dict(state.positions),
        state.as_of,
        state.last_rank,
        state.applied_event_ids,
    )
    for bad in (
        buy("f2", SEC_A, 6, Decimal("100"), 2),
        sell("f3", SEC_A, 6, Decimal("100"), 2),
    ):
        with pytest.raises((InsufficientCashError, InsufficientPositionError)):
            apply_event(state, bad)
    assert (
        state.cash,
        dict(state.positions),
        state.as_of,
        state.last_rank,
        state.applied_event_ids,
    ) == snapshot


# -- C. transaction costs ---------------------------------------------------------------------


def test_configured_scenarios_are_read_not_hard_coded() -> None:
    assert {s.role: scenario_bps(s) for s in COST_MODEL.scenarios} == {
        "diagnostic": 0,
        "base": 10,
        "stress": 20,
    }


@pytest.mark.parametrize(
    ("role", "notional", "expected"),
    [
        ("diagnostic", Decimal("12345.67"), Decimal("0")),
        ("base", Decimal("10000"), Decimal("10")),
        ("base", Decimal("12345.67"), Decimal("12.34567")),
        ("stress", Decimal("10000"), Decimal("20")),
        ("stress", Decimal("12345.67"), Decimal("24.69134")),
    ],
)
def test_known_cost_calculations(role: str, notional: Decimal, expected: Decimal) -> None:
    assert one_way_cost(notional, BPS[role]) == Fraction(expected)


def test_costs_are_nonnegative_for_either_trade_direction_and_scale_proportionally() -> None:
    assert one_way_cost(Decimal("-500"), 10) == one_way_cost(Decimal("500"), 10) == Fraction(1, 2)
    for factor in (Fraction(2), Fraction(3), Fraction(7, 2)):
        assert one_way_cost(500 * factor, 10) == one_way_cost(500, 10) * factor


def test_fractional_bps_from_config_are_exact() -> None:
    scenario = CostScenario(name="custom", role="stress", one_way_bps=12.5)
    assert scenario_bps(scenario) == Fraction(25, 2)
    scenario = CostScenario(name="odd", role="stress", one_way_bps=0.1)
    assert scenario_bps(scenario) == Fraction(1, 10)  # not the float's binary expansion


def test_invalid_bps_rejected() -> None:
    with pytest.raises(InvalidAccountingInputError):
        one_way_cost(100, -1)
    with pytest.raises(InvalidAccountingInputError):
        one_way_cost(100, 10_001)
    with pytest.raises(InvalidAccountingInputError):
        one_way_cost(100, 10.0)  # type: ignore[arg-type]
