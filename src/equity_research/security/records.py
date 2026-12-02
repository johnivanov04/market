"""Bitemporal reference-data assertions.

Every assertion separates three things:

* **Effective time** (``effective``): the exchange-local (America/New_York) calendar dates
  on which the asserted fact applies, as a half-open interval ``[start, end)``. These are
  dates, never timestamps. They are compared only with dates, never interpreted as
  midnight UTC.
* **Knowledge time** (``known_at``): when the assertion became available to the intended
  data consumer. It is an aware timestamp with an availability basis
  (``equity_research.calendar.KnownAt``), judged by the calendar layer's ``is_available``.
* **Provenance** (``provenance``): which source, which source record, which snapshot.

Knowledge time is independent of effective time. A ticker change announced in March and
effective in June is known before it is effective. Nothing requires
``effective.start <= known_at``. ``KnownAt.observed_at`` may record when the underlying
announcement occurred, which is distinct from both.

Revisions are new records, never edits:

* An ``Assertion`` may name earlier assertions in ``supersedes``. Once the superseding
  assertion is available at a decision, the named ones are no longer current at that
  decision. A correction that shortens an interval is a superseding assertion with the
  shorter interval.
* A ``Retraction`` withdraws named assertions without asserting a replacement.
"""

from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from equity_research.calendar import KnownAt
from equity_research.calendar.instants import require_date
from equity_research.security.identity import (
    IssuerId,
    SecurityId,
    SourceId,
    SymbolNamespace,
    VendorSecurityId,
    VenueId,
    require_identifier,
    require_symbol,
)

