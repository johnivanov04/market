"""Small, strict accessors for decoded vendor JSON.

Numbers arrive as ``int`` or ``Decimal`` (the client decodes floats as ``Decimal``), so
economic comparisons never go through binary floating point. Absent keys, ``null``
values and wrongly typed values are kept distinct: none of them is silently converted
into a number, a date or an empty value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal
from enum import Enum, StrEnum
from typing import cast


class Missing(Enum):
    """Not a ``str`` subclass, so ``isinstance(value, str)`` never accepts a marker."""

    ABSENT = "absent"  # the key is not in the record
    NULL = "null"  # the key is present with a null value
    INVALID = "invalid"  # present, but of the wrong type or format


def as_object(value: object) -> Mapping[str, object] | None:
    if isinstance(value, dict):
        return cast(Mapping[str, object], value)
    return None


def as_list(value: object) -> list[object] | None:
    if isinstance(value, list):
        return cast(list[object], value)
    return None


def objects(values: list[object]) -> list[Mapping[str, object]]:
    """The JSON objects in ``values`` (non-objects are reported by callers, not dropped)."""
    return [obj for value in values if (obj := as_object(value)) is not None]


def number(record: Mapping[str, object], key: str) -> Decimal | Missing:
    if key not in record:
        return Missing.ABSENT
    value = record[key]
    if value is None:
        return Missing.NULL
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        return Missing.INVALID
    if isinstance(value, Decimal) and not value.is_finite():
        return Missing.INVALID
    return Decimal(value)


def text(record: Mapping[str, object], key: str) -> str | Missing:
    if key not in record:
        return Missing.ABSENT
    value = record[key]
    if value is None:
        return Missing.NULL
    if not isinstance(value, str):
        return Missing.INVALID
    return value


def flag(record: Mapping[str, object], key: str) -> bool | Missing:
    if key not in record:
        return Missing.ABSENT
    value = record[key]
    if value is None:
        return Missing.NULL
    if not isinstance(value, bool):
        return Missing.INVALID
    return value


_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def calendar_date(record: Mapping[str, object], key: str) -> date | Missing:
    value = text(record, key)
    if isinstance(value, Missing):
        return value
    if not _DATE.fullmatch(value):
        return Missing.INVALID
    try:
        return date.fromisoformat(value)
    except ValueError:
        return Missing.INVALID


def decimal_places(value: Decimal) -> int:
    exponent = value.as_tuple().exponent
    return -exponent if isinstance(exponent, int) and exponent < 0 else 0


class TimestampKind(StrEnum):
    """What a vendor timestamp string can and cannot establish by its form alone."""

    MISSING = "missing"
    DATE_ONLY = "date_only"  # no time of day: cannot order against an intraday decision
    DATETIME_NAIVE = "datetime_naive"  # time of day, but timezone unknown
    DATETIME_WITH_OFFSET = "datetime_with_offset"  # explicit UTC offset
    UNPARSEABLE = "unparseable"


def classify_timestamp(value: object) -> tuple[TimestampKind, datetime | date | None]:
    """Classify a timestamp by form. Never assumes a timezone or a time of day."""
    if value is None:
        return TimestampKind.MISSING, None
    if not isinstance(value, str) or not value.strip():
        return TimestampKind.UNPARSEABLE, None
    candidate = value.strip()
    if _DATE.fullmatch(candidate):
        try:
            return TimestampKind.DATE_ONLY, date.fromisoformat(candidate)
        except ValueError:
            return TimestampKind.UNPARSEABLE, None
    try:
        parsed = datetime.fromisoformat(candidate.replace("Z", "+00:00"))
    except ValueError:
        return TimestampKind.UNPARSEABLE, None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return TimestampKind.DATETIME_NAIVE, parsed
    return TimestampKind.DATETIME_WITH_OFFSET, parsed


def day_of(moment: datetime | date) -> date:
    return moment.date() if isinstance(moment, datetime) else moment
