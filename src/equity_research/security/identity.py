"""Identity value types: securities, issuers, symbols, vendor identifiers and venues.

Each concept is its own type, so they cannot be confused with one another:

* ``SecurityId``: this project's permanent identifier of one individual economic security
  or instrument: a common or preferred share class, a depositary receipt, a warrant, a
  right, a unit, a fund share. It is supplied explicitly and never derived from a ticker,
  vendor ID or name.
* ``IssuerId``: this project's identifier of an economic issuer. Several securities, such
  as share classes, may belong to one issuer.
* A ticker symbol (a ``str``) within a ``SymbolNamespace``. A ticker is never identity: it can be
  reused by another security and can change for the same security.
* ``VendorSecurityId``: an identifier scoped to a ``VendorNamespace``. The same string in
  two namespaces is two unrelated identifiers.
* ``VenueId``: a listing venue code (for example an ISO 10383 MIC). Which venues count as a
  "major U.S. exchange" is a universe decision, not encoded here.

Strings are kept exactly as supplied. There is no case folding or other normalization;
that belongs to an ingestion layer with documented rules.
"""

import re
from dataclasses import dataclass
from typing import Final

_IDENTIFIER: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-]*$")
"""Same shape as ``equity_research.config`` identifiers: no whitespace, no leading punctuation."""

_SYMBOL: Final = re.compile(r"^\S+$")
"""Tickers may contain punctuation such as ``BRK.B``, ``BF-B`` or ``BRK/B``, but no whitespace."""


def _require_text(value: object, pattern: re.Pattern[str], *, kind: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{kind} must be a str, got {type(value).__name__}")
    if not pattern.fullmatch(value):
        raise ValueError(f"invalid {kind} {value!r}")
    return value


@dataclass(frozen=True, slots=True, order=True)
class SecurityId:
    """Permanent internal identity of one individual security or instrument (any type, not
    only common stock). Never reused, never derived from a ticker."""

    value: str

    def __post_init__(self) -> None:
        _require_text(self.value, _IDENTIFIER, kind="SecurityId")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True, order=True)
class IssuerId:
    """Internal identity of an economic issuer (company or fund sponsor)."""

    value: str

    def __post_init__(self) -> None:
        _require_text(self.value, _IDENTIFIER, kind="IssuerId")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True, order=True)
class SymbolNamespace:
    """The scope in which a ticker is unique at a point in time, e.g. a venue or a
    consolidated U.S. symbology."""

    value: str

    def __post_init__(self) -> None:
        _require_text(self.value, _IDENTIFIER, kind="SymbolNamespace")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True, order=True)
class VendorNamespace:
    """The issuing scope of vendor identifiers, e.g. one vendor's permanent-ID scheme."""

    value: str

    def __post_init__(self) -> None:
        _require_text(self.value, _IDENTIFIER, kind="VendorNamespace")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True, order=True)
class VendorSecurityId:
    """A vendor's identifier for a security, meaningful only within ``namespace``.

    A vendor ID is *evidence* linking source records to a ``SecurityId``. It is not identity
    and is not assumed to be permanent or correct.
    """

    namespace: VendorNamespace
    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.namespace, VendorNamespace):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("namespace must be a VendorNamespace")
        _require_text(self.value, _SYMBOL, kind="vendor identifier")

    def __str__(self) -> str:
        return f"{self.namespace}:{self.value}"


@dataclass(frozen=True, slots=True, order=True)
class VenueId:
    """A listing venue code (e.g. an ISO 10383 MIC), used as supplied."""

    value: str

    def __post_init__(self) -> None:
        _require_text(self.value, _IDENTIFIER, kind="VenueId")

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True, slots=True, order=True)
class SourceId:
    """Identity of a data source: vendor plus product or table, e.g. ``vendor-a/securities``."""

    value: str

    def __post_init__(self) -> None:
        _require_text(self.value, re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/\-]*$"), kind="SourceId")

    def __str__(self) -> str:
        return self.value


def require_identifier(value: object, *, kind: str) -> str:
    """Validate an identifier string: non-empty, no whitespace, no leading punctuation."""
    return _require_text(value, _IDENTIFIER, kind=kind)


def require_symbol(value: object) -> str:
    """Validate a ticker symbol: non-empty, no whitespace, kept exactly as supplied."""
    return _require_text(value, _SYMBOL, kind="ticker symbol")
