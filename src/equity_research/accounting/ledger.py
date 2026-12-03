"""Deterministic application of accounting events to an immutable portfolio state.

``apply_event`` and ``apply_events`` are pure. They return a new ``PortfolioState`` or
raise, and the input state is never modified. ``apply_events`` is atomic: if any event in
the batch fails, nothing is applied, and the caller still holds the original state.

Rules:

* **Order.** Events apply in ``order_key`` order: timestamp, then rank (split, dividend
  entitlement, dividend payment, cash-raising sell, net-debit sell, buy), then event ID
  (see ``equity_research.accounting.events``). A batch is sorted by that key, so the
  result never depends on the order the caller listed events in, and the feasibility of a
  complete same-timestamp batch never depends on event IDs.
* **No going back.** An event whose ``(timestamp, rank)`` precedes the state's cursor
  ``(as_of, last_rank)`` is rejected (``OutOfOrderEventError``). It would have to be
  inserted into history already applied. This includes any event before an initial
  state's ``as_of``.
* **Incremental application** (one ``apply_event`` call, or one batch, at a time) checks
  each event against the history applied so far. It is order-independent only to the
  extent that the cursor forces rank order; same-timestamp events supplied in separate
  calls are not treated as one simultaneous batch. Supply a timestamp's complete event set
  to ``apply_events`` to obtain the aggregate feasibility guarantee.
* **No duplicates.** An event ID that was already applied, or that appears twice in a
  batch, is rejected (``DuplicateEventError``). This prevents re-applying the *same
  normalized record*. A dividend's entitlement or payment is also rejected a second time
  by its ``DividendId``, whatever the event IDs (``DuplicateDividendError``).
* **Ambiguous corporate actions.** A second split of one security at one effective
  timestamp (``AmbiguousSplitError``), or a split and a dividend entitlement of one
  security at one timestamp (``AmbiguousCorporateActionError``), is rejected, never
  ordered by ID. Incremental application cannot bypass this: the split is remembered for
  the rest of its timestamp, and a split after a same-timestamp entitlement is out of
  order.
* **No negative cash, no shorts.** A buy that cannot be paid for in full from cash, or a
  sale larger than the holding, is rejected. It is never resized. Outstanding dividend
  receivables never count as cash.
"""

from collections.abc import Iterable
from datetime import datetime
from fractions import Fraction

from equity_research.accounting.dividends import (
    DividendEntitlement,
    DividendPayment,
    DividendRecord,
)
from equity_research.accounting.errors import (
    AmbiguousCorporateActionError,
    AmbiguousSplitError,
    DividendConflictError,
    DividendPaymentError,
    DuplicateDividendError,
    DuplicateEventError,
    InsufficientCashError,
    InsufficientPositionError,
    InvalidAccountingInputError,
    OutOfOrderEventError,
    UnknownDividendError,
)
from equity_research.accounting.events import EventId, EventRank, Side, StockSplit, Trade
from equity_research.accounting.state import PortfolioState
from equity_research.security import SecurityId

type AccountingEvent = Trade | StockSplit | DividendEntitlement | DividendPayment
_EVENT_TYPES = (Trade, StockSplit, DividendEntitlement, DividendPayment)


def order_key(event: AccountingEvent) -> tuple[datetime, EventRank, EventId]:
    """The deterministic application order of events (see ``accounting.events``)."""
    return (event.timestamp, event.rank, event.event_id)


def _require_event(event: object) -> None:
    if not isinstance(event, _EVENT_TYPES):
        raise InvalidAccountingInputError(f"unsupported event {type(event).__name__}")


def _check_admissible(state: PortfolioState, event: AccountingEvent) -> None:
    _require_event(event)
    if event.event_id in state.applied_event_ids:
        raise DuplicateEventError(f"event {event.event_id} has already been applied")
    cursor_passed = event.timestamp < state.as_of or (
        event.timestamp == state.as_of
        and state.last_rank is not None
        and event.rank < state.last_rank
    )
    if cursor_passed:
        raise OutOfOrderEventError(
            f"event {event.event_id} at {event.timestamp.isoformat()} ({event.rank.name}) "
            f"precedes already-applied history at {state.as_of.isoformat()}"
            + (f" ({state.last_rank.name})" if state.last_rank is not None else "")
        )
    split_here: frozenset[SecurityId] = (
        state.splits_at_as_of if event.timestamp == state.as_of else frozenset()
    )
    if isinstance(event, StockSplit) and event.security_id in split_here:
        raise AmbiguousSplitError(
            f"split {event.event_id}: {event.security_id} already has a split effective at "
            f"{event.timestamp.isoformat()}; duplicate record or second action is ambiguous"
        )
    if isinstance(event, DividendEntitlement) and event.dividend.security_id in split_here:
        raise AmbiguousCorporateActionError(
            f"entitlement {event.event_id}: {event.dividend.security_id} also splits at "
            f"{event.timestamp.isoformat()}; whether the dividend is per pre-split or "
            "post-split share is ambiguous"
        )


