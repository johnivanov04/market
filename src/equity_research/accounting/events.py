"""Accounting events: simulated fills (``Trade``) and stock splits (``StockSplit``).

Cash-dividend events live in ``equity_research.accounting.dividends``. The union of all
event types and the ordering key are in ``equity_research.accounting.ledger``.

Events describe economic outcomes that **have happened**. A ``Trade`` is an
already-determined simulated fill. There is no order placement, fill generation, slippage
or liquidity logic here.

**Effective time vs. information time.** An event's timestamp (``executed_at``,
``effective_at``, ``entitled_at``, ``paid_at``) is when it takes economic effect on the
portfolio. It is *not* when information about it became available. A split announced
weeks earlier, or recorded by a vendor days later, is accounted for at its effective
time. Whether that information could inform an earlier trading decision is governed by
``KnownAt`` availability (``equity_research.calendar``), never by the accounting record.

**Ordering key.** Events are applied in the order ``(timestamp, rank, event_id)``. Within one
timestamp the ranks are:

====  ============================  =================================================
Rank  Name                          Events
====  ============================  =================================================
0     ``SPLIT``                     stock splits
1     ``CORPORATE_ACTION``          acquisitions, spinoffs, terminal outcomes and
                                    claim resolutions (cash only rises)
2     ``DIVIDEND_ENTITLEMENT``      cash-dividend entitlements (no cash moves)
3     ``DIVIDEND_PAYMENT``          cash-dividend payments (cash rises)
4     ``CONSIDERATION_SETTLEMENT``  deferred acquisition cash paid (cash rises)
5     ``SELL``                      sells whose net cash flow is ``>= 0``
6     ``NET_DEBIT_SELL``            sells whose cost exceeds their gross proceeds
7     ``BUY``                       buys
====  ============================  =================================================

* Splits, corporate actions and dividend entitlements at one timestamp may not touch
  overlapping securities (including acquisition successors and spinoff children); such
  combinations are rejected as ambiguous, so their relative order never matters.
* Mandatory ownership transformations at ``T`` apply before discretionary trades at
  ``T``: a sale at ``T`` cannot avoid them, a purchase at ``T`` does not participate.
* An entitlement at ``T`` captures the holding immediately before trading at ``T``: a sale
  at ``T`` keeps the dividend, a purchase at ``T`` does not earn it.
* Payments and settlements at ``T`` raise cash before any cash-consuming event at ``T``.
* Every sell precedes every buy, so sale proceeds at ``T`` fund purchases at ``T``, and a
  security bought at ``T`` cannot be sold at ``T``.
* Cash-raising sells precede cash-consuming sells. Within one timestamp, cash therefore
  only rises (ranks 0-5) and then only falls (ranks 6-7). Its lowest point is the start or
  the end of the timestamp, so whether a **complete** same-timestamp batch is feasible
  depends only on its aggregate. It never depends on ``event_id``.
* Within a rank, every event moves cash in one direction, positions only in one
  direction, splits multiply, and entitlements only read positions, so the final state
  does not depend on order. ``event_id`` merely makes the sequence deterministic.

A rank is an economic property of the event itself (its kind, side, and sign of net
cash flow), never of its identifier.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import IntEnum, StrEnum
from fractions import Fraction

from equity_research.accounting.errors import InvalidAccountingInputError
from equity_research.accounting.numbers import ExactInput, aware_instant, nonnegative, positive
from equity_research.security import Provenance, SecurityId
from equity_research.security.identity import require_identifier


@dataclass(frozen=True, slots=True, order=True)
class EventId:
    """Unique identifier of one accounting event (e.g. a simulated fill ID)."""

    value: str

    def __post_init__(self) -> None:
        require_identifier(self.value, kind="EventId")

    def __str__(self) -> str:
        return self.value


class Side(StrEnum):
    BUY = "buy"
    SELL = "sell"


class EventRank(IntEnum):
    """Application order of events that share one timestamp."""

    SPLIT = 0
    CORPORATE_ACTION = 1
    """Mandatory ownership transformations and claim resolutions; cash only rises."""
    DIVIDEND_ENTITLEMENT = 2
    """Fixes a cash-dividend entitlement from the holding; moves no cash."""
    DIVIDEND_PAYMENT = 3
    """Converts a previously fixed entitlement into cash."""
    CONSIDERATION_SETTLEMENT = 4
    """Converts previously recognized deferred acquisition cash into cash."""
    SELL = 5
    """A sell with nonnegative net cash flow: ``notional >= cost``."""
    NET_DEBIT_SELL = 6
    """A sell whose explicit cost exceeds its gross proceeds: it consumes cash."""
    BUY = 7


def require_event_id(value: object) -> None:
    if not isinstance(value, EventId):
        raise InvalidAccountingInputError(
            f"event_id must be an EventId, got {type(value).__name__}"
        )


def require_security_id(value: object) -> None:
    if not isinstance(value, SecurityId):
        raise InvalidAccountingInputError(
            f"security_id must be a SecurityId, got {type(value).__name__}"
        )


@dataclass(frozen=True, slots=True)
class Trade:
    """A simulated fill.

    ``price`` is the unadjusted execution price **before** costs. ``cost`` is the explicit
    transaction cost, charged exactly once and never folded into ``price``.

    * Buy: ``cash -= quantity * price + cost``; ``position += quantity``.
    * Sell: ``cash += quantity * price - cost``; ``position -= quantity``.

    A sell whose ``cost`` exceeds its gross proceeds (e.g. a fixed minimum fee on a tiny
    sale) is valid. It is never capped; it consumes cash and has rank ``NET_DEBIT_SELL``.
    """

    event_id: EventId
    security_id: SecurityId
    side: Side
    quantity: Fraction
    price: Fraction
    executed_at: datetime
    cost: Fraction

    def __init__(
        self,
        event_id: EventId,
        security_id: SecurityId,
        side: Side,
        quantity: ExactInput,
        price: ExactInput,
        executed_at: datetime,
        cost: ExactInput,
    ) -> None:
        require_event_id(event_id)
        require_security_id(security_id)
        if not isinstance(side, Side):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError(f"side must be a Side, got {side!r}")
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "security_id", security_id)
        object.__setattr__(self, "side", side)
        object.__setattr__(self, "quantity", positive(quantity, name="quantity"))
        object.__setattr__(self, "price", positive(price, name="price"))
        object.__setattr__(self, "executed_at", aware_instant(executed_at, name="executed_at"))
        object.__setattr__(self, "cost", nonnegative(cost, name="cost"))

    @property
    def timestamp(self) -> datetime:
        return self.executed_at

    @property
    def rank(self) -> EventRank:
        if self.side is Side.BUY:
            return EventRank.BUY
        return EventRank.SELL if self.cash_flow >= 0 else EventRank.NET_DEBIT_SELL

    @property
    def notional(self) -> Fraction:
        """``quantity * price``: traded value before costs."""
        return self.quantity * self.price

    @property
    def cash_flow(self) -> Fraction:
        """The exact change in cash: ``-(notional + cost)`` for a buy, ``notional - cost``
        for a sell."""
        if self.side is Side.BUY:
            return -(self.notional + self.cost)
        return self.notional - self.cost


@dataclass(frozen=True, slots=True)
class StockSplit:
    """``new_shares``-for-``old_shares`` split of ``security_id``, effective at
    ``effective_at``. A forward split has ``new_shares > old_shares``; a reverse split has
    ``new_shares < old_shares``. Non-integer ratios (e.g. 3-for-2) are exact.

    Holdings become ``quantity * new_shares / old_shares``. Cash is untouched, nothing is
    traded, and no cost is charged. Fractional results are kept (no cash-in-lieu yet).
    """

    event_id: EventId
    security_id: SecurityId
    new_shares: Fraction
    old_shares: Fraction
    effective_at: datetime
    provenance: Provenance

    def __init__(
        self,
        event_id: EventId,
        security_id: SecurityId,
        new_shares: ExactInput,
        old_shares: ExactInput,
        effective_at: datetime,
        provenance: Provenance,
    ) -> None:
        require_event_id(event_id)
        require_security_id(security_id)
        if not isinstance(provenance, Provenance):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("provenance must be a Provenance")
        new = positive(new_shares, name="new_shares")
        old = positive(old_shares, name="old_shares")
        if new == old:
            raise InvalidAccountingInputError("a 1-for-1 split is not a split")
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "security_id", security_id)
        object.__setattr__(self, "new_shares", new)
        object.__setattr__(self, "old_shares", old)
        object.__setattr__(self, "effective_at", aware_instant(effective_at, name="effective_at"))
        object.__setattr__(self, "provenance", provenance)

    @property
    def timestamp(self) -> datetime:
        return self.effective_at

    @property
    def rank(self) -> EventRank:
        return EventRank.SPLIT

    @property
    def ratio(self) -> Fraction:
        """New shares per old share."""
        return self.new_shares / self.old_shares

    def theoretical_price_after(self, price_before: ExactInput) -> Fraction:
        """``price_before * old_shares / new_shares``: the price at which the split is
        value-neutral. A **comparison** value only. It is never a market observation or a
        valuation mark, and actual post-split prices may differ through ordinary market
        movement."""
        return positive(price_before, name="price_before") / self.ratio
