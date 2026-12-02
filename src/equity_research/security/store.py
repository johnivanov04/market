"""An immutable, in-memory store of bitemporal reference assertions with point-in-time queries.

Every query takes **both** an effective date (``on``: which day's facts) and a decision
timestamp (``decision``: the knowledge cutoff). Resolution is, in this order:

1. **Knowledge filter first.** Keep only records eligible at ``decision`` under
   ``equity_research.calendar.is_available``:
   * ``ACTUAL``: ``known_at <= decision``;
   * ``CONSERVATIVE_BOUND``: ``known_at < decision``;
   * ``ESTIMATED`` and missing: never.
2. **Withdrawals.** Remove every assertion that an *eligible* record supersedes or
   retracts. A correction published after ``decision`` therefore cannot shorten,
   replace or retract anything at ``decision``.
3. **Effective filter.** Keep the remaining assertions whose ``[start, end)`` contains
   ``on``.
4. **Agreement.** Group the matching assertions by asserted value:
   * one value gives ``Resolved``;
   * none gives ``NoEligibleInformation``;
   * several give ``Conflict``.

Insertion order, recency and source priority never pick a winner.

Supersession is **full withdrawal** of the named assertion. It never truncates an interval
or keeps part of it. An economic transition (SPAC to operating company, an old ticker to a
new one) must therefore be recorded as a closing replacement of the old value plus a new
assertion. See ``docs/security_identity_and_temporal_records.md``.

Directional lookups (``ticker_of``, ``security_for_ticker``, ...) answer one-way
attribute questions. Use ``resolve_ticker_identity`` / ``resolve_vendor_identity`` when an
identifier must be mapped to a security: they resolve only when the mapping is
unambiguous in **both** directions.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from typing import NoReturn

from equity_research.calendar import AvailabilityBasis, KnownAt, is_available
from equity_research.calendar.instants import require_date, utc_instant
from equity_research.security.errors import InvalidReferenceDataError
from equity_research.security.identity import (
    IssuerId,
    SecurityId,
    SymbolNamespace,
    VendorNamespace,
    VendorSecurityId,
    VenueId,
    require_symbol,
)
from equity_research.security.records import (
    Assertion,
    EffectiveInterval,
    Fact,
    InstrumentType,
    InstrumentTypeFact,
    IssuerFact,
    ListingStatus,
    ListingStatusFact,
    ListingVenueFact,
    RecordId,
    ReferenceRecord,
    Retraction,
    TickerFact,
    VehicleType,
    VehicleTypeFact,
    VendorIdFact,
)
from equity_research.security.results import (
    AmbiguousIdentity,
    Candidate,
    Conflict,
    IdentityResult,
    NoEligibleInformation,
    QueryResult,
    Resolved,
)


def _withdrawn_by(record: ReferenceRecord) -> tuple[RecordId, ...]:
    return record.supersedes if isinstance(record, Assertion) else record.retracts


def _value_order(value: object) -> str:
    return repr(value)


@dataclass(frozen=True, slots=True)
class ConflictFinding:
    """Two current assertions that assign different values to the same key on overlapping
    dates. This is an unresolved historical fact, not a structural error."""

    rule: str
    key: str
    overlap: EffectiveInterval
    first: Assertion
    second: Assertion


def _intersection(a: EffectiveInterval, b: EffectiveInterval) -> EffectiveInterval:
    ends = [e for e in (a.end, b.end) if e is not None]
    return EffectiveInterval(max(a.start, b.start), min(ends) if ends else None)


def _uniqueness_keys(fact: Fact) -> tuple[tuple[str, object, object], ...]:
    """``(rule, key, value)`` triples: on any effective date, each ``(rule, key)`` must map
    to a single ``value``."""
    match fact:
        case TickerFact():
            return (
                (
                    "ticker assigned to several securities",
                    (fact.namespace, fact.symbol),
                    fact.security_id,
                ),
                (
                    "security has several tickers in one namespace",
                    (fact.security_id, fact.namespace),
                    fact.symbol,
                ),
            )
        case VendorIdFact():
            return (
                (
                    "vendor identifier assigned to several securities",
                    fact.vendor_id,
                    fact.security_id,
                ),
                (
                    "security has several identifiers in one vendor namespace",
                    (fact.security_id, fact.vendor_id.namespace),
                    fact.vendor_id,
                ),
            )
        case IssuerFact():
            return (("issuer conflict", fact.security_id, fact.issuer_id),)
        case ListingStatusFact():
            return (("listing status conflict", fact.security_id, fact.status),)
        case ListingVenueFact():
            return (("listing venue conflict", fact.security_id, fact.venue),)
        case InstrumentTypeFact():
            return (("instrument type conflict", fact.security_id, fact.instrument_type),)
        case VehicleTypeFact():
            return (("vehicle type conflict", fact.security_id, fact.vehicle_type),)


def revision_scopes(fact: Fact) -> frozenset[tuple[object, ...]]:
    """The scopes within which ``fact`` may supersede, or be superseded by, another fact.

    A superseding assertion must share at least one scope with each assertion it
    supersedes. A correction may change a value, but not move to an unrelated subject:

    * ``TickerFact``: same namespace, and the same security **or** the same symbol. This
      corrects a symbol, or the security a symbol maps to, but not both.
    * ``VendorIdFact``: the same vendor identifier (so the security it maps to can be
      corrected), **or** the same security within the same vendor namespace.
    * Every other fact: the same security.
    """
    match fact:
        case TickerFact():
            return frozenset(
                {
                    ("ticker by security", fact.namespace, fact.security_id),
                    ("ticker by symbol", fact.namespace, fact.symbol),
                }
            )
        case VendorIdFact():
            return frozenset(
                {
                    ("vendor id by identifier", fact.vendor_id),
                    ("vendor id by security", fact.vendor_id.namespace, fact.security_id),
                }
            )
        case _:
            return frozenset({(type(fact).__name__, fact.security_id)})


def in_revision_scope(new: Fact, old: Fact) -> bool:
    """True if ``new`` may supersede ``old`` (same kind of fact, shared revision scope)."""
    return type(new) is type(old) and bool(revision_scopes(new) & revision_scopes(old))


def provably_available_before(revision: KnownAt, target: KnownAt) -> bool:
    """True only if ``revision`` was certainly available before ``target``.

    That requires the revision's timestamp to be an upper bound (``ACTUAL`` or
    ``CONSERVATIVE_BOUND``) and the target's to be exact (``ACTUAL``). A bound or an
    estimate on the target, or an estimate on the revision, proves nothing about order.
    """
    revision_is_upper_bound = revision.basis in (
        AvailabilityBasis.ACTUAL,
        AvailabilityBasis.CONSERVATIVE_BOUND,
    )
    return (
        revision_is_upper_bound
        and target.basis is AvailabilityBasis.ACTUAL
        and revision.timestamp < target.timestamp
    )


class ReferenceStore:
    """Immutable collection of assertions and retractions, validated for structure.

    Structural rules (violations raise ``InvalidReferenceDataError``):
    * record IDs are unique;
    * every ``supersedes`` / ``retracts`` target exists and is an ``Assertion``;
    * a revision comes from the **same source** as its target. Cross-source overrides
      would be a vendor-priority policy, which does not exist;
    * a superseding assertion is the same kind of fact as its target and shares a
      **revision scope** with it (``revision_scopes``). Unrelated records cannot
      withdraw each other. A retraction names its targets explicitly and needs only the
      same source;
    * a revision is not **provably** available before its target
      (``provably_available_before``). Timestamps of different availability bases are
      not treated as comparable actual times;
    * revision links are acyclic.

    ``record_id`` is this store's internal, unique identity of a record.
    ``Provenance.source_record_id`` is the source's own key. It may repeat across
    sources, across snapshots, and across several facts derived from one source row, so
    it is deliberately not required to be unique.

    Conflicting or missing *history* is not structural. It is reported by queries and by
    ``conflicts``.
    """

    __slots__ = ("_records",)

    _records: tuple[ReferenceRecord, ...]

    def __init__(self, records: Iterable[ReferenceRecord]) -> None:
        frozen = tuple(records)
        by_id: dict[RecordId, ReferenceRecord] = {}
        for record in frozen:
            if not isinstance(record, Assertion | Retraction):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise TypeError(
                    f"records must be Assertion or Retraction, got {type(record).__name__}"
                )
            if record.record_id in by_id:
                raise InvalidReferenceDataError(f"duplicate record id {record.record_id}")
            by_id[record.record_id] = record
        for record in frozen:
            for target_id in _withdrawn_by(record):
                target = by_id.get(target_id)
                if target is None:
                    raise InvalidReferenceDataError(
                        f"{record.record_id} revises unknown record {target_id}"
                    )
                if not isinstance(target, Assertion):
                    raise InvalidReferenceDataError(
                        f"{record.record_id} revises {target_id}, which is a retraction"
                    )
                if record.provenance.source != target.provenance.source:
                    raise InvalidReferenceDataError(
                        f"{record.record_id} ({record.provenance.source}) revises {target_id} "
                        f"from another source ({target.provenance.source}); no cross-source "
                        "resolution policy exists"
                    )
                if isinstance(record, Assertion) and not in_revision_scope(
                    record.fact, target.fact
                ):
                    raise InvalidReferenceDataError(
                        f"{record.record_id} supersedes {target_id}, which is a different kind "
                        "of fact or shares no revision scope with it"
                    )
                if provably_available_before(record.known_at, target.known_at):
                    raise InvalidReferenceDataError(
                        f"{record.record_id} is provably known before {target_id}, which it revises"
                    )
        _require_acyclic(by_id)
        object.__setattr__(self, "_records", tuple(sorted(frozen, key=lambda r: r.record_id)))

    def __setattr__(self, name: str, value: object) -> NoReturn:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __delattr__(self, name: str) -> NoReturn:
        raise AttributeError(f"{type(self).__name__} is immutable")

    def __repr__(self) -> str:
        return f"ReferenceStore(records={len(self._records)})"

    @property
    def records(self) -> tuple[ReferenceRecord, ...]:
        """All records, ordered by record ID (never by insertion order)."""
        return self._records

    # -- point-in-time core ------------------------------------------------------------------

    def current(self, decision: datetime) -> tuple[Assertion, ...]:
        """Assertions current at ``decision``: eligible, and not superseded or retracted by
        any record that is itself eligible at ``decision``."""
        utc_instant(decision, name="decision")
        eligible = [r for r in self._records if is_available(r.known_at, decision)]
        withdrawn = {target for r in eligible for target in _withdrawn_by(r)}
        return tuple(
            r for r in eligible if isinstance(r, Assertion) and r.record_id not in withdrawn
        )

    def _resolve[F, V](
        self,
        fact_type: type[F],
        on: date,
        decision: datetime,
        matches: Callable[[F], bool],
        value_of: Callable[[F], V],
    ) -> QueryResult[V]:
        on = require_date(on, name="on")
        groups: dict[V, list[Assertion]] = {}
        for assertion in self.current(decision):
            fact = assertion.fact
            if isinstance(fact, fact_type) and matches(fact) and assertion.effective.contains(on):
                groups.setdefault(value_of(fact), []).append(assertion)
        if not groups:
            return NoEligibleInformation()
        candidates = tuple(
            Candidate(value, tuple(support))
            for value, support in sorted(groups.items(), key=lambda kv: _value_order(kv[0]))
        )
        if len(candidates) == 1:
            return Resolved(candidates[0].value, candidates[0].support)
        return Conflict(candidates)

    # -- queries -------------------------------------------------------------------------------

    def ticker_of(
        self, security: SecurityId, namespace: SymbolNamespace, *, on: date, decision: datetime
    ) -> QueryResult[str]:
        return self._resolve(
            TickerFact,
            on,
            decision,
            lambda f: f.security_id == security and f.namespace == namespace,
            lambda f: f.symbol,
        )

    def security_for_ticker(
        self, namespace: SymbolNamespace, symbol: str, *, on: date, decision: datetime
    ) -> QueryResult[SecurityId]:
        symbol = require_symbol(symbol)
        return self._resolve(
            TickerFact,
            on,
            decision,
            lambda f: f.namespace == namespace and f.symbol == symbol,
            lambda f: f.security_id,
        )

    def vendor_id_of(
        self, security: SecurityId, namespace: VendorNamespace, *, on: date, decision: datetime
    ) -> QueryResult[VendorSecurityId]:
        return self._resolve(
            VendorIdFact,
            on,
            decision,
            lambda f: f.security_id == security and f.vendor_id.namespace == namespace,
            lambda f: f.vendor_id,
        )

    def security_for_vendor_id(
        self, vendor_id: VendorSecurityId, *, on: date, decision: datetime
    ) -> QueryResult[SecurityId]:
        return self._resolve(
            VendorIdFact, on, decision, lambda f: f.vendor_id == vendor_id, lambda f: f.security_id
        )

    def issuer_of(
        self, security: SecurityId, *, on: date, decision: datetime
    ) -> QueryResult[IssuerId]:
        return self._resolve(
            IssuerFact, on, decision, lambda f: f.security_id == security, lambda f: f.issuer_id
        )

    def listing_status(
        self, security: SecurityId, *, on: date, decision: datetime
    ) -> QueryResult[ListingStatus]:
        return self._resolve(
            ListingStatusFact, on, decision, lambda f: f.security_id == security, lambda f: f.status
        )

    def listing_venue(
        self, security: SecurityId, *, on: date, decision: datetime
    ) -> QueryResult[VenueId]:
        return self._resolve(
            ListingVenueFact, on, decision, lambda f: f.security_id == security, lambda f: f.venue
        )

    def instrument_type(
        self, security: SecurityId, *, on: date, decision: datetime
    ) -> QueryResult[InstrumentType]:
        return self._resolve(
            InstrumentTypeFact,
            on,
            decision,
            lambda f: f.security_id == security,
            lambda f: f.instrument_type,
        )

    def vehicle_type(
        self, security: SecurityId, *, on: date, decision: datetime
    ) -> QueryResult[VehicleType]:
        return self._resolve(
            VehicleTypeFact,
            on,
            decision,
            lambda f: f.security_id == security,
            lambda f: f.vehicle_type,
        )

    # -- identity resolution (both directions must agree) --------------------------------------

    def resolve_ticker_identity(
        self, namespace: SymbolNamespace, symbol: str, *, on: date, decision: datetime
    ) -> IdentityResult[str]:
        """The security ``symbol`` identifies in ``namespace``, but only if the symbol maps to
        exactly one security **and** that security has exactly that one symbol in the
        namespace. Otherwise the result is ``AmbiguousIdentity``, with both directions
        attached."""
        forward = self.security_for_ticker(namespace, symbol, on=on, decision=decision)
        return _bidirectional(
            forward,
            symbol,
            lambda security: self.ticker_of(security, namespace, on=on, decision=decision),
        )

    def resolve_vendor_identity(
        self, vendor_id: VendorSecurityId, *, on: date, decision: datetime
    ) -> IdentityResult[VendorSecurityId]:
        """As ``resolve_ticker_identity``, for a vendor identifier within its namespace."""
        forward = self.security_for_vendor_id(vendor_id, on=on, decision=decision)
        return _bidirectional(
            forward,
            vendor_id,
            lambda security: self.vendor_id_of(
                security, vendor_id.namespace, on=on, decision=decision
            ),
        )

    # -- integrity audit -----------------------------------------------------------------------

    def conflicts(self, decision: datetime) -> tuple[ConflictFinding, ...]:
        """All pairs of assertions current at ``decision`` that give different values to the
        same key on overlapping effective dates. Assertions not yet available at
        ``decision`` cannot create or remove a finding."""
        groups: dict[tuple[str, object], list[tuple[object, Assertion]]] = {}
        for assertion in self.current(decision):
            for rule, key, value in _uniqueness_keys(assertion.fact):
                groups.setdefault((rule, key), []).append((value, assertion))
        findings: list[ConflictFinding] = []
        for (rule, key), members in groups.items():
            for i, (first_value, first) in enumerate(members):
                for second_value, second in members[i + 1 :]:
                    if first_value != second_value and first.effective.overlaps(second.effective):
                        findings.append(
                            ConflictFinding(
                                rule=rule,
                                key=repr(key),
                                overlap=_intersection(first.effective, second.effective),
                                first=first,
                                second=second,
                            )
                        )
        findings.sort(key=lambda f: (f.rule, f.key, f.first.record_id, f.second.record_id))
        return tuple(findings)


def _bidirectional[K](
    forward: QueryResult[SecurityId],
    identifier: K,
    reverse_of: Callable[[SecurityId], QueryResult[K]],
) -> IdentityResult[K]:
    match forward:
        case NoEligibleInformation():
            return forward
        case Resolved():
            reverse = reverse_of(forward.value)
            if isinstance(reverse, Resolved) and reverse.value == identifier:
                return forward
            return AmbiguousIdentity(forward=forward, reverse=((forward.value, reverse),))
        case Conflict():
            return AmbiguousIdentity(
                forward=forward,
                reverse=tuple((security, reverse_of(security)) for security in forward.values),
            )


def _require_acyclic(by_id: dict[RecordId, ReferenceRecord]) -> None:
    state: dict[RecordId, int] = {}  # 1 = visiting, 2 = done

    def visit(record_id: RecordId) -> None:
        if state.get(record_id) == 2:
            return
        if state.get(record_id) == 1:
            raise InvalidReferenceDataError(f"revision cycle through {record_id}")
        state[record_id] = 1
        for target in _withdrawn_by(by_id[record_id]):
            visit(target)
        state[record_id] = 2

    for record_id in sorted(by_id):
        visit(record_id)
