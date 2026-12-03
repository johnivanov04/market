"""Immutable portfolio state."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from equity_research.accounting.dividends import DividendId, DividendRecord, DividendStatus
from equity_research.accounting.errors import InvalidAccountingInputError
from equity_research.accounting.events import EventId, EventRank
from equity_research.accounting.numbers import ExactInput, aware_instant, nonnegative, positive
from equity_research.config import FrozenMap
from equity_research.security import SecurityId


def _check_record_against_history(
    record: DividendRecord,
    as_of: datetime,
    last_rank: EventRank | None,
    applied: frozenset[EventId],
    splits_at_as_of: frozenset[SecurityId],
) -> None:
    """A dividend record must be structurally consistent with the state's history: no
    lifecycle step after ``as_of``, its event IDs among the applied events, and a cursor
    that has reached any step taken exactly at ``as_of``. This is consistency, not proof
    that the events happened."""
    steps = [(record.entitled_at, record.entitled_by, EventRank.DIVIDEND_ENTITLEMENT)]
    if record.paid_at is not None and record.paid_by is not None:
        steps.append((record.paid_at, record.paid_by, EventRank.DIVIDEND_PAYMENT))
    for when, event_id, rank in steps:
        if when > as_of:
            raise InvalidAccountingInputError(
                f"dividend {record.dividend_id}: {rank.name} at {when.isoformat()} is after "
                f"the state's accounting time {as_of.isoformat()}"
            )
        if event_id not in applied:
            raise InvalidAccountingInputError(
                f"dividend {record.dividend_id}: event {event_id} is not an applied event"
            )
        if when == as_of and (last_rank is None or last_rank < rank):
            raise InvalidAccountingInputError(
                f"dividend {record.dividend_id}: {rank.name} at as_of requires last_rank "
                f">= {rank.name}"
            )
    if record.entitled_at == as_of and record.security_id in splits_at_as_of:
        raise InvalidAccountingInputError(
            f"dividend {record.dividend_id}: split and entitlement of {record.security_id} "
            "at one timestamp are ambiguous"
        )


@dataclass(frozen=True, slots=True)
class PortfolioState:
    """Cash, long positions, dividend records and accounting history at an accounting time.

    Fields:
        cash: Spendable USD cash, exact and never negative. There is no borrowing.
            Outstanding dividend receivables are **not** cash and cannot fund purchases.
        positions: Shares held per ``SecurityId`` (never per ticker), each strictly
            positive. A position that reaches exactly zero is removed, so zero is never
            stored; ``quantity`` returns 0 for absent securities.
        as_of: Timestamp of the last applied event, or the initial time.
        last_rank: Rank of the last event applied at ``as_of``, or ``None`` if none has
            been applied at ``as_of``. Together with ``as_of``, this is the ordering cursor.
        applied_event_ids: Every event ever applied. Used to reject duplicates.
        splits_at_as_of: Securities with a split already applied at exactly ``as_of``.
            A second split of one of them, or a dividend entitlement of one of them, at
            ``as_of`` is ambiguous and rejected.
        dividends: Every processed dividend by ``DividendId``: outstanding, processed
            with no entitlement, or settled. Records are never deleted, so a dividend's
            lifecycle position is always known. ``receivables`` derives the outstanding
            ones.

    **Initial boundary.** An initial state at ``T0`` holds the capital available *at the
    start of* ``T0``, before any event at ``T0``. Events at ``T0``, of any rank, may be
    applied to it; events before ``T0`` may not (``OutOfOrderEventError``).

    **Direct construction** (e.g. a test fixture, or a future restored portfolio) is
    checked for structural consistency: positive positions, non-negative cash, dividend
    records keyed by their own ``DividendId``, no lifecycle step after ``as_of``, record
    event IDs among ``applied_event_ids``, and a cursor consistent with steps at
    ``as_of``. It cannot prove that the recorded history actually happened. A new cash
    portfolio (``initial``) is not equivalent to restoring an existing one with positions
    and receivables.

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

    def __init__(
        self,
        cash: ExactInput,
        positions: Mapping[SecurityId, ExactInput],
        as_of: datetime,
        last_rank: EventRank | None = None,
        applied_event_ids: frozenset[EventId] = frozenset(),
        splits_at_as_of: frozenset[SecurityId] = frozenset(),
        dividends: Mapping[DividendId, DividendRecord] | None = None,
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
        records: dict[DividendId, DividendRecord] = {}
        for dividend_id, record in dict(dividends or {}).items():
            if not isinstance(record, DividendRecord):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise InvalidAccountingInputError("dividends must map to DividendRecord")
            if dividend_id != record.dividend_id:
                raise InvalidAccountingInputError(
                    f"dividend record {record.dividend_id} stored under {dividend_id!r}"
                )
            records[dividend_id] = record
        accounting_time = aware_instant(as_of, name="as_of")
        for record in records.values():
            _check_record_against_history(record, accounting_time, last_rank, ids, split_securities)
        object.__setattr__(self, "cash", nonnegative(cash, name="cash"))
        object.__setattr__(self, "positions", FrozenMap(dict(sorted(checked.items()))))
        object.__setattr__(self, "as_of", accounting_time)
        object.__setattr__(self, "last_rank", last_rank)
        object.__setattr__(self, "applied_event_ids", ids)
        object.__setattr__(self, "splits_at_as_of", split_securities)
        object.__setattr__(self, "dividends", FrozenMap(dict(sorted(records.items()))))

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
        """Sum of outstanding receivables. Part of NAV, never of spendable cash."""
        return sum((r.outstanding for r in self.receivables), Fraction(0))
