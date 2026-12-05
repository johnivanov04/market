"""Immutable portfolio state."""

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from equity_research.accounting.corporate_actions import (
    ActionId,
    ActionRecord,
    ActionStatus,
    UnresolvedTerminalOutcome,
)
from equity_research.accounting.dividends import DividendId, DividendRecord, DividendStatus
from equity_research.accounting.errors import InvalidAccountingInputError
from equity_research.accounting.events import EventId, EventRank
from equity_research.accounting.numbers import ExactInput, aware_instant, nonnegative, positive
from equity_research.config import FrozenMap
from equity_research.security import SecurityId


def _check_step(
    what: str,
    when: datetime,
    event_id: EventId,
    rank: EventRank,
    as_of: datetime,
    last_rank: EventRank | None,
    applied: frozenset[EventId],
) -> None:
    """One lifecycle step must lie within the state's history: not after ``as_of``, its
    event among the applied events, and reached by the cursor if taken exactly at
    ``as_of``."""
    if when > as_of:
        raise InvalidAccountingInputError(
            f"{what}: {rank.name} at {when.isoformat()} is after the state's accounting "
            f"time {as_of.isoformat()}"
        )
    if event_id not in applied:
        raise InvalidAccountingInputError(f"{what}: event {event_id} is not an applied event")
    if when == as_of and (last_rank is None or last_rank < rank):
        raise InvalidAccountingInputError(
            f"{what}: {rank.name} at as_of requires last_rank >= {rank.name}"
        )


def _check_history(
    positions: Mapping[SecurityId, Fraction],
    as_of: datetime,
    last_rank: EventRank | None,
    applied: frozenset[EventId],
    splits_at_as_of: frozenset[SecurityId],
    dividends: Mapping[DividendId, DividendRecord],
    actions: Mapping[ActionId, ActionRecord],
) -> None:
    """Structural consistency of lifecycle records with the state's own history and
    holdings. This is consistency, not proof that the events happened."""
    lifecycle_ids: list[EventId] = []
    for record in dividends.values():
        what = f"dividend {record.dividend_id}"
        _check_step(
            what,
            record.entitled_at,
            record.entitled_by,
            EventRank.DIVIDEND_ENTITLEMENT,
            as_of,
            last_rank,
            applied,
        )
        lifecycle_ids.append(record.entitled_by)
        if record.paid_at is not None and record.paid_by is not None:
            _check_step(
                what,
                record.paid_at,
                record.paid_by,
                EventRank.DIVIDEND_PAYMENT,
                as_of,
                last_rank,
                applied,
            )
            lifecycle_ids.append(record.paid_by)
    for record in actions.values():
        what = f"corporate action {record.action_id}"
        _check_step(
            what,
            record.effective_at,
            record.applied_by,
            EventRank.CORPORATE_ACTION,
            as_of,
            last_rank,
            applied,
        )
        lifecycle_ids.append(record.applied_by)
        if record.settled_at is not None and record.settled_by is not None:
            _check_step(
                what,
                record.settled_at,
                record.settled_by,
                EventRank.CONSIDERATION_SETTLEMENT,
                as_of,
                last_rank,
                applied,
            )
            lifecycle_ids.append(record.settled_by)
    reused = sorted(str(i) for i, n in Counter(lifecycle_ids).items() if n > 1)
    if reused:
        raise InvalidAccountingInputError(f"event IDs used for several lifecycle steps: {reused}")
    _check_same_time_overlaps(as_of, splits_at_as_of, dividends, actions)
    _check_terminal_consistency(positions, actions)
    _check_lifecycle_windows(dividends, actions)


def _check_same_time_overlaps(
    as_of: datetime,
    splits_at_as_of: frozenset[SecurityId],
    dividends: Mapping[DividendId, DividendRecord],
    actions: Mapping[ActionId, ActionRecord],
) -> None:
    """At **every** recorded timestamp, corporate actions may not overlap each other or a
    dividend entitlement of an affected security (the ledger's fail-closed rule). Splits
    are not recorded, so split overlaps are checkable only at ``as_of``. Several dividend
    entitlements of one security at one timestamp remain valid."""
    transformed: dict[datetime, Counter[SecurityId]] = {}
    for record in actions.values():
        transformed.setdefault(record.effective_at, Counter()).update(
            record.action.affected_securities
        )
    overlapping = {s for counts in transformed.values() for s, n in counts.items() if n > 1}
    overlapping |= set(transformed.get(as_of, Counter())) & splits_at_as_of
    overlapping |= {
        r.security_id
        for r in dividends.values()
        if r.security_id in transformed.get(r.entitled_at, Counter())
        or (r.entitled_at == as_of and r.security_id in splits_at_as_of)
    }
    if overlapping:
        raise InvalidAccountingInputError(
            f"ambiguous same-timestamp actions on {sorted(str(s) for s in overlapping)}"
        )


