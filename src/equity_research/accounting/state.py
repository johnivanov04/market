"""Immutable portfolio state."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction

from equity_research.accounting.errors import InvalidAccountingInputError
from equity_research.accounting.events import EventId, EventRank
from equity_research.accounting.numbers import ExactInput, aware_instant, nonnegative, positive
from equity_research.config import FrozenMap
from equity_research.security import SecurityId


@dataclass(frozen=True, slots=True)
class PortfolioState:
    """Cash, long positions and accounting history at an accounting time.

    Fields:
        cash: USD cash, exact and never negative. There is no borrowing.
        positions: Shares held per ``SecurityId`` (never per ticker), each strictly
            positive. A position that reaches exactly zero is removed, so zero is never
            stored; ``quantity`` returns 0 for absent securities.
        as_of: Timestamp of the last applied event, or the initial time.
        last_rank: Rank of the last event applied at ``as_of``, or ``None`` if none has
            been applied at ``as_of``. Together with ``as_of``, this is the ordering cursor.
        applied_event_ids: Every event ever applied. Used to reject duplicates.
        splits_at_as_of: Securities with a split already applied at exactly ``as_of``.
            A second split of one of them at ``as_of`` is ambiguous and rejected.

    **Initial boundary.** An initial state at ``T0`` holds the capital available *at the
    start of* ``T0``, before any event at ``T0``. Events at ``T0``, of any rank, may be
    applied to it; events before ``T0`` may not (``OutOfOrderEventError``).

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

    def __init__(
        self,
        cash: ExactInput,
        positions: Mapping[SecurityId, ExactInput],
        as_of: datetime,
        last_rank: EventRank | None = None,
        applied_event_ids: frozenset[EventId] = frozenset(),
        splits_at_as_of: frozenset[SecurityId] = frozenset(),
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
        object.__setattr__(self, "cash", nonnegative(cash, name="cash"))
        object.__setattr__(self, "positions", FrozenMap(dict(sorted(checked.items()))))
        object.__setattr__(self, "as_of", aware_instant(as_of, name="as_of"))
        object.__setattr__(self, "last_rank", last_rank)
        object.__setattr__(self, "applied_event_ids", ids)
        object.__setattr__(self, "splits_at_as_of", split_securities)

    @classmethod
    def initial(cls, cash: ExactInput, as_of: datetime) -> "PortfolioState":
        """A cash-only portfolio with explicitly supplied initial capital."""
        return cls(cash=cash, positions={}, as_of=as_of)

    def quantity(self, security: SecurityId) -> Fraction:
        """Shares held, or 0 if the security is not held."""
        return self.positions.get(security, Fraction(0))
