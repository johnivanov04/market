"""Deterministic portfolio accounting: cash, long positions, simulated fills, explicit
costs, valuation and stock splits (Phase 1C.3A).

Exact rational arithmetic throughout. See ``docs/portfolio_accounting.md``. Dividends,
spinoffs, acquisitions and delistings are not supported yet.
"""

from equity_research.accounting.costs import one_way_cost, scenario_bps, trade_cost
from equity_research.accounting.errors import (
    AccountingError,
    AmbiguousSplitError,
    DuplicateEventError,
    FutureMarkError,
    InsufficientCashError,
    InsufficientPositionError,
    InvalidAccountingInputError,
    MissingMarkError,
    OutOfOrderEventError,
    StaleMarkError,
    ValuationError,
)
from equity_research.accounting.events import (
    AccountingEvent,
    EventId,
    EventRank,
    Side,
    StockSplit,
    Trade,
    order_key,
)
from equity_research.accounting.ledger import apply_event, apply_events
from equity_research.accounting.numbers import ExactInput, exact, to_decimal
from equity_research.accounting.state import PortfolioState
from equity_research.accounting.valuation import Holding, Mark, Valuation, value_portfolio

__all__ = [
    "AccountingError",
    "AccountingEvent",
    "AmbiguousSplitError",
    "DuplicateEventError",
    "EventId",
    "EventRank",
    "ExactInput",
    "FutureMarkError",
    "Holding",
    "InsufficientCashError",
    "InsufficientPositionError",
    "InvalidAccountingInputError",
    "Mark",
    "MissingMarkError",
    "OutOfOrderEventError",
    "PortfolioState",
    "Side",
    "StaleMarkError",
    "StockSplit",
    "Trade",
    "Valuation",
    "ValuationError",
    "apply_event",
    "apply_events",
    "exact",
    "one_way_cost",
    "order_key",
    "scenario_bps",
    "to_decimal",
    "trade_cost",
    "value_portfolio",
]
