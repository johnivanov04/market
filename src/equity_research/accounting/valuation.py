"""Portfolio valuation from explicitly supplied, unadjusted, contemporaneous marks.

    NAV = cash + sum(quantity * mark price) + outstanding dividend receivables

Each component is explicit in the ``Valuation``. Receivables are valued at their recorded
face amount (an initial simplified convention: no discounting or credit risk) and need no
security mark, so a receivable survives the sale of the shares that earned it. A payment
moves value from receivables to cash without changing NAV.

**No dividend double counting.** No ex-dividend price adjustment is ever manufactured.
The market-value change of a holding comes only from the supplied unadjusted marks, and
the dividend only from the receivable and its payment. A dividend-adjusted mark would
count the dividend twice and must never be supplied.

**Mark policy.** For now, every mark must be observed **exactly** at the valuation
timestamp:
* a mark observed later is rejected (``FutureMarkError``);
* a mark observed earlier is rejected (``StaleMarkError``). No staleness or
  forward-fill policy exists yet.

Every held security needs a mark (``MissingMarkError``). A missing mark is never treated
as zero, never carried forward, and the holding is never dropped. Mark prices must be
strictly positive. A worthless security is a terminal-value question for a later phase.

**Caller responsibilities.** A mark is matched to a position by ``SecurityId`` only, never
by ticker or issuer. Valuation cannot verify that a mark is an unadjusted economic price in
the **same share units** as the position: after a split, the mark must be a post-split
price, and a contemporaneous timestamp does not prove the adjustment basis. The caller
must also have applied every economic event up to ``valued_at``; valuing a state at a
later time assumes nothing happened in between.

**Accounting vs. decision information.** A mark observed at ``T`` is used here to measure
value *at* ``T``. That does not make it available to a trading decision at ``T``. Whether
a price was known at a decision timestamp is governed by ``KnownAt``
(``equity_research.calendar``). For example, a closing print exists at 16:00 but may not be
received until later.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from equity_research.accounting.dividends import DividendRecord
from equity_research.accounting.errors import (
    FutureMarkError,
    InvalidAccountingInputError,
    MissingMarkError,
    StaleMarkError,
)
from equity_research.accounting.numbers import ExactInput, aware_instant, positive
from equity_research.accounting.state import PortfolioState
from equity_research.security import SecurityId


@dataclass(frozen=True, slots=True)
class Mark:
    """An unadjusted price for ``security_id``, observed at ``observed_at``."""

    security_id: SecurityId
    price: Fraction
    observed_at: datetime

    def __init__(self, security_id: SecurityId, price: ExactInput, observed_at: datetime) -> None:
        if not isinstance(security_id, SecurityId):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("security_id must be a SecurityId")
        object.__setattr__(self, "security_id", security_id)
        object.__setattr__(self, "price", positive(price, name="mark price"))
        object.__setattr__(self, "observed_at", aware_instant(observed_at, name="observed_at"))


@dataclass(frozen=True, slots=True)
class Holding:
    security_id: SecurityId
    quantity: Fraction
    price: Fraction

    @property
    def value(self) -> Fraction:
        return self.quantity * self.price


@dataclass(frozen=True, slots=True)
class Valuation:
    """A reconciled valuation, exactly:
    ``nav == cash + holdings_value + receivables_value``."""

    valued_at: datetime
    cash: Fraction
    holdings: tuple[Holding, ...]
    receivables: tuple[DividendRecord, ...] = ()

    @property
    def holdings_value(self) -> Fraction:
        return sum((h.value for h in self.holdings), Fraction(0))

    @property
    def receivables_value(self) -> Fraction:
        """Outstanding dividend receivables at face amount."""
        return sum((r.outstanding for r in self.receivables), Fraction(0))

    @property
    def nav(self) -> Fraction:
        return self.cash + self.holdings_value + self.receivables_value


def value_portfolio(state: PortfolioState, marks: Iterable[Mark], valued_at: datetime) -> Valuation:
    """Value ``state`` at ``valued_at`` from contemporaneous marks, or raise.

    Only events already applied to ``state`` count: a future payment or entitlement
    contributes nothing until the caller applies it, and a state cannot be valued before
    its ``as_of``.

    ``valued_at`` must not precede the state's accounting time ``as_of``. All supplied
    marks are validated, including those for securities not held, and at most one mark per
    security is allowed.
    """
    at = aware_instant(valued_at, name="valued_at")
    if at < state.as_of:
        raise InvalidAccountingInputError(
            f"cannot value at {at.isoformat()}, before the state's accounting time "
            f"{state.as_of.isoformat()}"
        )
    by_security: dict[SecurityId, Mark] = {}
    for mark in marks:
        if not isinstance(mark, Mark):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError(f"marks must be Mark, got {type(mark).__name__}")
        if mark.security_id in by_security:
            raise InvalidAccountingInputError(f"several marks for {mark.security_id}")
        if mark.observed_at > at:
            raise FutureMarkError(
                f"mark for {mark.security_id} observed {mark.observed_at.isoformat()}, after "
                f"the valuation time {at.isoformat()}"
            )
        if mark.observed_at < at:
            raise StaleMarkError(
                f"mark for {mark.security_id} observed {mark.observed_at.isoformat()}, before "
                f"the valuation time {at.isoformat()}; marks must be contemporaneous"
            )
        by_security[mark.security_id] = mark
    missing = [str(s) for s in state.positions if s not in by_security]
    if missing:
        raise MissingMarkError(f"no mark for held securities {missing}")
    holdings = tuple(
        Holding(security, quantity, by_security[security].price)
        for security, quantity in state.positions.items()
    )
    return Valuation(
        valued_at=at, cash=state.cash, holdings=holdings, receivables=state.receivables
    )