def _check_lifecycle_windows(
    dividends: Mapping[DividendId, DividendRecord], actions: Mapping[ActionId, ActionRecord]
) -> None:
    """No recorded action or dividend entitlement may involve a security **after** its
    extinguishment, or **while** it was frozen by an unresolved claim (other than that
    claim's own resolution outcome). Dividend payments and consideration settlements of
    earlier obligations are not restricted."""
    windows: list[tuple[SecurityId, datetime, datetime | None, ActionId, ActionId | None]] = []
    for record in actions.values():
        if record.is_terminal:
            windows.append((record.security_id, record.effective_at, None, record.action_id, None))
        elif record.status in (ActionStatus.UNRESOLVED, ActionStatus.RESOLVED):
            outcome = actions.get(record.resolved_by) if record.resolved_by else None
            end = outcome.effective_at if outcome is not None else None
            windows.append(
                (record.security_id, record.effective_at, end, record.action_id, record.resolved_by)
            )
    for security, start, end, owner, outcome_id in windows:

        def inside(when: datetime, start: datetime = start, end: datetime | None = end) -> bool:
            return when > start and (end is None or when < end)

        for record in actions.values():
            if record.action_id in (owner, outcome_id):
                continue
            if security in record.action.affected_securities and inside(record.effective_at):
                raise InvalidAccountingInputError(
                    f"corporate action {record.action_id} involves {security} after its "
                    f"extinguishment or while frozen by {owner}"
                )
        for dividend in dividends.values():
            if dividend.security_id == security and inside(dividend.entitled_at):
                raise InvalidAccountingInputError(
                    f"dividend {dividend.dividend_id} is entitled on {security} after its "
                    f"extinguishment or while frozen by {owner}"
                )


def _check_terminal_consistency(
    positions: Mapping[SecurityId, Fraction], actions: Mapping[ActionId, ActionRecord]
) -> None:
    terminal = Counter(r.security_id for r in actions.values() if r.is_terminal)
    if any(n > 1 for n in terminal.values()):
        raise InvalidAccountingInputError("a security can be extinguished only once")
    if live := sorted(str(s) for s in terminal if s in positions):
        raise InvalidAccountingInputError(f"positions held in extinguished securities: {live}")
    unresolved = [r for r in actions.values() if r.status is ActionStatus.UNRESOLVED]
    for claim in unresolved:
        if claim.security_id in terminal:
            raise InvalidAccountingInputError(
                f"claim {claim.action_id} is unresolved but its security is extinguished"
            )
        if positions.get(claim.security_id, Fraction(0)) != claim.eligible_quantity:
            raise InvalidAccountingInputError(
                f"claim {claim.action_id}: the frozen holding must equal the claimed quantity"
            )
    if len({c.security_id for c in unresolved}) != len(unresolved):
        raise InvalidAccountingInputError("a security can have only one unresolved claim")
    for record in actions.values():
        if record.resolved_by is not None:
            outcome = actions.get(record.resolved_by)
            if outcome is None or outcome.resolves != record.action_id:
                raise InvalidAccountingInputError(
                    f"claim {record.action_id} is resolved by an unrecorded outcome"
                )
        if record.resolves is not None:
            claim = actions.get(record.resolves)
            if (
                claim is None
                or claim.resolved_by != record.action_id
                or claim.security_id != record.security_id
                or claim.eligible_quantity != record.eligible_quantity
                or record.effective_at <= claim.effective_at
            ):
                raise InvalidAccountingInputError(
                    f"outcome {record.action_id} does not match the claim it resolves"
                )


