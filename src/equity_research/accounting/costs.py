"""Transaction costs: a flat number of basis points of one-way traded notional.

    cost = |quantity * price| * bps / 10_000

The scenarios (diagnostic 0 bps, base 10 bps, stress 20 bps) live in
``configs/phase1/base.yaml`` (``TransactionCostModel``) and are read from there, not
hard-coded. The flat basis-point model is an **initial research assumption**, not a
validated estimate of live execution costs (spread, impact, fees).

The cost is computed once, stored on the ``Trade`` as ``cost``, and deducted once by the
ledger. Execution prices are never cost-adjusted, so there is no second, hidden charge.
"""

from decimal import Decimal
from fractions import Fraction

from equity_research.accounting.errors import InvalidAccountingInputError
from equity_research.accounting.numbers import ExactInput, exact, nonnegative, positive
from equity_research.config import CostScenario

BPS_PER_UNIT = 10_000


def scenario_bps(scenario: CostScenario) -> Fraction:
    """A configured scenario's basis points, exactly.

    The configuration stores ``one_way_bps`` as a float. It is converted through the
    float's shortest decimal representation (``12.5`` becomes exactly 12.5), never through
    its binary expansion.
    """
    if not isinstance(scenario, CostScenario):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise InvalidAccountingInputError("scenario must be a CostScenario")
    return nonnegative(Decimal(repr(scenario.one_way_bps)), name="one_way_bps")


def one_way_cost(notional: ExactInput, bps: ExactInput) -> Fraction:
    """``|notional| * bps / 10_000``, exactly."""
    rate = nonnegative(bps, name="bps")
    if rate > BPS_PER_UNIT:
        raise InvalidAccountingInputError(f"bps must be <= {BPS_PER_UNIT}, got {rate}")
    return abs(exact(notional, name="notional")) * rate / BPS_PER_UNIT


def trade_cost(quantity: ExactInput, price: ExactInput, bps: ExactInput) -> Fraction:
    """Cost of trading ``quantity`` shares at execution price ``price``."""
    return one_way_cost(positive(quantity, name="quantity") * positive(price, name="price"), bps)