# -- intervals and provenance -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EffectiveInterval:
    """Half-open interval of exchange-local dates, ``[start, end)``.

    ``end = None`` means the source asserted no end. That is an open-ended assertion, not
    proof that the fact holds forever. Empty and inverted intervals are rejected.
    """

    start: date
    end: date | None = None

    def __post_init__(self) -> None:
        require_date(self.start, name="effective start")
        if self.end is not None:
            require_date(self.end, name="effective end")
            if not self.start < self.end:
                raise ValueError(
                    f"effective interval [{self.start}, {self.end}) is empty or inverted"
                )

    def contains(self, day: date) -> bool:
        day = require_date(day, name="effective date")
        return self.start <= day and (self.end is None or day < self.end)

    def overlaps(self, other: "EffectiveInterval") -> bool:
        starts_before_other_ends = other.end is None or self.start < other.end
        other_starts_before_self_ends = self.end is None or other.start < self.end
        return starts_before_other_ends and other_starts_before_self_ends

    def __str__(self) -> str:
        return f"[{self.start}, {self.end or '...'})"


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where an assertion came from. All three fields are required.

    ``snapshot_id`` identifies the raw, immutable extract the record was derived from
    (``docs/data_contract.md``). Synthetic records use synthetic snapshot IDs.
    """

    source: SourceId
    source_record_id: str
    snapshot_id: str

    def __post_init__(self) -> None:
        if not isinstance(self.source, SourceId):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("source must be a SourceId")
        require_identifier(self.source_record_id, kind="source_record_id")
        require_identifier(self.snapshot_id, kind="snapshot_id")


@dataclass(frozen=True, slots=True, order=True)
class RecordId:
    """Unique identifier of one assertion or retraction within a reference store."""

    value: str

    def __post_init__(self) -> None:
        require_identifier(self.value, kind="RecordId")

    def __str__(self) -> str:
        return self.value


# -- classification vocabulary ------------------------------------------------------------------


class ListingStatus(StrEnum):
    """Where a security trades, as asserted. The absence of an assertion is *not* a status."""

    EXCHANGE_LISTED = "exchange_listed"
    OTC_ONLY = "otc_only"
    NOT_TRADING = "not_trading"
    """Delisted with no trading venue, e.g. after an acquisition or bankruptcy. The security
    and its history remain."""


class InstrumentType(StrEnum):
    """What the instrument is, independently of who or what issued it."""

    COMMON_EQUITY = "common_equity"
    PREFERRED_EQUITY = "preferred_equity"
    DEPOSITARY_RECEIPT = "depositary_receipt"
    FUND_SHARE = "fund_share"
    EXCHANGE_TRADED_NOTE = "exchange_traded_note"
    WARRANT = "warrant"
    RIGHT = "right"
    UNIT = "unit"
    UNKNOWN = "unknown"
    """A source explicitly could not classify the instrument. Never treated as common."""


class VehicleType(StrEnum):
    """What kind of issuer or vehicle stands behind the instrument."""

    OPERATING_COMPANY = "operating_company"
    SPECIAL_PURPOSE_ACQUISITION_COMPANY = "special_purpose_acquisition_company"
    EXCHANGE_TRADED_PRODUCT = "exchange_traded_product"
    CLOSED_END_FUND = "closed_end_fund"
    UNKNOWN = "unknown"
    """A source explicitly could not classify the vehicle. Never treated as an operating
    company."""


# -- facts (what is asserted) -------------------------------------------------------------------


def _require_security(value: object) -> None:
    if not isinstance(value, SecurityId):
        raise TypeError(f"security_id must be a SecurityId, got {type(value).__name__}")


@dataclass(frozen=True, slots=True)
class TickerFact:
    """``security_id`` trades as ``symbol`` in ``namespace``."""

    security_id: SecurityId
    namespace: SymbolNamespace
    symbol: str

    def __post_init__(self) -> None:
        _require_security(self.security_id)
        if not isinstance(self.namespace, SymbolNamespace):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("namespace must be a SymbolNamespace")
        require_symbol(self.symbol)


@dataclass(frozen=True, slots=True)
class VendorIdFact:
    """A vendor identifier refers to ``security_id``."""

    security_id: SecurityId
    vendor_id: VendorSecurityId

    def __post_init__(self) -> None:
        _require_security(self.security_id)
        if not isinstance(self.vendor_id, VendorSecurityId):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("vendor_id must be a VendorSecurityId")


@dataclass(frozen=True, slots=True)
class IssuerFact:
    """``security_id`` is issued by ``issuer_id``."""

    security_id: SecurityId
    issuer_id: IssuerId

    def __post_init__(self) -> None:
        _require_security(self.security_id)
        if not isinstance(self.issuer_id, IssuerId):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("issuer_id must be an IssuerId")


@dataclass(frozen=True, slots=True)
class ListingStatusFact:
    security_id: SecurityId
    status: ListingStatus

    def __post_init__(self) -> None:
        _require_security(self.security_id)
        if not isinstance(self.status, ListingStatus):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("status must be a ListingStatus")


@dataclass(frozen=True, slots=True)
class ListingVenueFact:
    """``security_id``'s primary listing venue. Several simultaneous primary venues are a
    conflict, not a multi-listing model."""

    security_id: SecurityId
    venue: VenueId

    def __post_init__(self) -> None:
        _require_security(self.security_id)
        if not isinstance(self.venue, VenueId):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("venue must be a VenueId")


@dataclass(frozen=True, slots=True)
class InstrumentTypeFact:
    security_id: SecurityId
    instrument_type: InstrumentType

    def __post_init__(self) -> None:
        _require_security(self.security_id)
        if not isinstance(self.instrument_type, InstrumentType):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("instrument_type must be an InstrumentType")


@dataclass(frozen=True, slots=True)
class VehicleTypeFact:
    security_id: SecurityId
    vehicle_type: VehicleType

    def __post_init__(self) -> None:
        _require_security(self.security_id)
        if not isinstance(self.vehicle_type, VehicleType):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("vehicle_type must be a VehicleType")


Fact = (
    TickerFact
    | VendorIdFact
    | IssuerFact
    | ListingStatusFact
    | ListingVenueFact
    | InstrumentTypeFact
    | VehicleTypeFact
)
FACT_TYPES: tuple[type, ...] = (
    TickerFact,
    VendorIdFact,
    IssuerFact,
    ListingStatusFact,
    ListingVenueFact,
    InstrumentTypeFact,
    VehicleTypeFact,
)


# -- records --------------------------------------------------------------------------------------


def _require_ids(values: object, *, name: str) -> tuple[RecordId, ...]:
    if not isinstance(values, tuple):
        raise TypeError(f"{name} must be a tuple of RecordId")
    ids: tuple[object, ...] = values  # pyright: ignore[reportUnknownVariableType]
    for item in ids:
        if not isinstance(item, RecordId):
            raise TypeError(f"{name} must contain RecordId, got {type(item).__name__}")
    checked: tuple[RecordId, ...] = ids  # pyright: ignore[reportAssignmentType]
    if len(set(checked)) != len(checked):
        raise ValueError(f"{name} contains duplicates")
    return checked


def _require_known_at(value: object) -> None:
    if not isinstance(value, KnownAt):
        raise TypeError(f"known_at must be a KnownAt, got {type(value).__name__}")


def _require_provenance(value: object) -> None:
    if not isinstance(value, Provenance):
        raise TypeError(f"provenance must be a Provenance, got {type(value).__name__}")


@dataclass(frozen=True, slots=True)
class Assertion:
    """One source's statement that ``fact`` holds over ``effective``, available at ``known_at``."""

    record_id: RecordId
    fact: Fact
    effective: EffectiveInterval
    known_at: KnownAt
    provenance: Provenance
    supersedes: tuple[RecordId, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.record_id, RecordId):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("record_id must be a RecordId")
        if not isinstance(self.fact, FACT_TYPES):
            raise TypeError(f"unsupported fact type {type(self.fact).__name__}")
        if not isinstance(self.effective, EffectiveInterval):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("effective must be an EffectiveInterval")
        _require_known_at(self.known_at)
        _require_provenance(self.provenance)
        if self.record_id in _require_ids(self.supersedes, name="supersedes"):
            raise ValueError(f"{self.record_id} cannot supersede itself")


@dataclass(frozen=True, slots=True)
class Retraction:
    """Withdraws the named assertions from the time it is available. Nothing is asserted in
    their place, and nothing they superseded is revived."""

    record_id: RecordId
    retracts: tuple[RecordId, ...]
    known_at: KnownAt
    provenance: Provenance

    def __post_init__(self) -> None:
        if not isinstance(self.record_id, RecordId):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("record_id must be a RecordId")
        retracts = _require_ids(self.retracts, name="retracts")
        if not retracts:
            raise ValueError("a retraction must name at least one assertion")
        if self.record_id in retracts:
            raise ValueError(f"{self.record_id} cannot retract itself")
        _require_known_at(self.known_at)
        _require_provenance(self.provenance)


ReferenceRecord = Assertion | Retraction
