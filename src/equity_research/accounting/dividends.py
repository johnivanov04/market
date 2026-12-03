"""Ordinary USD cash dividends: normalized terms, accounting events and lifecycle records.

Lifecycle of one normalized dividend (``DividendId``):

1. ``DividendEntitlement`` at the entitlement-effective timestamp (the normalized
   ex-dividend boundary). The holding immediately before trading at that boundary is
   captured, and ``eligible_quantity * amount_per_share`` is fixed as a receivable. No cash
   moves.
2. The receivable stays outstanding, however long it takes. Time passing never pays it,
   cancels it or writes it off.
3. ``DividendPayment``, an explicitly supplied normalized payment, converts exactly the
   fixed amount into cash. The record is kept and marked settled.

**Identity.** ``DividendId`` identifies the normalized economic dividend. It is distinct
from the ``EventId`` of each accounting event: one dividend has an entitlement event and a
payment event, and duplicate protection works on the ``DividendId`` whatever event IDs are
used. Two different ``DividendId`` values are two dividends to this layer, even when they
describe one economic dividend; reconciling those is upstream normalization.

**Dates.** Declaration (announcement), ex-dividend, record and payment dates are distinct
concepts. Only two timestamps are used here, both supplied already normalized by the
caller: the entitlement-effective timestamp (on ``CashDividend``) and the actual payment
timestamp (on ``DividendPayment``). An announced or scheduled payment date is not a
payment and is not represented. No vendor-specific date normalization is done.

**Scope.** Ordinary USD cash dividends on long positions only. No special-distribution
entitlement rules, due bills, withholding, foreign exchange, reinvestment, partial
payments, cancellations, write-offs or short-position liabilities.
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
class DividendId:
    """Stable identity of one normalized cash dividend (not of an accounting event)."""

    value: str

    def __post_init__(self) -> None:
        require_identifier(self.value, kind="DividendId")

    def __str__(self) -> str:
        return self.value


def _require_provenance(value: object) -> None:
    if not isinstance(value, Provenance):
        raise InvalidAccountingInputError("provenance must be a Provenance")


@dataclass(frozen=True, slots=True)
class CashDividend:
    """The normalized terms of one ordinary cash dividend.

    Fields:
        dividend_id: Normalized dividend identity.
        security_id: The paying security. Never a ticker.
        amount_per_share: USD per eligible share, exact and strictly positive.
        entitled_at: The normalized entitlement-effective timestamp (ex-dividend
            boundary), supplied by the caller.
        provenance: Source of the normalized dividend record. Evidence, not identity:
            it does not participate in ``economic_terms``.
        currency: Must be ``"USD"``.
    """

    dividend_id: DividendId
    security_id: SecurityId
    amount_per_share: Fraction
    entitled_at: datetime
    provenance: Provenance
    currency: str

    def __init__(
        self,
        dividend_id: DividendId,
        security_id: SecurityId,
        amount_per_share: ExactInput,
        entitled_at: datetime,
        provenance: Provenance,
        currency: str = SUPPORTED_CURRENCY,
    ) -> None:
        if not isinstance(dividend_id, DividendId):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("dividend_id must be a DividendId")
        require_security_id(security_id)
        _require_provenance(provenance)
        if currency != SUPPORTED_CURRENCY:
            raise InvalidAccountingInputError(
                f"only {SUPPORTED_CURRENCY} cash dividends are supported, got {currency!r}"
            )
        object.__setattr__(self, "dividend_id", dividend_id)
        object.__setattr__(self, "security_id", security_id)
        object.__setattr__(
            self, "amount_per_share", positive(amount_per_share, name="amount_per_share")
        )
        object.__setattr__(self, "entitled_at", aware_instant(entitled_at, name="entitled_at"))
        object.__setattr__(self, "provenance", provenance)
        object.__setattr__(self, "currency", currency)

    @property
    def economic_terms(self) -> tuple[DividendId, SecurityId, Fraction, datetime, str]:
        """The fields that define the dividend for lifecycle consistency: identity,
        security, rate, entitlement time and currency. ``provenance`` is evidence about
        the dividend, not part of it, so two records of one dividend from different source
        records or snapshots agree here."""
        return (
            self.dividend_id,
            self.security_id,
            self.amount_per_share,
            self.entitled_at,
            self.currency,
        )


@dataclass(frozen=True, slots=True)
class DividendEntitlement:
    """Accounting event: ``dividend`` becomes entitled at ``dividend.entitled_at``.

    The eligible quantity is the portfolio's holding when the event is applied, i.e.
    immediately before trades at the boundary (see the ranks in
    ``equity_research.accounting.events``). It may be zero; that is recorded too.
    """

    event_id: EventId
    dividend: CashDividend

    def __init__(self, event_id: EventId, dividend: CashDividend) -> None:
        require_event_id(event_id)
        if not isinstance(dividend, CashDividend):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("dividend must be a CashDividend")
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "dividend", dividend)

    @property
    def timestamp(self) -> datetime:
        return self.dividend.entitled_at

    @property
    def rank(self) -> EventRank:
        return EventRank.DIVIDEND_ENTITLEMENT


@dataclass(frozen=True, slots=True)
class DividendPayment:
    """Accounting event: an explicitly supplied, normalized payment of ``dividend``.

    Supply it only when there is evidence that the payment **actually occurred** (e.g. a
    normalized paid-dividend record, or a cash receipt). A scheduled or announced payment
    date is not such evidence.

    * ``dividend`` identifies which dividend is paid. Only its ``economic_terms`` must
      match the entitled dividend; its provenance may differ.
    * ``paid_at`` must be strictly after ``dividend.entitled_at`` (initial simplified
      policy).
    * ``provenance`` is the payment evidence and is kept on the settled record.
    * ``amount``, optional, is the portfolio's **total actual cash receipt** in USD, not
      the issuer's per-share rate. If supplied, it must equal the recorded receivable
      exactly. Omit it when the evidence establishes that the dividend was paid but not
      what this portfolio received. Either way, the amount credited is the recorded
      receivable, never recomputed from the holding at payment time.
    """

    event_id: EventId
    dividend: CashDividend
    paid_at: datetime
    provenance: Provenance
    amount: Fraction | None

    def __init__(
        self,
        event_id: EventId,
        dividend: CashDividend,
        paid_at: datetime,
        provenance: Provenance,
        amount: ExactInput | None = None,
    ) -> None:
        require_event_id(event_id)
        if not isinstance(dividend, CashDividend):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("dividend must be a CashDividend")
        _require_provenance(provenance)
        paid = aware_instant(paid_at, name="paid_at")
        if paid <= dividend.entitled_at:
            raise InvalidAccountingInputError(
                f"payment of {dividend.dividend_id} at {paid.isoformat()} must be strictly "
                f"after its entitlement at {dividend.entitled_at.isoformat()}"
            )
        object.__setattr__(self, "event_id", event_id)
        object.__setattr__(self, "dividend", dividend)
        object.__setattr__(self, "paid_at", paid)
        object.__setattr__(self, "provenance", provenance)
        object.__setattr__(
            self, "amount", None if amount is None else nonnegative(amount, name="amount")
        )

    @property
    def timestamp(self) -> datetime:
        return self.paid_at

    @property
    def rank(self) -> EventRank:
        return EventRank.DIVIDEND_PAYMENT


class DividendStatus(StrEnum):
    OUTSTANDING = "outstanding"
    """Entitled amount > 0, not yet paid: a receivable."""
    NO_ENTITLEMENT = "no_entitlement"
    """Processed with zero eligible shares; nothing is owed. Not a receivable."""
    SETTLED = "settled"
    """Payment processed (cash credited if the amount was positive)."""


@dataclass(frozen=True, slots=True)
class DividendRecord:
    """The portfolio's immutable lifecycle record of one processed dividend.

    ``eligible_quantity`` and ``amount = eligible_quantity * amount_per_share`` are fixed
    at entitlement and never recomputed: later trades, splits and ticker changes do not
    alter them. Settlement marks the record paid (``paid_by``, ``paid_at``,
    ``payment_provenance``); it is never deleted, so a second payment or entitlement of the
    same ``DividendId`` is detectable.

    Evidence is kept for audit: ``provenance`` is the entitlement's (the normalized dividend
    record the entitlement used) and ``payment_provenance`` the payment's. They may come
    from different source records or snapshots.

    Construction checks **structural** consistency only (non-negative quantity, amount
    derived exactly, complete settlement metadata, payment after entitlement). It does not
    prove that the events happened.
    """

    dividend: CashDividend
    eligible_quantity: Fraction
    amount: Fraction
    entitled_by: EventId
    paid_by: EventId | None
    paid_at: datetime | None
    payment_provenance: Provenance | None

    def __init__(
        self,
        dividend: CashDividend,
        eligible_quantity: ExactInput,
        entitled_by: EventId,
        paid_by: EventId | None = None,
        paid_at: datetime | None = None,
        payment_provenance: Provenance | None = None,
    ) -> None:
        if not isinstance(dividend, CashDividend):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise InvalidAccountingInputError("dividend must be a CashDividend")
        require_event_id(entitled_by)
        quantity = nonnegative(eligible_quantity, name="eligible_quantity")
        settlement = (paid_by, paid_at, payment_provenance)
        if any(v is None for v in settlement) and any(v is not None for v in settlement):
            raise InvalidAccountingInputError(
                "paid_by, paid_at and payment_provenance must be given together"
            )
        settled_at: datetime | None = None
        if paid_by is not None and paid_at is not None:
            require_event_id(paid_by)
            _require_provenance(payment_provenance)
            settled_at = aware_instant(paid_at, name="paid_at")
            if settled_at <= dividend.entitled_at:
                raise InvalidAccountingInputError("paid_at must be after entitled_at")
        object.__setattr__(self, "dividend", dividend)
        object.__setattr__(self, "eligible_quantity", quantity)
        object.__setattr__(self, "amount", quantity * dividend.amount_per_share)
        object.__setattr__(self, "entitled_by", entitled_by)
        object.__setattr__(self, "paid_by", paid_by)
        object.__setattr__(self, "paid_at", settled_at)
        object.__setattr__(self, "payment_provenance", payment_provenance)

    @property
    def dividend_id(self) -> DividendId:
        return self.dividend.dividend_id

    @property
    def security_id(self) -> SecurityId:
        return self.dividend.security_id

    @property
    def amount_per_share(self) -> Fraction:
        return self.dividend.amount_per_share

    @property
    def entitled_at(self) -> datetime:
        return self.dividend.entitled_at

    @property
    def provenance(self) -> Provenance:
        return self.dividend.provenance

    @property
    def status(self) -> DividendStatus:
        if self.paid_by is not None:
            return DividendStatus.SETTLED
        return DividendStatus.OUTSTANDING if self.amount > 0 else DividendStatus.NO_ENTITLEMENT

    @property
    def outstanding(self) -> Fraction:
        """The receivable still owed: ``amount`` until settled, then 0."""
        return self.amount if self.paid_by is None else Fraction(0)

    def settled(self, payment: DividendPayment) -> "DividendRecord":
        """This record marked paid by ``payment``."""
        return DividendRecord(
            self.dividend,
            self.eligible_quantity,
            self.entitled_by,
            payment.event_id,
            payment.paid_at,
            payment.provenance,
        )