@dataclass(frozen=True, slots=True)
class PortfolioState:
    """Cash, long positions, lifecycle records and accounting history at an accounting time.

    Fields:
        cash: Spendable USD cash, exact and never negative. There is no borrowing.
            Outstanding dividend and consideration receivables are **not** cash and cannot
            fund purchases.
        positions: Shares held per ``SecurityId`` (never per ticker), each strictly
            positive. A position that reaches exactly zero is removed, so zero is never
            stored; ``quantity`` returns 0 for absent securities. A position frozen by an
            unresolved terminal claim stays here, restricted (``restricted_securities``).
        as_of: Timestamp of the last applied event, or the initial time.
        last_rank: Rank of the last event applied at ``as_of``, or ``None`` if none has
            been applied at ``as_of``. Together with ``as_of``, this is the ordering cursor.
        applied_event_ids: Every event ever applied. Used to reject duplicates.
        splits_at_as_of: Securities with a split already applied at exactly ``as_of``.
        dividends: Every processed dividend by ``DividendId`` (see ``accounting.dividends``).
        corporate_actions: Every applied corporate action by ``ActionId`` (see
            ``accounting.corporate_actions``). Records are never deleted.

    Splits, corporate actions and dividend entitlements already applied at ``as_of``
    (``splits_at_as_of`` and ``transformed_at_as_of``) make a further overlapping one at
    ``as_of`` ambiguous, so it is rejected.

    **Initial boundary.** An initial state at ``T0`` holds the capital available *at the
    start of* ``T0``, before any event at ``T0``. Events at ``T0``, of any rank, may be
    applied to it; events before ``T0`` may not (``OutOfOrderEventError``).

    **Direct construction** (e.g. a test fixture, or a future restored portfolio) is
    checked for structural consistency: positive positions, non-negative cash, records
    keyed by their own identities, no lifecycle step after ``as_of``, record event IDs among
    ``applied_event_ids`` and each used for one lifecycle step only, a cursor consistent
    with steps at ``as_of``, no overlapping same-timestamp actions at any recorded
    timestamp, no recorded action or entitlement involving a security after its
    extinguishment or while frozen, no position in an extinguished security, frozen
    holdings equal to their claims, and coherent claim/resolution links. It cannot prove
    that the recorded history actually happened, nor check what is not recorded (past
    holdings, past splits, past trades).
    A new cash portfolio (``initial``) is not equivalent to restoring an existing one.

    Create one with ``PortfolioState.initial(cash, as_of)``. Afterwards, the only way to
    change cash or positions is to apply events (``equity_research.accounting.ledger``).
    There are no deposits or withdrawals.
    """

    cash: Fraction
    positions: FrozenMap[SecurityId, Fraction]
    as_of: datetime
    last_rank: EventRank | None
    applied_event_ids: frozenset[EventId]
    splits_at_as_of: frozenset[SecurityId]
    dividends: FrozenMap[DividendId, DividendRecord]
    corporate_actions: FrozenMap[ActionId, ActionRecord]

    def __init__(
        self,
        cash: ExactInput,
        positions: Mapping[SecurityId, ExactInput],
        as_of: datetime,
        last_rank: EventRank | None = None,
        applied_event_ids: frozenset[EventId] = frozenset(),
        splits_at_as_of: frozenset[SecurityId] = frozenset(),
        dividends: Mapping[DividendId, DividendRecord] | None = None,
        corporate_actions: Mapping[ActionId, ActionRecord] | None = None,
    ) -> None:
        checked: dict[SecurityId, Fraction] = {}
        for security, quantity in dict(positions).items():
            if not isinstance(security, SecurityId):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise InvalidAccountingInputError(
                    f"positions must be keyed by SecurityId, got {type(security).__name__}"
                )
            checked[security] = positive(quantity, name=f"position {security}")
        if last_rank is not None and not isinstance(last_rank, EventRank):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("last_rank must be an EventRank or None")
        ids = frozenset(applied_event_ids)
        if not all(isinstance(i, EventId) for i in ids):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("applied_event_ids must contain EventId")
        split_securities = frozenset(splits_at_as_of)
        if not all(isinstance(s, SecurityId) for s in split_securities):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("splits_at_as_of must contain SecurityId")
        if split_securities and last_rank is None:
            raise InvalidAccountingInputError("splits_at_as_of requires an applied event")
        dividend_records: dict[DividendId, DividendRecord] = {}
        for dividend_id, record in dict(dividends or {}).items():
            if not isinstance(record, DividendRecord):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise InvalidAccountingInputError("dividends must map to DividendRecord")
            if dividend_id != record.dividend_id:
                raise InvalidAccountingInputError(
                    f"dividend record {record.dividend_id} stored under {dividend_id!r}"
                )
            dividend_records[dividend_id] = record
        action_records: dict[ActionId, ActionRecord] = {}
        for action_id, action_record in dict(corporate_actions or {}).items():
            if not isinstance(action_record, ActionRecord):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise InvalidAccountingInputError("corporate_actions must map to ActionRecord")
            if action_id != action_record.action_id:
                raise InvalidAccountingInputError(
                    f"action record {action_record.action_id} stored under {action_id!r}"
                )
            action_records[action_id] = action_record
        accounting_time = aware_instant(as_of, name="as_of")
        _check_history(
            checked,
            accounting_time,
            last_rank,
            ids,
            split_securities,
            dividend_records,
            action_records,
        )
        object.__setattr__(self, "cash", nonnegative(cash, name="cash"))
        object.__setattr__(self, "positions", FrozenMap(dict(sorted(checked.items()))))
        object.__setattr__(self, "as_of", accounting_time)
        object.__setattr__(self, "last_rank", last_rank)
        object.__setattr__(self, "applied_event_ids", ids)
        object.__setattr__(self, "splits_at_as_of", split_securities)
        object.__setattr__(self, "dividends", FrozenMap(dict(sorted(dividend_records.items()))))
        object.__setattr__(
            self, "corporate_actions", FrozenMap(dict(sorted(action_records.items())))
        )

    @classmethod
    def initial(cls, cash: ExactInput, as_of: datetime) -> "PortfolioState":
        """A cash-only portfolio with explicitly supplied initial capital."""
        return cls(cash=cash, positions={}, as_of=as_of)

    def quantity(self, security: SecurityId) -> Fraction:
        """Shares held, or 0 if the security is not held."""
        return self.positions.get(security, Fraction(0))

    @property
    def receivables(self) -> tuple[DividendRecord, ...]:
        """Outstanding dividend receivables (positive, unpaid), in ``DividendId`` order.
        Each is a distinct record; receivables of one security are never merged."""
        return tuple(r for r in self.dividends.values() if r.status is DividendStatus.OUTSTANDING)

    @property
    def receivables_total(self) -> Fraction:
        """Sum of outstanding dividend receivables. Part of NAV, never of spendable cash."""
        return sum((r.outstanding for r in self.receivables), Fraction(0))

    @property
    def consideration_receivables(self) -> tuple[ActionRecord, ...]:
        """Acquisitions with positive deferred cash consideration not yet settled."""
        return tuple(r for r in self.corporate_actions.values() if r.outstanding > 0)

    @property
    def consideration_receivables_total(self) -> Fraction:
        """Sum of outstanding cash consideration. Part of NAV, never of spendable cash."""
        return sum((r.outstanding for r in self.consideration_receivables), Fraction(0))

    @property
    def terminated_securities(self) -> frozenset[SecurityId]:
        """Securities permanently extinguished by an acquisition or confirmed worthlessness."""
        return frozenset(r.security_id for r in self.corporate_actions.values() if r.is_terminal)

    @property
    def restricted_securities(self) -> Mapping[SecurityId, ActionId]:
        """Securities frozen by an unresolved terminal claim, with that claim's ``ActionId``.
        A potentially reversible restriction, unlike extinguishment."""
        return {
            r.security_id: r.action_id
            for r in self.corporate_actions.values()
            if r.status is ActionStatus.UNRESOLVED
        }

    @property
    def unresolved_claims(self) -> tuple[ActionRecord, ...]:
        """Unresolved terminal claims on a held quantity: they block a complete NAV."""
        return tuple(
            r
            for r in self.corporate_actions.values()
            if isinstance(r.action, UnresolvedTerminalOutcome)
            and r.status is ActionStatus.UNRESOLVED
            and r.eligible_quantity > 0
        )

    @property
    def transformed_at_as_of(self) -> frozenset[SecurityId]:
        """Securities affected (as source, successor or child) by a corporate action
        applied at exactly ``as_of``."""
        return frozenset(
            s
            for r in self.corporate_actions.values()
            if r.effective_at == self.as_of
            for s in r.action.affected_securities
        )
