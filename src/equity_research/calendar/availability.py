"""Causal information-availability checks.

An observation may inform a decision only if it was available by the decision timestamp.
Eligibility depends on how its ``known_at`` is known:

    ACTUAL               eligible iff  known_at <= decision_timestamp
    CONSERVATIVE_BOUND   eligible iff  known_at <  decision_timestamp
    ESTIMATED            never eligible (kept for diagnostics only)
    missing (None)       never eligible

``known_at`` is the earliest time the fact was available to the intended data consumer
(``docs/data_contract.md``). It is distinct from ``observed_at``, the time the fact *refers
to*: a session's close, or a fiscal period's end. An observation dated before a decision
but published after it is not available for that decision.

**Why ESTIMATED is never eligible.** An estimate can fall before the decision while the
actual publication falls after it. Admitting it would leak future information. Only a
*bound* that is documented never to be earlier than actual availability can stand in for
an actual timestamp.

**What the types cannot prove.** ``AvailabilityBasis`` records a caller's *claim*. Nothing
here can verify that a timestamp labelled ``ACTUAL`` really is the consumer-side
availability time, or that a ``CONSERVATIVE_BOUND`` is supported by evidence. That
responsibility belongs to the ingestion and provenance layer that creates ``KnownAt``
values. This module implements no vendor-specific timestamp inference.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from equity_research.calendar.errors import InformationUnavailableError, TimingViolationError
from equity_research.calendar.instants import utc_instant


class AvailabilityBasis(StrEnum):
    ACTUAL = "actual"
    """The recorded time the fact actually became available to the intended data consumer,
    for example a receipt or publication timestamp. Not an observation date, and not an
    assumed or scheduled publication time."""

    CONSERVATIVE_BOUND = "conservative_bound"
    """A documented, defensible *latest* time by which the fact was available: an upper
    bound on actual availability, never earlier than it. Eligible only strictly before the
    decision."""

    ESTIMATED = "estimated"
    """A best guess with no guarantee of being an upper bound. Never eligible for research
    decisions; may be retained for diagnostics."""


@dataclass(frozen=True, slots=True)
class KnownAt:
    """When a fact became available, and how that time is known.

    ``observed_at`` (optional) is the time the fact describes. It is never used to decide
    availability, but it must not be later than ``timestamp``.
    """

    timestamp: datetime
    basis: AvailabilityBasis
    observed_at: datetime | None = None

    def __post_init__(self) -> None:
        timestamp = utc_instant(self.timestamp, name="known_at")
        if not isinstance(self.basis, AvailabilityBasis):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"basis must be an AvailabilityBasis, got {type(self.basis).__name__}")
        object.__setattr__(self, "timestamp", timestamp)
        if self.observed_at is not None:
            observed = utc_instant(self.observed_at, name="observed_at")
            if observed > timestamp:
                raise TimingViolationError(
                    f"observed_at {observed.isoformat()} is after known_at "
                    f"{timestamp.isoformat()}; a fact cannot be known before it occurs"
                )
            object.__setattr__(self, "observed_at", observed)


def is_available(known_at: KnownAt | None, decision_timestamp: datetime) -> bool:
    """True if information with ``known_at`` may be used at ``decision_timestamp``.

    Missing availability (``None``) and ``ESTIMATED`` availability are never eligible.
    """
    decision = utc_instant(decision_timestamp, name="decision_timestamp")
    if known_at is None:
        return False
    if not isinstance(known_at, KnownAt):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise TypeError(f"known_at must be KnownAt or None, got {type(known_at).__name__}")
    match known_at.basis:
        case AvailabilityBasis.ACTUAL:
            return known_at.timestamp <= decision
        case AvailabilityBasis.CONSERVATIVE_BOUND:
            return known_at.timestamp < decision
        case AvailabilityBasis.ESTIMATED:
            return False


def require_available(known_at: KnownAt | None, decision_timestamp: datetime) -> None:
    """Raise ``InformationUnavailableError`` unless ``is_available`` holds."""
    if not is_available(known_at, decision_timestamp):
        raise InformationUnavailableError(
            f"information known_at={known_at!r} is not eligible at decision "
            f"{utc_instant(decision_timestamp, name='decision_timestamp').isoformat()}"
        )
