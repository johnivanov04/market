"""Deterministic portfolio accounting: cash, long positions, simulated fills, explicit
costs, valuation, stock splits (Phase 1C.3A) and ordinary USD cash dividends (1C.3B).

Exact rational arithmetic throughout. See ``docs/portfolio_accounting.md``. Spinoffs,
acquisitions, delistings and other distributions are not supported yet.
"""

from equity_research.accounting.costs import one_way_cost, scenario_bps, trade_cost
from equity_research.accounting.dividends import (
    CashDividend,
    DividendEntitlement,
    DividendId,
    DividendPayment,
    DividendRecord,
    DividendStatus,
)
from equity_research.accounting.errors import (
    AccountingError,
    AmbiguousCorporateActionError,
    AmbiguousSplitError,
    DividendConflictError,
    DividendError,
    DividendPaymentError,
    DuplicateDividendError,
    DuplicateEventError,
    FutureMarkError,
    InsufficientCashError,
    InsufficientPositionError,
    InvalidAccountingInputError,
    MissingMarkError,
    OutOfOrderEventError,
    StaleMarkError,
    UnknownDividendError,
    ValuationError,
)
from equity_research.accounting.events import EventId, EventRank, Side, StockSplit, Trade
from equity_research.accounting.ledger import (
    AccountingEvent,
    apply_event,
    apply_events,
    order_key,
)
from equity_research.accounting.numbers import ExactInput, exact, to_decimal
from equity_research.accounting.state import PortfolioState
from equity_research.accounting.valuation import Holding, Mark, Valuation, value_portfolio

__all__ = [
    "AccountingError",
    "AccountingEvent",
    "AmbiguousCorporateActionError",
    "AmbiguousSplitError",
    "CashDividend",
    "DividendConflictError",
    "DividendEntitlement",
    "DividendError",
    "DividendId",
    "DividendPayment",
    "DividendPaymentError",
    "DividendRecord",
    "DividendStatus",
    "DuplicateDividendError",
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
    "UnknownDividendError",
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
