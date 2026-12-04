"""Deterministic application of accounting events to an immutable portfolio state.

``apply_event`` and ``apply_events`` are pure. They return a new ``PortfolioState`` or
raise, and the input state is never modified. ``apply_events`` is atomic: if any event in
the batch fails, nothing is applied, and the caller still holds the original state.

Rules:

* **Order.** Events apply in ``order_key`` order: timestamp, then rank (split, corporate
  action, dividend entitlement, dividend payment, consideration settlement, cash-raising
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
  normalized record*. A dividend's entitlement or payment is also rejected a second time
  by its ``DividendId``, whatever the event IDs (``DuplicateDividendError``).
* **Ambiguous corporate actions.** At one timestamp, splits, corporate actions (including
  claim resolutions) and dividend entitlements may not touch overlapping securities,
  counting acquisition successors and spinoff children. A second split of one security is
  an ``AmbiguousSplitError``; any other overlap an ``AmbiguousCorporateActionError``. They
  are rejected, never ordered by ID. Incremental application cannot bypass this: what was
  applied at ``as_of`` is remembered (``splits_at_as_of``, ``transformed_at_as_of``), and a
  lower-ranked event after a higher-ranked one is out of order.
* **Extinguished and restricted securities.** No event may trade, split, entitle,
  transform or create shares of a security extinguished by a terminal action
  (``TerminatedSecurityError``) or frozen by an unresolved claim
  (``RestrictedSecurityError``), except the ``ClaimResolution`` of that claim. Payments of
  earlier dividends and settlements of earlier consideration are unaffected.
* **No negative cash, no shorts.** A buy that cannot be paid for in full from cash, or a
  sale larger than the holding, is rejected. It is never resized. Outstanding dividend and
  consideration receivables never count as cash.
"""

from collections.abc import Iterable
from datetime import datetime
from fractions import Fraction

from equity_research.accounting.corporate_actions import (
    Acquisition,
    ActionId,
    ActionRecord,
    ActionStatus,
    CashTiming,
    ClaimResolution,
    ConfirmedWorthless,
    ConsiderationSettlement,
    CorporateAction,
    CorporateActionEvent,
    Spinoff,
    UnresolvedTerminalOutcome,
)
from equity_research.accounting.dividends import (
    DividendEntitlement,
    DividendPayment,
    DividendRecord,
)
from equity_research.accounting.errors import (
    AmbiguousCorporateActionError,
    AmbiguousSplitError,
    ClaimResolutionError,
    ConsiderationSettlementError,
    CorporateActionConflictError,
    DividendConflictError,
    DividendPaymentError,
    DuplicateCorporateActionError,
    DuplicateDividendError,
    DuplicateEventError,
    InsufficientCashError,
    InsufficientPositionError,
    InvalidAccountingInputError,
    OutOfOrderEventError,
    RestrictedSecurityError,
    TerminatedSecurityError,
    UnknownCorporateActionError,
    UnknownDividendError,
)
from equity_research.accounting.events import EventId, EventRank, Side, StockSplit, Trade
from equity_research.accounting.state import PortfolioState
from equity_research.security import SecurityId

type AccountingEvent = (
    Trade
    | StockSplit
    | DividendEntitlement
    | DividendPayment
    | CorporateActionEvent
    | ConsiderationSettlement
    | ClaimResolution
)
_EVENT_TYPES = (
    Trade,
    StockSplit,
    DividendEntitlement,
    DividendPayment,
    CorporateActionEvent,
    ConsiderationSettlement,
    ClaimResolution,
)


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
    # A re-applied or conflicting action identity is reported as such, before any overlap.
    if isinstance(event, CorporateActionEvent):
        _new_action(state, event.action)
    if isinstance(event, ClaimResolution):
        _new_action(state, event.outcome)
        _resolve(state, event)
    split_here: frozenset[SecurityId] = (
        state.splits_at_as_of if event.timestamp == state.as_of else frozenset()
    )
    if isinstance(event, StockSplit) and event.security_id in split_here:
        raise AmbiguousSplitError(
            f"split {event.event_id}: {event.security_id} already has a split effective at "
            f"{event.timestamp.isoformat()}; duplicate record or second action is ambiguous"
        )
    transformed_here: frozenset[SecurityId] = (
        state.transformed_at_as_of if event.timestamp == state.as_of else frozenset()
    )
    if (
        isinstance(event, DividendEntitlement)
        and event.dividend.security_id in split_here | transformed_here
    ):
        raise AmbiguousCorporateActionError(
            f"entitlement {event.event_id}: {event.dividend.security_id} also splits or "
            f"is transformed at {event.timestamp.isoformat()}; the share basis of the "
            "dividend is ambiguous"
        )
    if isinstance(event, CorporateActionEvent | ClaimResolution):
        overlap = event.affected_securities & (split_here | transformed_here)
        if overlap:
            raise AmbiguousCorporateActionError(
                f"corporate action event {event.event_id} overlaps another split or corporate "
                f"action at {event.timestamp.isoformat()} on {sorted(str(s) for s in overlap)}; "
                "their order is ambiguous"
            )
    _check_security_status(state, event)


def _require_active(
    state: PortfolioState, security: SecurityId, *, claim: ActionId | None = None
) -> None:
    """``security`` must be neither extinguished nor frozen (except by ``claim``)."""
    if security in state.terminated_securities:
        raise TerminatedSecurityError(f"{security} has been extinguished by a terminal action")
    frozen_by = state.restricted_securities.get(security)
    if frozen_by is not None and frozen_by != claim:
        raise RestrictedSecurityError(
            f"{security} is frozen by unresolved terminal claim {frozen_by}; only its "
            "ClaimResolution may change it"
        )


