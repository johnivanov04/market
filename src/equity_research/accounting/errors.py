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


class AmbiguousSplitError(AccountingError):
    """A second split of one security at one effective timestamp.

    Two such records may be the same corporate action under different identifiers (which
    must not compound) or two genuine actions (which must). Nothing in the records alone
    can tell, and the ratios matching or differing proves neither, so the input is rejected
    rather than given an invented order or interpretation. Resolving it requires
    authoritative normalization upstream.
    """


class ValuationError(AccountingError):
    """A portfolio cannot be valued from the supplied marks."""


class MissingMarkError(ValuationError):
    """A held security has no mark. It is never valued at zero or carried forward."""


class FutureMarkError(ValuationError):
    """A mark is observed after the valuation timestamp."""


class StaleMarkError(ValuationError):
    """A mark is observed before the valuation timestamp. Contemporaneous marks are
    required; no staleness policy exists yet."""