def _with_position(
    positions: dict[SecurityId, Fraction], security: SecurityId, quantity: Fraction
) -> dict[SecurityId, Fraction]:
    updated = dict(positions)
    if quantity == 0:
        updated.pop(security, None)  # zero positions are removed, never stored
    else:
        updated[security] = quantity
    return updated


def _entitle(state: PortfolioState, event: DividendEntitlement) -> DividendRecord:
    terms = event.dividend
    existing = state.dividends.get(terms.dividend_id)
    if existing is not None:
        if existing.dividend.economic_terms != terms.economic_terms:
            raise DividendConflictError(
                f"dividend {terms.dividend_id} is already recorded with different terms "
                f"(security {existing.security_id})"
            )
        raise DuplicateDividendError(
            f"dividend {terms.dividend_id} was already entitled by event {existing.entitled_by}"
        )
    # Entitlements rank before every trade at their timestamp, so the holding now is the
    # holding immediately before trading at the entitlement boundary.
    return DividendRecord(terms, state.quantity(terms.security_id), event.event_id)


def _settle(state: PortfolioState, event: DividendPayment) -> DividendRecord:
    terms = event.dividend
    record = state.dividends.get(terms.dividend_id)
    if record is None:
        raise UnknownDividendError(
            f"payment {event.event_id}: no processed entitlement for {terms.dividend_id}"
        )
    if record.dividend.economic_terms != terms.economic_terms:
        raise DividendConflictError(
            f"payment {event.event_id}: terms differ from dividend {terms.dividend_id} as "
            f"entitled (security {record.security_id})"
        )
    if record.paid_by is not None:
        raise DuplicateDividendError(
            f"dividend {terms.dividend_id} was already paid by event {record.paid_by}"
        )
    if event.amount is not None and event.amount != record.amount:
        raise DividendPaymentError(
            f"payment {event.event_id} of {event.amount} does not equal the receivable "
            f"{record.amount} for {terms.dividend_id}; partial payments are unsupported"
        )
    return record.settled(event)


def apply_event(state: PortfolioState, event: AccountingEvent) -> PortfolioState:
    """``state`` after ``event``. Raises without side effects if the event is rejected."""
    if not isinstance(state, PortfolioState):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise InvalidAccountingInputError("state must be a PortfolioState")
    _check_admissible(state, event)
    positions = dict(state.positions)
    dividends = dict(state.dividends)
    cash = state.cash
    match event:
        case Trade(side=Side.BUY):
            cash = state.cash + event.cash_flow
            if cash < 0:  # spendable cash only: receivables never fund a purchase
                raise InsufficientCashError(
                    f"buy {event.event_id} needs {event.notional + event.cost} but cash is "
                    f"{state.cash}"
                )
            positions = _with_position(
                positions, event.security_id, state.quantity(event.security_id) + event.quantity
            )
        case Trade():
            held = state.quantity(event.security_id)
            if event.quantity > held:
                raise InsufficientPositionError(
                    f"sell {event.event_id} of {event.quantity} {event.security_id} exceeds "
                    f"the {held} held"
                )
            cash = state.cash + event.cash_flow
            if cash < 0:
                raise InsufficientCashError(
                    f"sell {event.event_id}: cost {event.cost} exceeds proceeds plus cash "
                    f"{state.cash}"
                )
            positions = _with_position(positions, event.security_id, held - event.quantity)
        case StockSplit():
            held = state.quantity(event.security_id)
            if held:
                positions = _with_position(positions, event.security_id, held * event.ratio)
        case DividendEntitlement():
            dividends[event.dividend.dividend_id] = _entitle(state, event)  # no cash moves
        case DividendPayment():
            settled = _settle(state, event)
            dividends[event.dividend.dividend_id] = settled
            cash = state.cash + settled.amount  # the fixed receivable, never re-derived
    # Securities split at the new ``as_of``; the set restarts whenever time advances.
    splits: frozenset[SecurityId] = (
        state.splits_at_as_of if event.timestamp == state.as_of else frozenset()
    )
    if isinstance(event, StockSplit):
        splits = splits | {event.security_id}
    return PortfolioState(
        cash=cash,
        positions=positions,
        as_of=event.timestamp,
        last_rank=event.rank,
        applied_event_ids=state.applied_event_ids | {event.event_id},
        splits_at_as_of=splits,
        dividends=dividends,
    )


def apply_events(state: PortfolioState, events: Iterable[AccountingEvent]) -> PortfolioState:
    """Apply a batch atomically, in ``order_key`` order. Raises if any event is rejected,
    leaving the caller's ``state`` as the valid result."""
    batch = list(events)
    for event in batch:
        _require_event(event)
    ids = [event.event_id for event in batch]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise DuplicateEventError(f"duplicate event ids in batch: {[str(i) for i in duplicates]}")
    result = state
    for event in sorted(batch, key=order_key):
        result = apply_event(result, event)
    return result