def _check_security_status(state: PortfolioState, event: AccountingEvent) -> None:
    match event:
        case Trade() | StockSplit():
            _require_active(state, event.security_id)
        case DividendEntitlement():
            _require_active(state, event.dividend.security_id)
        case CorporateActionEvent():
            for security in sorted(event.affected_securities):
                _require_active(state, security)
        case ClaimResolution():
            for security in sorted(event.affected_securities):
                _require_active(state, security, claim=event.claim_id)
        case DividendPayment() | ConsiderationSettlement():
            pass  # paying an earlier, fixed obligation needs no live security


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


def _new_action(state: PortfolioState, action: CorporateAction) -> None:
    existing = state.corporate_actions.get(action.action_id)
    if existing is None:
        return
    if existing.action.economic_terms != action.economic_terms:
        raise CorporateActionConflictError(
            f"action {action.action_id} is already recorded with different terms"
        )
    raise DuplicateCorporateActionError(
        f"action {action.action_id} was already applied by event {existing.applied_by}"
    )


def _transform(
    positions: dict[SecurityId, Fraction],
    action: CorporateAction,
    quantity: Fraction,
) -> tuple[dict[SecurityId, Fraction], Fraction]:
    """Apply ``action`` to ``quantity`` eligible shares. Returns the positions and the cash
    credited at the boundary. One implementation serves cash, stock and mixed acquisitions."""
    cash = Fraction(0)
    match action:
        case Acquisition(consideration=terms):
            positions = _with_position(positions, action.security_id, Fraction(0))
            if terms.cash_timing is CashTiming.AT_EFFECTIVE:
                cash = quantity * terms.cash_per_share
            if terms.successor_id is not None:
                received = quantity * terms.shares_per_share
                held = positions.get(terms.successor_id, Fraction(0))
                positions = _with_position(positions, terms.successor_id, held + received)
        case ConfirmedWorthless():
            positions = _with_position(positions, action.security_id, Fraction(0))
        case Spinoff():
            received = quantity * action.child_shares_per_share
            held = positions.get(action.child_id, Fraction(0))
            positions = _with_position(positions, action.child_id, held + received)
        case UnresolvedTerminalOutcome():
            pass  # the holding stays, frozen by the claim
    return positions, cash


def _resolve(state: PortfolioState, event: ClaimResolution) -> None:
    claim = state.corporate_actions.get(event.claim_id)
    if claim is None:
        raise UnknownCorporateActionError(f"resolution {event.event_id}: no claim {event.claim_id}")
    if not isinstance(claim.action, UnresolvedTerminalOutcome):
        raise ClaimResolutionError(f"{event.claim_id} is not an unresolved terminal claim")
    if claim.status is ActionStatus.RESOLVED:
        raise DuplicateCorporateActionError(
            f"claim {event.claim_id} was already resolved by {claim.resolved_by}"
        )
    if event.outcome.security_id != claim.security_id:
        raise ClaimResolutionError(
            f"outcome {event.outcome.action_id} concerns {event.outcome.security_id}, not "
            f"the claimed {claim.security_id}"
        )
    if event.outcome.effective_at <= claim.effective_at:
        raise ClaimResolutionError(
            f"outcome {event.outcome.action_id} does not take effect after claim "
            f"{event.claim_id}; an earlier outcome requires rebuilding the history"
        )


def _settle_consideration(state: PortfolioState, event: ConsiderationSettlement) -> ActionRecord:
    record = state.corporate_actions.get(event.action.action_id)
    if record is None:
        raise UnknownCorporateActionError(
            f"settlement {event.event_id}: no applied action {event.action.action_id}"
        )
    if record.action.economic_terms != event.action.economic_terms:
        raise CorporateActionConflictError(
            f"settlement {event.event_id}: terms differ from action {event.action.action_id}"
        )
    if record.settled_by is not None:
        raise DuplicateCorporateActionError(
            f"consideration of {event.action.action_id} was already settled by {record.settled_by}"
        )
    if event.amount is not None and event.amount != record.cash_amount:
        raise ConsiderationSettlementError(
            f"settlement {event.event_id} of {event.amount} does not equal the receivable "
            f"{record.cash_amount}; partial payments are unsupported"
        )
    return record.settled(event)


def apply_event(state: PortfolioState, event: AccountingEvent) -> PortfolioState:
    """``state`` after ``event``. Raises without side effects if the event is rejected."""
    if not isinstance(state, PortfolioState):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise InvalidAccountingInputError("state must be a PortfolioState")
    _check_admissible(state, event)
    positions = dict(state.positions)
    dividends = dict(state.dividends)
    actions = dict(state.corporate_actions)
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
        case CorporateActionEvent(action=action):
            # Ranked before trades at its timestamp: the holding now is the holding at the
            # boundary. Dividend records are untouched: earned dividends survive.
            quantity = state.quantity(action.security_id)
            positions, credited = _transform(positions, action, quantity)
            cash = state.cash + credited
            actions[action.action_id] = ActionRecord(action, quantity, event.event_id)
        case ClaimResolution(outcome=outcome):
            claim = state.corporate_actions[event.claim_id]  # validated on admission
            # The claim's recorded quantity, which the frozen holding equals; never a new one.
            positions, credited = _transform(positions, outcome, claim.eligible_quantity)
            cash = state.cash + credited
            actions[claim.action_id] = claim.resolved(outcome.action_id)
            actions[outcome.action_id] = ActionRecord(
                outcome, claim.eligible_quantity, event.event_id, resolves=claim.action_id
            )
        case ConsiderationSettlement():
            settled_record = _settle_consideration(state, event)
            actions[event.action.action_id] = settled_record
            cash = state.cash + settled_record.cash_amount  # the fixed receivable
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
        corporate_actions=actions,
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
