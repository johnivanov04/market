"""Deterministic application of accounting events to an immutable portfolio state.

``apply_event`` and ``apply_events`` are pure. They return a new ``PortfolioState`` or
raise, and the input state is never modified. ``apply_events`` is atomic: if any event in
the batch fails, nothing is applied, and the caller still holds the original state.

Rules:

* **Order.** Events apply in ``order_key`` order: timestamp, then rank (split, cash-raising
  sell, net-debit sell, buy), then event ID (see ``equity_research.accounting.events``).
  A batch is sorted by that key, so the result never depends on the order the caller
  listed events in, and the feasibility of a complete same-timestamp batch never depends
  on event IDs.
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
  normalized record*. It cannot recognise one economic action recorded under two IDs.
* **Ambiguous splits.** A second split of one security at one effective timestamp is
  rejected (``AmbiguousSplitError``), never compounded or ordered by ID.
* **No negative cash, no shorts.** A buy that cannot be paid for in full, or a sale larger
  than the holding, is rejected. It is never resized.
"""

from collections.abc import Iterable
from fractions import Fraction

from equity_research.accounting.errors import (
    AmbiguousSplitError,
    DuplicateEventError,
    InsufficientCashError,
    InsufficientPositionError,
    InvalidAccountingInputError,
    OutOfOrderEventError,
)
from equity_research.accounting.events import AccountingEvent, Side, StockSplit, Trade, order_key
from equity_research.accounting.state import PortfolioState
from equity_research.security import SecurityId


def _check_admissible(state: PortfolioState, event: AccountingEvent) -> None:
    if not isinstance(event, Trade | StockSplit):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise InvalidAccountingInputError(f"unsupported event {type(event).__name__}")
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
    if (
        isinstance(event, StockSplit)
        and event.timestamp == state.as_of
        and event.security_id in state.splits_at_as_of
    ):
        raise AmbiguousSplitError(
            f"split {event.event_id}: {event.security_id} already has a split effective at "
            f"{event.timestamp.isoformat()}; duplicate record or second action is ambiguous"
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


def apply_event(state: PortfolioState, event: AccountingEvent) -> PortfolioState:
    """``state`` after ``event``. Raises without side effects if the event is rejected."""
    if not isinstance(state, PortfolioState):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise InvalidAccountingInputError("state must be a PortfolioState")
    _check_admissible(state, event)
    positions = dict(state.positions)
    cash = state.cash
    match event:
        case Trade(side=Side.BUY):
            cash = state.cash + event.cash_flow
            if cash < 0:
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
    )


def apply_events(state: PortfolioState, events: Iterable[AccountingEvent]) -> PortfolioState:
    """Apply a batch atomically, in ``order_key`` order. Raises if any event is rejected,
    leaving the caller's ``state`` as the valid result."""
    batch = list(events)
    for event in batch:
        if not isinstance(event, Trade | StockSplit):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError(f"unsupported event {type(event).__name__}")
    ids = [event.event_id for event in batch]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise DuplicateEventError(f"duplicate event ids in batch: {[str(i) for i in duplicates]}")
    result = state
    for event in sorted(batch, key=order_key):
        result = apply_event(result, event)
    return result
