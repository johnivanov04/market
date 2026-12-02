"""Synthetic accounting fixtures. Every security, price and event is invented."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

from hypothesis import strategies as st

from equity_research.accounting import (
    EventId,
    ExactInput,
    Mark,
    PortfolioState,
    Side,
    StockSplit,
    Trade,
    scenario_bps,
)
from equity_research.config import load_phase1_config
from equity_research.security import Provenance, SecurityId, SourceId

BASE_YAML = Path(__file__).resolve().parents[2] / "configs" / "phase1" / "base.yaml"
COST_MODEL = load_phase1_config(BASE_YAML).transaction_costs
BPS = {scenario.role: scenario_bps(scenario) for scenario in COST_MODEL.scenarios}
"""Configured basis points by role: ``diagnostic``, ``base``, ``stress``."""

SEC_A, SEC_B, SEC_C = SecurityId("SEC-A"), SecurityId("SEC-B"), SecurityId("SEC-C")
SECURITIES = (SEC_A, SEC_B, SEC_C)
START = datetime(2026, 9, 1, 13, 30, tzinfo=UTC)
SYNTHETIC_ACTIONS = SourceId("synthetic/corporate-actions")


def at(minutes: int) -> datetime:
    """``START`` plus ``minutes``."""
    return START + timedelta(minutes=minutes)


def initial(cash: ExactInput = Decimal("100000.00")) -> PortfolioState:
    return PortfolioState.initial(cash, START)


def trade(
    event: str,
    security: SecurityId,
    side: Side,
    quantity: ExactInput,
    price: ExactInput,
    minute: int,
    cost: ExactInput = 0,
) -> Trade:
    return Trade(EventId(event), security, side, quantity, price, at(minute), cost)


def buy(
    event: str,
    security: SecurityId,
    quantity: ExactInput,
    price: ExactInput,
    minute: int,
    cost: ExactInput = 0,
) -> Trade:
    return trade(event, security, Side.BUY, quantity, price, minute, cost)


def sell(
    event: str,
    security: SecurityId,
    quantity: ExactInput,
    price: ExactInput,
    minute: int,
    cost: ExactInput = 0,
) -> Trade:
    return trade(event, security, Side.SELL, quantity, price, minute, cost)


def split(
    event: str, security: SecurityId, new: ExactInput, old: ExactInput, minute: int
) -> StockSplit:
    return StockSplit(
        EventId(event),
        security,
        new,
        old,
        at(minute),
        Provenance(SYNTHETIC_ACTIONS, event, "synthetic-snapshot-1"),
    )


def mark(security: SecurityId, price: ExactInput, minute: int) -> Mark:
    return Mark(security, price, at(minute))


# -- Hypothesis strategies (exact values only) ------------------------------------------------

prices = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("5000"), places=2)
quantities = st.one_of(
    st.integers(1, 5_000),
    st.fractions(min_value=Fraction(1, 1000), max_value=Fraction(5_000), max_denominator=1_000),
)
bps_values = st.sampled_from(sorted(BPS.values())) | st.decimals(
    min_value=Decimal("0"), max_value=Decimal("100"), places=2
)
split_ratios = st.tuples(st.integers(1, 20), st.integers(1, 19)).map(
    lambda pair: (pair[0], (pair[0] + pair[1] - 1) % 20 + 1)
)
"""``(new_shares, old_shares)`` in 1..20 with ``new != old`` by construction (no filtering)."""
