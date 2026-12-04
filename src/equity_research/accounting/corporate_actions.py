"""Normalized mandatory corporate actions and terminal economic outcomes (Phase 1C.3C).

Supported, all supplied already normalized by the caller, on long positions:

* ``Acquisition``: the target's shares are extinguished for cash, stock of a distinct
  successor, or both. Cash is either paid **at the effective boundary** or **deferred**
  (then a receivable until an explicit ``ConsiderationSettlement``). Stock is delivered at
  the boundary; deferred or unresolved stock delivery must be supplied as an
  ``UnresolvedTerminalOutcome`` until its delivery is established.
* ``Spinoff``: shares of a distinct child are distributed per parent share; the parent
  holding is unchanged.
* ``ConfirmedWorthless``: the economic claim is **established** to be extinguished with
  zero recovery. Never inferred from delisting, suspension, bankruptcy filing, missing
  prices or missing vendor records.
* ``UnresolvedTerminalOutcome``: a terminal outcome is established but its consideration
  is not. A held position is kept, frozen (no trades or other actions) and blocks complete
  valuation until a ``ClaimResolution`` applies a supported outcome.

A listing, venue or trading-status change with no established terminal economic event is
**not** an accounting event. The position stays owned and still needs a mark.

**Identity vs. evidence.** ``ActionId`` identifies the normalized economic action and is
distinct from each event's ``EventId``. ``economic_terms`` (kind, identity, securities,
effective time, terms) is what lifecycle checks compare; ``provenance`` is evidence and may
differ between records of one action. Two ``ActionId`` values are two actions to this layer;
cross-source reconciliation is upstream.

**Not supported:** shareholder elections, optional or contingent consideration (CVRs,
earnouts, escrow), proration, tender offers, complex reorganizations, deferred stock
delivery, cash-in-lieu, due bills, partial payments, taxes, cost basis, foreign currencies
and recovery estimates. Fractional shares are kept exactly, never rounded away.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from fractions import Fraction

from equity_research.accounting.errors import InvalidAccountingInputError
from equity_research.accounting.events import (
    EventId,
    EventRank,
    require_event_id,
    require_security_id,
)
from equity_research.accounting.numbers import ExactInput, aware_instant, nonnegative, positive
from equity_research.security import Provenance, SecurityId
from equity_research.security.identity import require_identifier

SUPPORTED_CURRENCY = "USD"


@dataclass(frozen=True, slots=True, order=True)
class ActionId:
    """Stable identity of one normalized corporate action (not of an accounting event)."""

    value: str

    def __post_init__(self) -> None:
        require_identifier(self.value, kind="ActionId")

    def __str__(self) -> str:
        return self.value


class CashTiming(StrEnum):
    AT_EFFECTIVE = "at_effective"
    """The normalized event establishes that the cash is paid at the effective boundary."""
    DEFERRED = "deferred"
    """The cash is owed: a receivable until an explicit ``ConsiderationSettlement``."""


def _require_provenance(value: object) -> None:
    if not isinstance(value, Provenance):
        raise InvalidAccountingInputError("provenance must be a Provenance")


def _require_action_id(value: object) -> None:
    if not isinstance(value, ActionId):
        raise InvalidAccountingInputError("action_id must be an ActionId")


def _common(
    action_id: ActionId, security_id: SecurityId, effective_at: datetime, provenance: Provenance
) -> datetime:
    _require_action_id(action_id)
    require_security_id(security_id)
    _require_provenance(provenance)
    return aware_instant(effective_at, name="effective_at")


@dataclass(frozen=True, slots=True)
class Consideration:
    """Per-old-share consideration: USD cash, shares of a successor, or both. Strictly
    positive in total; a confirmed zero recovery is ``ConfirmedWorthless``, never a zero
    consideration."""

    cash_per_share: Fraction
    cash_timing: CashTiming | None
    successor_id: SecurityId | None
    shares_per_share: Fraction
    currency: str

    def __init__(
        self,
        *,
        cash_per_share: ExactInput = 0,
        cash_timing: CashTiming | None = None,
        successor_id: SecurityId | None = None,
        shares_per_share: ExactInput = 0,
        currency: str = SUPPORTED_CURRENCY,
    ) -> None:
        cash = nonnegative(cash_per_share, name="cash_per_share")
        shares = nonnegative(shares_per_share, name="shares_per_share")
        if cash == 0 and shares == 0:
            raise InvalidAccountingInputError(
                "consideration must be positive; use ConfirmedWorthless for zero recovery"
            )
        if (cash > 0) != (cash_timing is not None):
            raise InvalidAccountingInputError("cash_timing is required exactly when cash is paid")
        if cash_timing is not None and not isinstance(cash_timing, CashTiming):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("cash_timing must be a CashTiming")
        if (shares > 0) != (successor_id is not None):
            raise InvalidAccountingInputError(
                "successor_id is required exactly when shares are delivered"
            )
        if successor_id is not None:
            require_security_id(successor_id)
        if currency != SUPPORTED_CURRENCY:
            raise InvalidAccountingInputError(
                f"only {SUPPORTED_CURRENCY} cash consideration is supported, got {currency!r}"
            )
        object.__setattr__(self, "cash_per_share", cash)
        object.__setattr__(self, "cash_timing", cash_timing)
        object.__setattr__(self, "successor_id", successor_id)
        object.__setattr__(self, "shares_per_share", shares)
        object.__setattr__(self, "currency", currency)


@dataclass(frozen=True, slots=True)
class Acquisition:
    """Mandatory acquisition of ``security_id``: every eligible share is extinguished for
    ``consideration``. Cash, stock and mixed acquisitions share this one representation."""

    action_id: ActionId
    security_id: SecurityId
    effective_at: datetime
    consideration: Consideration
    provenance: Provenance

    def __init__(
        self,
        action_id: ActionId,
        security_id: SecurityId,
        effective_at: datetime,
        consideration: Consideration,
        provenance: Provenance,
    ) -> None:
        at = _common(action_id, security_id, effective_at, provenance)
        if not isinstance(consideration, Consideration):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("consideration must be a Consideration")
        if consideration.successor_id == security_id:
            raise InvalidAccountingInputError("the successor must be a distinct SecurityId")
        object.__setattr__(self, "action_id", action_id)
        object.__setattr__(self, "security_id", security_id)
        object.__setattr__(self, "effective_at", at)
        object.__setattr__(self, "consideration", consideration)
        object.__setattr__(self, "provenance", provenance)

    @property
    def affected_securities(self) -> frozenset[SecurityId]:
        successor = self.consideration.successor_id
        return frozenset({self.security_id} | ({successor} if successor else set()))

    @property
    def economic_terms(self) -> tuple[object, ...]:
        return (
            "acquisition",
            self.action_id,
            self.security_id,
            self.effective_at,
            self.consideration,
        )


@dataclass(frozen=True, slots=True)
class Spinoff:
    """Mandatory distribution of ``child_shares_per_share`` shares of ``child_id`` per share
    of the parent ``security_id``, delivered at ``effective_at``. The parent is kept."""

    action_id: ActionId
    security_id: SecurityId
    child_id: SecurityId
    child_shares_per_share: Fraction
    effective_at: datetime
    provenance: Provenance

    def __init__(
        self,
        action_id: ActionId,
        security_id: SecurityId,
        child_id: SecurityId,
        child_shares_per_share: ExactInput,
        effective_at: datetime,
        provenance: Provenance,
    ) -> None:
        at = _common(action_id, security_id, effective_at, provenance)
        require_security_id(child_id)
        if child_id == security_id:
            raise InvalidAccountingInputError("the child must be a distinct SecurityId")
        object.__setattr__(self, "action_id", action_id)
        object.__setattr__(self, "security_id", security_id)
        object.__setattr__(self, "child_id", child_id)
        object.__setattr__(
            self,
            "child_shares_per_share",
            positive(child_shares_per_share, name="child_shares_per_share"),
        )
        object.__setattr__(self, "effective_at", at)
        object.__setattr__(self, "provenance", provenance)

    @property
    def affected_securities(self) -> frozenset[SecurityId]:
        return frozenset({self.security_id, self.child_id})

    @property
    def economic_terms(self) -> tuple[object, ...]:
        return (
            "spinoff",
            self.action_id,
            self.security_id,
            self.child_id,
            self.child_shares_per_share,
            self.effective_at,
        )


@dataclass(frozen=True, slots=True)
class ConfirmedWorthless:
    """The economic claim on ``security_id`` is established to be extinguished with zero
    recovery at ``effective_at``. Requires explicit normalized evidence of extinguishment."""

    action_id: ActionId
    security_id: SecurityId
    effective_at: datetime
    provenance: Provenance

    def __init__(
        self,
        action_id: ActionId,
        security_id: SecurityId,
        effective_at: datetime,
        provenance: Provenance,
    ) -> None:
        at = _common(action_id, security_id, effective_at, provenance)
        object.__setattr__(self, "action_id", action_id)
        object.__setattr__(self, "security_id", security_id)
        object.__setattr__(self, "effective_at", at)
        object.__setattr__(self, "provenance", provenance)

    @property
    def affected_securities(self) -> frozenset[SecurityId]:
        return frozenset({self.security_id})

    @property
    def economic_terms(self) -> tuple[object, ...]:
        return ("worthless", self.action_id, self.security_id, self.effective_at)


@dataclass(frozen=True, slots=True)
class UnresolvedTerminalOutcome:
    """A terminal economic outcome of ``security_id`` is established at ``effective_at``
    but its consideration is not. The claim is preserved, never valued or written off."""

    action_id: ActionId
    security_id: SecurityId
    effective_at: datetime
    provenance: Provenance

    def __init__(
        self,
        action_id: ActionId,
        security_id: SecurityId,
        effective_at: datetime,
        provenance: Provenance,
    ) -> None:
        at = _common(action_id, security_id, effective_at, provenance)
        object.__setattr__(self, "action_id", action_id)
        object.__setattr__(self, "security_id", security_id)
        object.__setattr__(self, "effective_at", at)
        object.__setattr__(self, "provenance", provenance)

    @property
    def affected_securities(self) -> frozenset[SecurityId]:
        return frozenset({self.security_id})

    @property
    def economic_terms(self) -> tuple[object, ...]:
        return ("unresolved", self.action_id, self.security_id, self.effective_at)


type CorporateAction = Acquisition | Spinoff | ConfirmedWorthless | UnresolvedTerminalOutcome
type TerminalOutcome = Acquisition | ConfirmedWorthless
_ACTION_TYPES = (Acquisition, Spinoff, ConfirmedWorthless, UnresolvedTerminalOutcome)


def is_terminal(action: CorporateAction) -> bool:
    """Whether ``action`` permanently extinguishes its ``security_id``."""
    return isinstance(action, Acquisition | ConfirmedWorthless)


def _require_action(value: object) -> None:
    if not isinstance(value, _ACTION_TYPES):
        raise InvalidAccountingInputError(f"unsupported corporate action {type(value).__name__}")


# -- accounting events ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CorporateActionEvent:
    """Accounting event: ``action`` takes economic effect at ``action.effective_at``.

    The eligible quantity is the holding when applied, i.e. immediately before
    discretionary trades at the boundary (see the ranks in ``accounting.events``)."""

    event_id: EventId
    action: CorporateAction

    def __init__(self, event_id: EventId, action: CorporateAction) -> None:
        require_event_id(event_id)
        _require_action(action)
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "action", action)

    @property
    def timestamp(self) -> datetime:
        return self.action.effective_at

    @property
    def rank(self) -> EventRank:
        return EventRank.CORPORATE_ACTION

    @property
    def affected_securities(self) -> frozenset[SecurityId]:
        return self.action.affected_securities


@dataclass(frozen=True, slots=True)
class ConsiderationSettlement:
    """Accounting event: explicitly supplied, actual payment of an acquisition's
    **deferred** cash consideration. Supply it only with evidence that the cash was paid;
    an expected payment date is not such evidence.

    ``action`` must match the recorded acquisition's ``economic_terms`` (provenance may
    differ). ``provenance`` is the settlement evidence. ``amount``, optional, is the
    portfolio's total actual cash receipt and must equal the receivable; the credited
    amount is always the recorded receivable."""

    event_id: EventId
    action: Acquisition
    settled_at: datetime
    provenance: Provenance
    amount: Fraction | None

    def __init__(
        self,
        event_id: EventId,
        action: Acquisition,
        settled_at: datetime,
        provenance: Provenance,
        amount: ExactInput | None = None,
    ) -> None:
        require_event_id(event_id)
        if not isinstance(action, Acquisition):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("only acquisitions have cash consideration")
        if action.consideration.cash_timing is not CashTiming.DEFERRED:
            raise InvalidAccountingInputError(
                f"{action.action_id} has no deferred cash consideration to settle"
            )
        _require_provenance(provenance)
        at = aware_instant(settled_at, name="settled_at")
        if at <= action.effective_at:
            raise InvalidAccountingInputError(
                f"settlement of {action.action_id} must be strictly after its effective time"
            )
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "settled_at", at)
        object.__setattr__(self, "provenance", provenance)
        object.__setattr__(
            self, "amount", None if amount is None else nonnegative(amount, name="amount")
        )

    @property
    def timestamp(self) -> datetime:
        return self.settled_at

    @property
    def rank(self) -> EventRank:
        return EventRank.CONSIDERATION_SETTLEMENT


@dataclass(frozen=True, slots=True)
class ClaimResolution:
    """Accounting event: a **later** supported economic outcome resolves the unresolved
    claim ``claim_id``. The outcome applies to the claim's recorded quantity.

    The outcome must take effect strictly after the claim. Evidence that arrives late
    about an outcome that occurred **earlier** is not a later resolution: the accounting
    sequence must be rebuilt from the corrected economic events (not implemented)."""

    event_id: EventId
    claim_id: ActionId
    outcome: TerminalOutcome

    def __init__(self, event_id: EventId, claim_id: ActionId, outcome: TerminalOutcome) -> None:
        require_event_id(event_id)
        _require_action_id(claim_id)
        if not isinstance(outcome, Acquisition | ConfirmedWorthless):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError(
                "a claim resolves only to an Acquisition or ConfirmedWorthless outcome"
            )
        if outcome.action_id == claim_id:
            raise InvalidAccountingInputError("the outcome needs its own ActionId")
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "claim_id", claim_id)
        object.__setattr__(self, "outcome", outcome)

    @property
    def timestamp(self) -> datetime:
        return self.outcome.effective_at

    @property
    def rank(self) -> EventRank:
        return EventRank.CORPORATE_ACTION

    @property
    def affected_securities(self) -> frozenset[SecurityId]:
        return self.outcome.affected_securities


# -- lifecycle records ---------------------------------------------------------------------


class ActionStatus(StrEnum):
    COMPLETED = "completed"
    """Fully applied; nothing further is owed or pending."""
    CONSIDERATION_PENDING = "consideration_pending"
    """Deferred cash consideration not yet settled (a receivable if positive)."""
    CONSIDERATION_SETTLED = "consideration_settled"
    UNRESOLVED = "unresolved"
    """An unresolved terminal claim: the holding is frozen and blocks complete valuation."""
    RESOLVED = "resolved"


@dataclass(frozen=True, slots=True)
class ActionRecord:
    """The portfolio's immutable lifecycle record of one applied corporate action.

    ``eligible_quantity`` is the holding of ``action.security_id`` captured at the
    boundary (for a resolution outcome: the claim's recorded quantity). ``cash_amount``
    and ``share_amount`` (successor or child shares) are derived from it exactly and never
    recomputed. Settlement and resolution mark the record; it is never deleted.

    Construction checks structural consistency only; it does not prove that the action
    happened.
    """

    action: CorporateAction
    eligible_quantity: Fraction
    applied_by: EventId
    cash_amount: Fraction
    share_amount: Fraction
    resolves: ActionId | None
    resolved_by: ActionId | None
    settled_by: EventId | None
    settled_at: datetime | None
    settlement_provenance: Provenance | None

    def __init__(
        self,
        action: CorporateAction,
        eligible_quantity: ExactInput,
        applied_by: EventId,
        *,
        resolves: ActionId | None = None,
        resolved_by: ActionId | None = None,
        settled_by: EventId | None = None,
        settled_at: datetime | None = None,
        settlement_provenance: Provenance | None = None,
    ) -> None:
        _require_action(action)
        require_event_id(applied_by)
        quantity = nonnegative(eligible_quantity, name="eligible_quantity")
        if resolves is not None:
            _require_action_id(resolves)
            if not is_terminal(action):
                raise InvalidAccountingInputError("only a terminal outcome resolves a claim")
        if resolved_by is not None:
            _require_action_id(resolved_by)
            if not isinstance(action, UnresolvedTerminalOutcome):
                raise InvalidAccountingInputError("only an unresolved claim can be resolved")
        settlement = (settled_by, settled_at, settlement_provenance)
        if any(v is None for v in settlement) and any(v is not None for v in settlement):
            raise InvalidAccountingInputError(
                "settled_by, settled_at and settlement_provenance must be given together"
            )
        at: datetime | None = None
        if settled_by is not None and settled_at is not None:
            if not (
                isinstance(action, Acquisition)
                and action.consideration.cash_timing is CashTiming.DEFERRED
            ):
                raise InvalidAccountingInputError("only deferred cash consideration is settled")
            require_event_id(settled_by)
            _require_provenance(settlement_provenance)
            at = aware_instant(settled_at, name="settled_at")
            if at <= action.effective_at:
                raise InvalidAccountingInputError("settled_at must be after effective_at")
        cash, shares = Fraction(0), Fraction(0)
        if isinstance(action, Acquisition):
            cash = quantity * action.consideration.cash_per_share
            shares = quantity * action.consideration.shares_per_share
        elif isinstance(action, Spinoff):
            shares = quantity * action.child_shares_per_share
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "eligible_quantity", quantity)
        object.__setattr__(self, "applied_by", applied_by)
        object.__setattr__(self, "cash_amount", cash)
        object.__setattr__(self, "share_amount", shares)
        object.__setattr__(self, "resolves", resolves)
        object.__setattr__(self, "resolved_by", resolved_by)
        object.__setattr__(self, "settled_by", settled_by)
        object.__setattr__(self, "settled_at", at)
        object.__setattr__(self, "settlement_provenance", settlement_provenance)

    @property
    def action_id(self) -> ActionId:
        return self.action.action_id

    @property
    def security_id(self) -> SecurityId:
        return self.action.security_id

    @property
    def effective_at(self) -> datetime:
        return self.action.effective_at

    @property
    def provenance(self) -> Provenance:
        return self.action.provenance

    @property
    def is_terminal(self) -> bool:
        return is_terminal(self.action)

    @property
    def has_deferred_cash(self) -> bool:
        return (
            isinstance(self.action, Acquisition)
            and self.action.consideration.cash_timing is CashTiming.DEFERRED
        )

    @property
    def cash_at_effective(self) -> Fraction:
        """Cash credited at the effective boundary."""
        return Fraction(0) if self.has_deferred_cash else self.cash_amount

    @property
    def outstanding(self) -> Fraction:
        """Deferred cash consideration still owed: a receivable, never spendable cash."""
        return (
            self.cash_amount if self.has_deferred_cash and self.settled_by is None else Fraction(0)
        )

    @property
    def status(self) -> ActionStatus:
        if isinstance(self.action, UnresolvedTerminalOutcome):
            return ActionStatus.UNRESOLVED if self.resolved_by is None else ActionStatus.RESOLVED
        if self.has_deferred_cash:
            if self.settled_by is None:
                return ActionStatus.CONSIDERATION_PENDING
            return ActionStatus.CONSIDERATION_SETTLED
        return ActionStatus.COMPLETED

    def settled(self, settlement: ConsiderationSettlement) -> "ActionRecord":
        return ActionRecord(
            self.action,
            self.eligible_quantity,
            self.applied_by,
            resolves=self.resolves,
            settled_by=settlement.event_id,
            settled_at=settlement.settled_at,
            settlement_provenance=settlement.provenance,
        )

    def resolved(self, outcome: ActionId) -> "ActionRecord":
        return ActionRecord(
            self.action, self.eligible_quantity, self.applied_by, resolved_by=outcome
        )
