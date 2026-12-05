"""Explicit point-in-time query results.

A query never returns a bare value. It returns exactly one of:

* ``Resolved``: every current assertion covering the date agrees on one value. All of
  their provenance is kept in ``support``.
* ``NoEligibleInformation``: nothing available at the decision covers the date.
* ``Conflict``: current assertions covering the date disagree. All candidates and their
  support are kept, ordered deterministically by value. Nothing is chosen.

Identity resolution (identifier to security) adds ``AmbiguousIdentity``: the identifier
maps to several securities, or the security it maps to has several identifiers in the
same namespace on that date.
"""

from dataclasses import dataclass

from equity_research.security.errors import (
    ConflictingAssertionsError,
    NoEligibleInformationError,
    UnresolvedIdentityError,
)
from equity_research.security.identity import SecurityId
from equity_research.security.records import Assertion


@dataclass(frozen=True, slots=True)
class Resolved[V]:
    value: V
    support: tuple[Assertion, ...]


@dataclass(frozen=True, slots=True)
class NoEligibleInformation:
    """Absence of eligible information. Never a value in disguise."""


@dataclass(frozen=True, slots=True)
class Candidate[V]:
    value: V
    support: tuple[Assertion, ...]


@dataclass(frozen=True, slots=True)
class Conflict[V]:
    candidates: tuple[Candidate[V], ...]

    @property
    def values(self) -> tuple[V, ...]:
        return tuple(c.value for c in self.candidates)


type QueryResult[V] = Resolved[V] | NoEligibleInformation | Conflict[V]


@dataclass(frozen=True, slots=True)
class AmbiguousIdentity[K]:
    """An identifier-to-security mapping that is not one-to-one at the queried point.

    ``forward`` is the identifier-to-security lookup. ``reverse`` gives, for each candidate
    security, its identifiers in the same namespace (security-to-identifier lookup).
    """

    forward: Resolved[SecurityId] | Conflict[SecurityId]
    reverse: tuple[tuple[SecurityId, QueryResult[K]], ...]


type IdentityResult[K] = Resolved[SecurityId] | NoEligibleInformation | AmbiguousIdentity[K]


def require_identity[K](result: IdentityResult[K]) -> SecurityId:
    """The uniquely mapped security, or ``NoEligibleInformationError`` /
    ``UnresolvedIdentityError``. The only result fit to key market data by identifier."""
    match result:
        case Resolved():
            return result.value
        case NoEligibleInformation():
            raise NoEligibleInformationError("no eligible identity assertion covers the date")
        case AmbiguousIdentity():
            raise UnresolvedIdentityError(
                f"identity mapping is not one-to-one: forward={result.forward!r}, "
                f"reverse={result.reverse!r}"
            )


def require_resolved[V](result: QueryResult[V]) -> V:
    """The resolved value, or a typed error. A conflict between internal security IDs
    raises ``UnresolvedIdentityError``."""
    match result:
        case Resolved():
            return result.value
        case NoEligibleInformation():
            raise NoEligibleInformationError("no eligible assertion covers the requested date")
        case Conflict():
            values = result.values
            if all(isinstance(v, SecurityId) for v in values):
                raise UnresolvedIdentityError(f"identity unresolved between {list(values)}")
            raise ConflictingAssertionsError(f"conflicting values {list(values)}")
