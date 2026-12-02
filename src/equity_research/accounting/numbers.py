"""Exact numbers for accounting.

**Representation.** Every quantity, price, cash amount and cost is held as an exact rational
(``fractions.Fraction``). The reasons:

* A 1-for-3 reverse split turns 100 shares into 100/3 shares. A ``Decimal`` would have to
  round (silently changing holdings) or fail (forbidding the split). A rational keeps the
  quantity exact, so splitting and then applying the inverse split restores the original
  holding exactly.
* Sums, products and the basis-point cost rule are exact, so invariants such as
  "NAV = cash + sum of holdings" and "costs are deducted exactly once" hold with
  equality, not within a tolerance.
* Results do not depend on any ``decimal`` context (precision, rounding, traps) that a
  caller may have set.

**Inputs** are accepted as ``int``, finite ``decimal.Decimal`` or ``Fraction``. Each is
converted exactly. ``float`` is rejected, because binary floating point cannot represent
amounts like 0.1 exactly. ``bool``, strings, NaN and infinities are rejected too.

**Rounding** happens only in ``to_decimal``, an explicit presentation step (round half to
even, computed exactly). Accounting arithmetic never rounds. Fractional shares are allowed
as a research abstraction; no broker is assumed to support them.
"""

from datetime import datetime
from decimal import ROUND_HALF_EVEN, Context, Decimal, Inexact, localcontext
from fractions import Fraction

from equity_research.accounting.errors import InvalidAccountingInputError
from equity_research.calendar.instants import utc_instant

type ExactInput = int | Decimal | Fraction
"""Accepted numeric input types. Never ``float``."""


def exact(value: object, *, name: str) -> Fraction:
    """Convert ``value`` exactly to a ``Fraction``, rejecting floats and non-finite values."""
    if isinstance(value, bool):
        raise InvalidAccountingInputError(f"{name} must be a number, got bool")
    if isinstance(value, Fraction | int):
        return Fraction(value)
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise InvalidAccountingInputError(f"{name} must be finite, got {value}")
        return Fraction(value)
    if isinstance(value, float):
        raise InvalidAccountingInputError(
            f"{name} must be int, Decimal or Fraction, not float (binary floating point is "
            "not exact)"
        )
    raise InvalidAccountingInputError(
        f"{name} must be int, Decimal or Fraction, got {type(value).__name__}"
    )


def positive(value: object, *, name: str) -> Fraction:
    number = exact(value, name=name)
    if number <= 0:
        raise InvalidAccountingInputError(f"{name} must be positive, got {number}")
    return number


def nonnegative(value: object, *, name: str) -> Fraction:
    number = exact(value, name=name)
    if number < 0:
        raise InvalidAccountingInputError(f"{name} must be nonnegative, got {number}")
    return number


def aware_instant(value: object, *, name: str) -> datetime:
    """A timezone-aware, unambiguous timestamp normalized to UTC (calendar-layer rules)."""
    try:
        return utc_instant(value, name=name)
    except (TypeError, ValueError) as error:
        raise InvalidAccountingInputError(str(error)) from error


def to_decimal(value: Fraction, quantum: Decimal) -> Decimal:
    """Present an exact amount as a ``Decimal`` rounded to ``quantum`` (e.g.
    ``Decimal("0.01")``), rounding half to even.

    The rounding is exact integer arithmetic (``Fraction.__round__``). The final scaling
    uses a private context large enough that it cannot round, so the result does not depend
    on the caller's ``decimal`` context. This is for reporting only: the result must never
    be fed back into accounting as if it were the exact amount.
    """
    amount = exact(value, name="value")
    step = positive(quantum, name="quantum")
    units = round(amount / step)  # half to even, exact
    digits = len(str(abs(units))) + len(quantum.as_tuple().digits) + 2
    with localcontext(Context(prec=digits, rounding=ROUND_HALF_EVEN, traps=[Inexact])):
        return Decimal(units) * quantum
