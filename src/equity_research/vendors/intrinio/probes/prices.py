"""Historical daily price and volume probe.

Validates structure, ordering, duplicates, OHLCV validity, precision, extent and the
relationship between raw and adjusted fields, using exact ``Decimal`` arithmetic. It
never fills, interpolates or deduplicates observations. Weekdays without rows are
reported only as *candidate* gaps: a weekday calendar is not an exchange calendar.
Whether ``open..volume`` are truly unadjusted cannot be proven from the response alone,
so the universe-support assessment stays inconclusive until checked against an
external raw reference.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from itertools import pairwise

from equity_research.vendors.intrinio.artifacts import SavedRetrieval
from equity_research.vendors.intrinio.probes.framework import (
    CheckResult,
    Outcome,
    Parameter,
    PlannedRequest,
    Probe,
    ProbeParameterError,
    date_parameter,
    int_parameter,
)
from equity_research.vendors.intrinio.probes.values import (
    Missing,
    calendar_date,
    decimal_places,
    flag,
    number,
    objects,
    text,
)

PRICE_FIELDS = ("open", "high", "low", "close")
ADJUSTED_FIELDS = ("adj_open", "adj_high", "adj_low", "adj_close")
REQUIRED_FIELDS = ("date", "intraperiod", "frequency", *PRICE_FIELDS, "volume")
NUMERIC_FIELDS = (*PRICE_FIELDS, "volume", *ADJUSTED_FIELDS, "adj_volume")
RATIO_TOLERANCE = Decimal("0.000001")


def plan(params: Mapping[str, str]) -> tuple[PlannedRequest, ...]:
    identifier = params["identifier"]
    page_size = int_parameter(params, "page_size", 1, 10_000)
    max_pages = int_parameter(params, "max_pages", 1, 40)
    window: dict[str, str | int | bool | date] = {}
    start, end = date_parameter(params, "start_date"), date_parameter(params, "end_date")
    if start and end and start > end:
        raise ProbeParameterError("start_date is after end_date")
    if start:
        window["start_date"] = start
    if end:
        window["end_date"] = end
    return (
        PlannedRequest("lookup", "security", identifier, {}, 1, required=False),
        PlannedRequest(
            "prices",
            "security_prices",
            identifier,
            {**window, "frequency": "daily", "page_size": page_size},
            max_pages,
        ),
        PlannedRequest(
            "adjustments",
            "security_adjustments",
            identifier,
            {**window, "page_size": 100},
            5,
            required=False,
        ),
    )


Row = Mapping[str, object]


def _dated(rows: Sequence[Row]) -> list[tuple[date, Row]]:
    return [(d, r) for r in rows if isinstance(d := calendar_date(r, "date"), date)]


def _check_schema(rows: Sequence[Row], total: int) -> CheckResult:
    absent: dict[str, int] = defaultdict(int)
    invalid: dict[str, int] = defaultdict(int)
    for row in rows:
        for name in REQUIRED_FIELDS:
            if name not in row:
                absent[name] += 1
        for name in NUMERIC_FIELDS:
            if number(row, name) is Missing.INVALID:
                invalid[name] += 1
        if calendar_date(row, "date") is Missing.INVALID:
            invalid["date"] += 1
    non_objects = total - len(rows)
    details = (
        [f"field {k} absent in {v} row(s)" for k, v in sorted(absent.items())]
        + [
            f"field {k} has a non-numeric or malformed value in {v} row(s)"
            for k, v in sorted(invalid.items())
        ]
        + ([f"{non_objects} record(s) are not JSON objects"] if non_objects else [])
    )
    if details:
        return CheckResult("prices.schema", Outcome.FAIL, "schema violations", tuple(details))
    if not rows:
        return CheckResult("prices.schema", Outcome.INCONCLUSIVE, "no price rows returned")
    return CheckResult("prices.schema", Outcome.PASS, f"{len(rows)} rows with the expected fields")


def _check_missing_values(rows: Sequence[Row]) -> CheckResult:
    if not rows:
        return CheckResult(
            "prices.missing_values",
            Outcome.INCONCLUSIVE,
            "no rows: an empty response establishes nothing",
        )
    nulls: dict[str, int] = defaultdict(int)
    for row in rows:
        for name in NUMERIC_FIELDS:
            if number(row, name) is Missing.NULL:
                nulls[name] += 1
    if nulls:
        return CheckResult(
            "prices.missing_values",
            Outcome.INCONCLUSIVE,
            f"null values in {len(nulls)} field(s); not filled or inferred",
            tuple(f"{k}: {v} null value(s)" for k, v in sorted(nulls.items())),
        )
    return CheckResult("prices.missing_values", Outcome.PASS, "no null numeric values")


def _check_frequency(rows: Sequence[Row]) -> CheckResult:
    if not rows:
        return CheckResult(
            "prices.frequency",
            Outcome.INCONCLUSIVE,
            "no rows: an empty response establishes nothing",
        )
    wrong = sum(1 for r in rows if text(r, "frequency") not in ("daily",))
    intraperiod = [r for r in rows if flag(r, "intraperiod") is True]
    if wrong:
        return CheckResult(
            "prices.frequency", Outcome.FAIL, f"{wrong} row(s) are not daily observations"
        )
    if intraperiod:
        return CheckResult(
            "prices.frequency",
            Outcome.INCONCLUSIVE,
            f"{len(intraperiod)} intraperiod row(s): unfinished sessions, not official closes",
            tuple(f"intraperiod row dated {text(r, 'date')}" for r in intraperiod),
        )
    return CheckResult("prices.frequency", Outcome.PASS, "all rows daily and final")


def _comparable(row: Row) -> str:
    return json.dumps(row, sort_keys=True, default=str)


def _check_duplicates(dated: Sequence[tuple[date, Row]]) -> CheckResult:
    if not dated:
        return CheckResult(
            "prices.duplicates",
            Outcome.INCONCLUSIVE,
            "no rows: an empty response establishes nothing",
        )
    by_date: dict[date, list[Row]] = defaultdict(list)
    for day, row in dated:
        by_date[day].append(row)
    identical: list[str] = []
    conflicting: list[str] = []
    for day, group in sorted(by_date.items()):
        if len(group) < 2:
            continue
        if len({_comparable(r) for r in group}) == 1:
            identical.append(f"{day}: {len(group)} identical rows (kept, not deduplicated)")
        else:
            conflicting.append(f"{day}: {len(group)} rows with different values")
    if conflicting:
        return CheckResult(
            "prices.duplicates",
            Outcome.FAIL,
            f"{len(conflicting)} session date(s) with conflicting records",
            tuple(conflicting + identical),
        )
    if identical:
        return CheckResult(
            "prices.duplicates",
            Outcome.INCONCLUSIVE,
            f"{len(identical)} session date(s) with duplicate identical records",
            tuple(identical),
        )
    return CheckResult("prices.duplicates", Outcome.PASS, "one record per session date")


def _check_ordering(dated: Sequence[tuple[date, Row]]) -> CheckResult:
    days = [d for d, _ in dated]
    if len(days) < 2:
        return CheckResult("prices.ordering", Outcome.INCONCLUSIVE, "fewer than two rows")
    if all(a <= b for a, b in pairwise(days)):
        direction = "ascending"
    elif all(a >= b for a, b in pairwise(days)):
        direction = "descending"
    else:
        return CheckResult(
            "prices.ordering",
            Outcome.INCONCLUSIVE,
            "rows are not chronologically ordered across pages (ordering is undocumented)",
        )
    return CheckResult("prices.ordering", Outcome.PASS, f"rows are {direction} by date")


def _check_validity(dated: Sequence[tuple[date, Row]]) -> CheckResult:
    problems: list[str] = []
    for day, row in dated:
        for prefix in ("", "adj_"):
            values = {n: number(row, prefix + n) for n in ("open", "high", "low", "close")}
            known = {n: v for n, v in values.items() if isinstance(v, Decimal)}
            for name, value in known.items():
                if value <= 0:
                    problems.append(f"{day}: nonpositive {prefix}{name}")
            if len(known) == 4:
                high, low = known["high"], known["low"]
                if high < max(known.values()) or low > min(known.values()):
                    problems.append(f"{day}: {prefix}high/low inconsistent with open/close")
            volume = number(row, prefix + "volume")
            if isinstance(volume, Decimal) and volume < 0:
                problems.append(f"{day}: negative {prefix}volume")
    if problems:
        return CheckResult(
            "prices.ohlcv_validity",
            Outcome.FAIL,
            f"{len(problems)} invalid price or volume value(s)",
            tuple(problems),
        )
    if not dated:
        return CheckResult("prices.ohlcv_validity", Outcome.INCONCLUSIVE, "no dated rows")
    return CheckResult(
        "prices.ohlcv_validity", Outcome.PASS, "positive prices, valid OHLC ordering, volume >= 0"
    )


def _check_precision(rows: Sequence[Row]) -> CheckResult:
    places: dict[str, int] = {}
    for row in rows:
        for name in NUMERIC_FIELDS:
            value = number(row, name)
            if isinstance(value, Decimal):
                places[name] = max(places.get(name, 0), decimal_places(value))
    if not places:
        return CheckResult("prices.precision", Outcome.INCONCLUSIVE, "no numeric values")
    return CheckResult(
        "prices.precision",
        Outcome.PASS,
        "decimal precision recorded (decoded exactly, no binary floating point)",
        tuple(f"{k}: up to {v} decimal place(s)" for k, v in sorted(places.items())),
    )


def _check_extent(
    dated: Sequence[tuple[date, Row]],
    saved: Mapping[str, SavedRetrieval],
    params: Mapping[str, str],
) -> CheckResult:
    if not dated:
        return CheckResult("prices.extent", Outcome.INCONCLUSIVE, "no dated rows")
    earliest, latest = min(d for d, _ in dated), max(d for d, _ in dated)
    start, end = date_parameter(params, "start_date"), date_parameter(params, "end_date")
    details = [f"earliest {earliest}, latest {latest}, {len(dated)} row(s)"]
    outside = [d for d, _ in dated if (start and d < start) or (end and d > end)]
    if outside:
        return CheckResult(
            "prices.extent",
            Outcome.FAIL,
            f"{len(outside)} row(s) outside the requested date range",
            tuple(details),
        )
    lookup = saved.get("lookup")
    first_listed: date | Missing = Missing.ABSENT
    if lookup is not None and lookup.payloads:
        first_listed = calendar_date(lookup.payloads[0], "first_stock_price")
        details.append(f"lookup first_stock_price: {first_listed}")
    if isinstance(first_listed, date) and (start is None or start <= first_listed):
        if earliest > first_listed:
            return CheckResult(
                "prices.extent",
                Outcome.FAIL,
                "earliest returned row is later than the security's documented first price "
                "(possible truncation, e.g. trial history limits)",
                tuple(details),
            )
        return CheckResult(
            "prices.extent",
            Outcome.PASS,
            "history reaches the documented first price date",
            tuple(details),
        )
    return CheckResult(
        "prices.extent",
        Outcome.INCONCLUSIVE,
        "extent recorded; no documented first-price date to compare against",
        tuple(details),
    )


def _check_session_gaps(dated: Sequence[tuple[date, Row]]) -> CheckResult:
    days = sorted({d for d, _ in dated})
    if len(days) < 2:
        return CheckResult("prices.session_gaps", Outcome.INCONCLUSIVE, "fewer than two dates")
    present = set(days)
    gaps = [
        day
        for offset in range((days[-1] - days[0]).days + 1)
        if (day := days[0] + timedelta(days=offset)).weekday() < 5 and day not in present
    ]
    weekend = [d for d in days if d.weekday() >= 5]
    details = [f"weekday without a row: {d}" for d in gaps] + [
        f"row dated on a weekend: {d}" for d in weekend
    ]
    return CheckResult(
        "prices.session_gaps",
        Outcome.INCONCLUSIVE,
        f"{len(gaps)} weekday(s) without rows and {len(weekend)} weekend row(s). These are "
        "candidate gaps against a weekday calendar, not verified missing exchange sessions",
        tuple(details),
    )


def _adjustment_dates(
    saved: Mapping[str, SavedRetrieval], rows: Sequence[tuple[date, Row]]
) -> set[date] | None:
    dates: set[date] = set()
    for day, row in rows:
        split = number(row, "split_ratio")
        dividend = number(row, "dividend")
        if (isinstance(split, Decimal) and split not in (0, 1)) or (
            isinstance(dividend, Decimal) and dividend != 0
        ):
            dates.add(day)
    adjustments = saved.get("adjustments")
    if adjustments is None and not dates:
        return None
    if adjustments is not None:
        for record in objects(adjustments.records()):
            if isinstance(day := calendar_date(record, "date"), date):
                dates.add(day)
    return dates


def _check_adjustments(
    dated: Sequence[tuple[date, Row]], saved: Mapping[str, SavedRetrieval]
) -> CheckResult:
    series = sorted(
        (d, close, adjusted)
        for d, r in dated
        if isinstance(close := number(r, "close"), Decimal)
        and isinstance(adjusted := number(r, "adj_close"), Decimal)
        and close > 0
    )
    if len(series) < 2:
        return CheckResult(
            "prices.adjustment_consistency", Outcome.INCONCLUSIVE, "too few raw/adjusted pairs"
        )
    known = _adjustment_dates(saved, dated)
    breaks: list[tuple[date, date]] = []
    for (d0, c0, a0), (d1, c1, a1) in pairwise(series):
        r0, r1 = a0 / c0, a1 / c1
        if abs(r1 - r0) > RATIO_TOLERANCE * max(abs(r0), abs(r1)):
            breaks.append((d0, d1))
    identical = all(c == a for _, c, a in series)
    if known is None:
        return CheckResult(
            "prices.adjustment_consistency",
            Outcome.INCONCLUSIVE,
            f"{len(breaks)} adjustment-ratio change(s); adjustment records unavailable",
            tuple(f"ratio changes between {a} and {b}" for a, b in breaks),
        )
    unexplained = [(a, b) for a, b in breaks if not any(a < d <= b for d in known)]
    details = [f"unexplained ratio change between {a} and {b}" for a, b in unexplained]
    if identical:
        details.append(
            "close equals adj_close on every row: raw and adjusted are indistinguishable here"
        )
    if unexplained:
        return CheckResult(
            "prices.adjustment_consistency",
            Outcome.INCONCLUSIVE,
            f"{len(unexplained)} adjusted/raw ratio change(s) without an adjustment record",
            tuple(details),
        )
    return CheckResult(
        "prices.adjustment_consistency",
        Outcome.PASS,
        f"{len(breaks)} ratio change(s), each matched by an adjustment record",
        tuple(details),
    )


def _check_universe_support(dated: Sequence[tuple[date, Row]]) -> CheckResult:
    complete_rows = [
        r
        for _, r in dated
        if all(isinstance(number(r, n), Decimal) for n in ("open", "close", "volume"))
        and flag(r, "intraperiod") is False
    ]
    sessions = len({d for d, _ in dated})
    details = (
        f"rows with numeric open, close and volume (not intraperiod): {len(complete_rows)}",
        f"distinct session dates: {sessions} (252 needed for prior history; 60 for the "
        "median dollar volume)",
        "dollar volume = close x volume is computable exactly in Decimal for those rows",
        "next-session open: present as 'open' on following rows",
        "$5 and $20M thresholds require that close and volume are unadjusted: not "
        "established from the response alone",
    )
    return CheckResult(
        "prices.universe_support",
        Outcome.INCONCLUSIVE,
        "fields needed for the price, liquidity, history and execution rules are present "
        "or absent as listed; raw-ness and exchange sessions still need verification",
        details,
    )


def analyze(saved: Mapping[str, SavedRetrieval], params: Mapping[str, str]) -> list[CheckResult]:
    retrieval = saved.get("prices")
    if retrieval is None:
        return [CheckResult("prices.schema", Outcome.INCONCLUSIVE, "price retrieval not completed")]
    records = retrieval.records()
    rows = objects(records)
    dated = _dated(rows)
    return [
        _check_schema(rows, len(records)),
        _check_missing_values(rows),
        _check_frequency(rows),
        _check_duplicates(dated),
        _check_ordering(dated),
        _check_validity(dated),
        _check_precision(rows),
        _check_extent(dated, saved, params),
        _check_session_gaps(dated),
        _check_adjustments(dated, saved),
        _check_universe_support(dated),
    ]


PROBE = Probe(
    probe_id="prices.daily",
    title="Historical daily prices and volume",
    purpose=(
        "Assess daily OHLCV structure, validity, extent and raw/adjusted semantics for one "
        "security, and whether the fields could support the universe price, liquidity, "
        "history and next-open execution rules."
    ),
    endpoints=("security", "security_prices", "security_adjustments"),
    parameters=(
        Parameter("identifier", "ticker, FIGI or vendor id", required=True),
        Parameter("start_date", "first date (YYYY-MM-DD)"),
        Parameter("end_date", "last date (YYYY-MM-DD)"),
        Parameter("page_size", "rows per page (documented maximum 10000)", default="100"),
        Parameter("max_pages", "page limit for the price retrieval", default="20"),
    ),
    checks=(
        ("prices.schema", "required fields present and numeric"),
        ("prices.missing_values", "null values are reported, never filled"),
        ("prices.frequency", "daily, final (not intraperiod) observations"),
        ("prices.duplicates", "one record per session date; conflicts reported"),
        ("prices.ordering", "chronological ordering across pages"),
        ("prices.ohlcv_validity", "positive prices, consistent OHLC, nonnegative volume"),
        ("prices.precision", "decimal precision of each field"),
        ("prices.extent", "earliest and latest observations versus documented extents"),
        ("prices.session_gaps", "candidate gaps against a weekday calendar"),
        ("prices.adjustment_consistency", "adjusted/raw ratio changes match adjustments"),
        ("prices.universe_support", "fields needed for universe and execution rules"),
    ),
    uncertainties=(
        "Whether open/high/low/close/volume are unadjusted is not established by the "
        "response alone; it needs an external raw reference.",
        "The price date is documented as a calendar date; it is treated as the exchange "
        "session date only after verification against an exchange calendar.",
        "Sort order and page stability are undocumented.",
    ),
    planner=plan,
    analysis=analyze,
    max_requests=50,
)
