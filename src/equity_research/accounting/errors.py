"""Errors of the accounting layer.

Every rejection leaves the prior ``PortfolioState`` unchanged: states are immutable, and a
batch of events either applies completely or raises.
"""


class AccountingError(ValueError):
    """Base class for accounting errors."""


class InvalidAccountingInputError(AccountingError):
    """A malformed number, timestamp, identifier or record."""


class InsufficientCashError(AccountingError):
    """An event would make cash negative. Orders are never reduced to fit."""


class InsufficientPositionError(AccountingError):
    """A sale exceeds the quantity held. Short positions are not representable."""


class DuplicateEventError(AccountingError):
    """An event identifier has already been applied, or appears twice in one batch."""


class OutOfOrderEventError(AccountingError):
    """An event is ordered before an event that has already been applied."""


class AmbiguousCorporateActionError(AccountingError):
    """Corporate actions at one timestamp whose combined effect cannot be interpreted
    safely. They are rejected rather than given an invented order or interpretation;
    resolving them requires authoritative normalization upstream."""


class AmbiguousSplitError(AmbiguousCorporateActionError):
    """A second split of one security at one effective timestamp.

    Two such records may be the same corporate action under different identifiers (which
    must not compound) or two genuine actions (which must). Nothing in the records alone
    can tell, and the ratios matching or differing proves neither, so the input is rejected
    rather than given an invented order or interpretation. Resolving it requires
    authoritative normalization upstream.
    """


class DividendError(AccountingError):
    """A cash-dividend lifecycle violation."""


class DuplicateDividendError(DividendError):
    """A normalized dividend's entitlement, or its payment, has already been processed.

    Detected by the normalized ``DividendId``, whatever the accounting-event IDs."""


class DividendConflictError(DividendError):
    """A ``DividendId`` is reused with different terms (security, rate, currency or
    entitlement time) from the dividend already recorded under it."""


class UnknownDividendError(DividendError):
    """A payment references a dividend whose entitlement has not been processed. An
    unknown entitlement is never treated as a zero entitlement."""


class DividendPaymentError(DividendError):
    """A payment that cannot settle the recorded entitlement exactly, e.g. a supplied
    amount that differs from the receivable. Partial payments are unsupported."""


class CorporateActionError(AccountingError):
    """A corporate-action lifecycle violation."""


class DuplicateCorporateActionError(CorporateActionError):
    """A normalized action, its settlement, or a claim's resolution has already been
    processed. Detected by ``ActionId``, whatever the accounting-event IDs."""


class CorporateActionConflictError(CorporateActionError):
    """An ``ActionId`` is reused with different economic terms."""


class UnknownCorporateActionError(CorporateActionError):
    """A settlement or resolution references an action that has not been processed."""


class ConsiderationSettlementError(CorporateActionError):
    """A settlement that cannot settle the recorded consideration exactly (e.g. a supplied
    amount that differs from the receivable). Partial payments are unsupported."""


class ClaimResolutionError(CorporateActionError):
    """A resolution incompatible with its claim: not an unresolved claim, another
    security, or an outcome that does not take effect after the claim."""


class TerminatedSecurityError(CorporateActionError):
    """An event would trade, transform or create shares of a security that a terminal
    action has permanently extinguished."""


class RestrictedSecurityError(CorporateActionError):
    """An event would trade or transform a security frozen by an unresolved terminal
    claim. Only a ``ClaimResolution`` of that claim may change it."""


class ValuationError(AccountingError):
    """A portfolio cannot be valued from the supplied marks."""


class MissingMarkError(ValuationError):
    """A held security has no mark. It is never valued at zero or carried forward."""


class FutureMarkError(ValuationError):
    """A mark is observed after the valuation timestamp."""


class StaleMarkError(ValuationError):
    """A mark is observed before the valuation timestamp. Contemporaneous marks are
    required; no staleness policy exists yet."""


class UnresolvedTerminalOutcomeError(ValuationError):
    """A held security has an unresolved terminal outcome, so no complete NAV exists. It
    is never valued at zero, at its last price, or by an ordinary mark."""

    def __init__(self, message: str, *, security_id: object, action_id: object) -> None:
        super().__init__(message)
        self.security_id = security_id
        self.action_id = action_id
