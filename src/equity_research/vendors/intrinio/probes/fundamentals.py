"""Fundamentals and historical-availability evidence probe.

Separates fiscal period end, filing date, SEC acceptance time, first-calculable time,
vendor update time and retrieval time, and reports what each timestamp's *form* can
establish. It never creates ``KnownAt`` values and never labels any timestamp as
``ACTUAL`` availability: at most a timestamp with an explicit UTC offset becomes a
*candidate* that still needs empirical verification (for example against SEC
acceptance times). A fiscal period end is never treated as an availability time.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta

from equity_research.vendors.intrinio.artifacts import SavedRetrieval
from equity_research.vendors.intrinio.probes.framework import (
    CheckResult,
    Outcome,
    Parameter,
    PlannedRequest,
    Probe,
    ProbeParameterError,
    int_parameter,
)
from equity_research.vendors.intrinio.probes.values import (
    Missing,
    TimestampKind,
    calendar_date,
    classify_timestamp,
    day_of,
    flag,
    number,
    objects,
    text,
)

AVAILABILITY_FIELDS = ("filing_date", "accepted_date", "first_calculable")
OTHER_TIME_FIELDS = ("updated_date", "earnings_disclosed_at")
STATEMENT_CODES = (
    "income_statement",
    "balance_sheet_statement",
    "cash_flow_statement",
    "calculations",
)
Record = Mapping[str, object]


def _split(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def _decisions(params: Mapping[str, str]) -> list[datetime]:
    decisions: list[datetime] = []
    for item in _split(params.get("decision_times")):
        try:
            moment = datetime.fromisoformat(item.replace("Z", "+00:00"))
        except ValueError:
            raise ProbeParameterError("decision_times must be ISO datetimes") from None
        if moment.tzinfo is None:
            raise ProbeParameterError("decision_times need an explicit UTC offset")
        decisions.append(moment)
    return decisions


def plan(params: Mapping[str, str]) -> tuple[PlannedRequest, ...]:
    company = params["company"]
    statement = params["statement_code"]
    if statement not in STATEMENT_CODES:
        raise ProbeParameterError(f"statement_code must be one of {STATEMENT_CODES}")
    _decisions(params)
    query: dict[str, str | int | bool | date] = {"statement_code": statement, "page_size": 100}
    if params.get("fiscal_year"):
        query["fiscal_year"] = int_parameter(params, "fiscal_year", 1990, 2100)
    requests = [
        PlannedRequest(
            "fundamentals_reported",
            "company_fundamentals",
            company,
            {**query, "fundamental_type": "reported"},
            5,
        ),
        PlannedRequest(
            "fundamentals_restated",
            "company_fundamentals",
            company,
            {**query, "fundamental_type": "restated"},
            5,
        ),
        PlannedRequest("fundamentals_all", "company_fundamentals", company, query, 5),
        PlannedRequest(
            "filings", "company_filings", company, {"page_size": 100}, 5, required=False
        ),
    ]
    for index, identifier in enumerate(_split(params.get("fundamental_ids")), start=1):
        requests.append(
            PlannedRequest(f"fundamental_{index}", "fundamental", identifier, {}, 1, required=False)
        )
        requests.append(
            PlannedRequest(
                f"reported_financials_{index}",
                "fundamental_reported_financials",
                identifier,
                {},
                3,
                required=False,
            )
        )
    return tuple(requests)


def _fundamentals(saved: Mapping[str, SavedRetrieval]) -> list[tuple[str, Record]]:
    found: list[tuple[str, Record]] = []
    for label in sorted(saved):
        if saved[label].endpoint.key in ("company_fundamentals", "fundamental"):
            found.extend((label, r) for r in objects(saved[label].records()))
    return found


def _distinct(records: Sequence[tuple[str, Record]]) -> list[tuple[str, Record]]:
    """One entry per fundamental id. Overlapping queries return the same record more
    than once; counts are per record, while the retrievals themselves stay untouched."""
    seen: set[str] = set()
    distinct: list[tuple[str, Record]] = []
    for label, record in records:
        identifier = text(record, "id")
        key = identifier if isinstance(identifier, str) else f"{label}:{len(distinct)}"
        if key not in seen:
            seen.add(key)
            distinct.append((label, record))
    return distinct


def _filings(saved: Mapping[str, SavedRetrieval]) -> list[Record]:
    retrieval = saved.get("filings")
    return [] if retrieval is None else objects(retrieval.records())


def _check_schema(records: Sequence[tuple[str, Record]]) -> CheckResult:
    required = ("id", "statement_code", "fiscal_year", "fiscal_period", "end_date", "filing_date")
    absent: dict[str, int] = defaultdict(int)
    for _, record in records:
        for name in required:
            if name not in record:
                absent[name] += 1
    if not records:
        return CheckResult("fundamentals.schema", Outcome.INCONCLUSIVE, "no fundamentals")
    if absent:
        return CheckResult(
            "fundamentals.schema",
            Outcome.FAIL,
            f"{len(absent)} required field(s) absent",
            tuple(f"{k} absent in {v} record(s)" for k, v in sorted(absent.items())),
        )
    return CheckResult(
        "fundamentals.schema", Outcome.PASS, f"{len(records)} fundamental record(s) well formed"
    )


def _check_timestamps(
    records: Sequence[tuple[str, Record]], filings: Sequence[Record]
) -> CheckResult:
    if not records:
        return CheckResult(
            "fundamentals.timestamp_semantics", Outcome.INCONCLUSIVE, "no fundamentals"
        )
    counts: dict[str, dict[TimestampKind, int]] = defaultdict(lambda: defaultdict(int))
    impossible: list[str] = []
    for _, record in records:
        end = calendar_date(record, "end_date")
        for name in (*AVAILABILITY_FIELDS, *OTHER_TIME_FIELDS):
            if name not in record:
                continue
            kind, parsed = classify_timestamp(record[name])
            counts[name][kind] += 1
            if (
                name in AVAILABILITY_FIELDS
                and isinstance(end, date)
                and parsed is not None
                and day_of(parsed) < end
            ):
                impossible.append(
                    f"{text(record, 'id')}: {name} {record[name]} precedes period end {end}"
                )
    for filing in filings:
        if "accepted_date" in filing:
            kind, _ = classify_timestamp(filing["accepted_date"])
            counts["filing.accepted_date"][kind] += 1
    details = tuple(
        f"{name}: " + ", ".join(f"{k.value}={v}" for k, v in sorted(kinds.items()))
        for name, kinds in sorted(counts.items())
    )
    if impossible:
        return CheckResult(
            "fundamentals.timestamp_semantics",
            Outcome.FAIL,
            f"{len(impossible)} availability timestamp(s) before the fiscal period end",
            details + tuple(impossible),
        )
    availability = [
        kinds
        for name, kinds in counts.items()
        if name in AVAILABILITY_FIELDS or name == "filing.accepted_date"
    ]
    if not any(
        kinds.get(kind, 0)
        for kinds in availability
        for kind in (
            TimestampKind.DATE_ONLY,
            TimestampKind.DATETIME_NAIVE,
            TimestampKind.DATETIME_WITH_OFFSET,
        )
    ):
        return CheckResult(
            "fundamentals.timestamp_semantics",
            Outcome.UNSUPPORTED,
            "no publication or filing time available; only the fiscal period end is known, "
            "which is never an availability time",
            details,
        )
    with_offset = any(k.get(TimestampKind.DATETIME_WITH_OFFSET, 0) for k in availability)
    return CheckResult(
        "fundamentals.timestamp_semantics",
        Outcome.INCONCLUSIVE,
        (
            "some availability timestamps carry an explicit offset: candidates for a "
            "conservative bound after empirical verification, never ACTUAL by form alone"
            if with_offset
            else "availability timestamps lack a time of day or a timezone; they cannot "
            "order filings against intraday decisions"
        ),
        details,
    )


def _check_decisions(
    records: Sequence[tuple[str, Record]], params: Mapping[str, str]
) -> CheckResult:
    decisions = _decisions(params)
    if not decisions:
        return CheckResult(
            "fundamentals.period_end_leakage",
            Outcome.INCONCLUSIVE,
            "no decision_times supplied; leakage illustration not evaluated",
        )
    if not records:
        return CheckResult(
            "fundamentals.period_end_leakage", Outcome.INCONCLUSIVE, "no fundamentals"
        )
    leaks: list[str] = []
    undecidable: list[str] = []
    for _, record in records:
        end = calendar_date(record, "end_date")
        kind, filed = classify_timestamp(record.get("filing_date"))
        if not isinstance(end, date):
            continue
        for decision in decisions:
            if end > decision.date():
                continue
            if kind is not TimestampKind.DATETIME_WITH_OFFSET or not isinstance(filed, datetime):
                # Without a time and timezone, only a gap of two calendar days orders safely.
                if filed is None or day_of(filed) > decision.date() - timedelta(days=2):
                    undecidable.append(f"{text(record, 'id')} vs decision {decision.isoformat()}")
                continue
            if filed > decision:
                leaks.append(
                    f"{text(record, 'id')}: period ended {end} before decision "
                    f"{decision.isoformat()} but filed after it"
                )
    details = tuple(leaks + [f"cannot order: {u}" for u in undecidable])
    if undecidable:
        return CheckResult(
            "fundamentals.period_end_leakage",
            Outcome.INCONCLUSIVE,
            f"{len(leaks)} record(s) would leak if period end were used; {len(undecidable)} "
            "cannot be ordered against the decision",
            details,
        )
    return CheckResult(
        "fundamentals.period_end_leakage",
        Outcome.PASS,
        f"{len(leaks)} record(s) ended before a decision but were filed after it; these "
        "are excluded by filing time and would leak if period end were used",
        details,
    )


def _group_key(record: Record) -> tuple[str, str, str, str]:
    year = number(record, "fiscal_year")
    return (
        str(text(record, "statement_code")),
        str(year if not isinstance(year, Missing) else "?"),
        str(text(record, "fiscal_period")),
        str(text(record, "type")),
    )


def _check_revisions(saved: Mapping[str, SavedRetrieval]) -> CheckResult:
    groups: dict[tuple[str, str, str, str], dict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    latest: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    for label, record in _fundamentals(saved):
        identifier = text(record, "id")
        if not isinstance(identifier, str):
            continue
        key = _group_key(record)
        groups[key][label].add(identifier)
        if flag(record, "is_latest") is True:
            latest[key].add(identifier)
    conflicts = [
        f"period {key}: {len(ids)} records flagged is_latest"
        for key, ids in latest.items()
        if len(ids) > 1
    ]
    restated = {k: v for k, v in groups.items() if v.get("fundamentals_restated")}
    without_original = [
        f"period {key}: restated record(s) without a retrieved as-reported record"
        for key, labels in restated.items()
        if not labels.get("fundamentals_reported")
    ]
    retained = [
        f"period {key}: as-reported {sorted(labels['fundamentals_reported'])} and restated "
        f"{sorted(labels['fundamentals_restated'])} both present"
        for key, labels in restated.items()
        if labels.get("fundamentals_reported")
    ]
    details = tuple(conflicts + without_original + retained)
    if conflicts:
        return CheckResult(
            "fundamentals.revisions",
            Outcome.FAIL,
            f"{len(conflicts)} period(s) with conflicting latest flags",
            details,
        )
    if not restated:
        return CheckResult(
            "fundamentals.revisions",
            Outcome.INCONCLUSIVE,
            "no restated records in the sample; retention of originals is untested",
            details,
        )
    if without_original:
        return CheckResult(
            "fundamentals.revisions",
            Outcome.INCONCLUSIVE,
            f"{len(without_original)} restated period(s) without an as-reported original",
            details,
        )
    return CheckResult(
        "fundamentals.revisions",
        Outcome.PASS,
        f"{len(retained)} restated period(s) retain an as-reported original",
        details,
    )


def _check_current_values(records: Sequence[tuple[str, Record]]) -> CheckResult:
    modified: list[str] = []
    latest_flags = 0
    for _, record in records:
        if "is_latest" in record:
            latest_flags += 1
        _, filed = classify_timestamp(record.get("filing_date"))
        _, updated = classify_timestamp(record.get("updated_date"))
        if filed is not None and updated is not None and day_of(updated) > day_of(filed):
            modified.append(
                f"{text(record, 'id')}: updated {day_of(updated)} after filing {day_of(filed)}"
            )
    details = tuple(modified)
    if not records:
        return CheckResult("fundamentals.current_values", Outcome.INCONCLUSIVE, "no fundamentals")
    return CheckResult(
        "fundamentals.current_values",
        Outcome.INCONCLUSIVE,
        f"{len(modified)} record(s) updated after filing; {latest_flags} carry is_latest, "
        "which reflects today's state and is look-ahead if used historically",
        details,
    )


def analyze(saved: Mapping[str, SavedRetrieval], params: Mapping[str, str]) -> list[CheckResult]:
    records = _fundamentals(saved)
    distinct = _distinct(records)
    return [
        _check_schema(records),
        _check_timestamps(distinct, _filings(saved)),
        _check_decisions(distinct, params),
        _check_revisions(saved),
        _check_current_values(distinct),
    ]


PROBE = Probe(
    probe_id="fundamentals.availability",
    title="Fundamentals timestamps, revisions and historical availability",
    purpose=(
        "Determine which timestamps could establish when fundamental values became "
        "available, and whether originally reported values survive restatements."
    ),
    endpoints=("company_fundamentals", "company_filings", "fundamental"),
    parameters=(
        Parameter("company", "ticker, CIK, LEI or vendor company id", required=True),
        Parameter("statement_code", "statement to sample", default="income_statement"),
        Parameter("fiscal_year", "optional fiscal year filter"),
        Parameter("fundamental_ids", "optional comma-separated fundamental ids to look up"),
        Parameter("decision_times", "optional comma-separated ISO datetimes with UTC offsets"),
    ),
    checks=(
        ("fundamentals.schema", "records carry period and filing fields"),
        ("fundamentals.timestamp_semantics", "what each timestamp's form can establish"),
        ("fundamentals.period_end_leakage", "period end is never availability"),
        ("fundamentals.revisions", "originals retained after restatement"),
        ("fundamentals.current_values", "current values presented as history"),
    ),
    uncertainties=(
        "Timestamp formats and timezones are undocumented.",
        "Whether a restatement overwrites the original record is undocumented.",
        "Retrieval time is never availability time.",
    ),
    planner=plan,
    analysis=analyze,
    max_requests=40,
)
