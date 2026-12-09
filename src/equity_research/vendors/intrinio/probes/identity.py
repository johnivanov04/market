"""Security identity and reference-data probe.

Collects evidence about whether vendor records can support a point-in-time identity
policy. It never treats a ticker as an identity, never treats present-day
classifications as historical ones, and never maps vendor IDs to internal
``SecurityId`` values: that policy belongs to the future normalization stage.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date

from equity_research.vendors.intrinio.artifacts import SavedRetrieval
from equity_research.vendors.intrinio.probes.framework import (
    CheckResult,
    Outcome,
    Parameter,
    PlannedRequest,
    Probe,
)
from equity_research.vendors.intrinio.probes.values import (
    Missing,
    calendar_date,
    objects,
    text,
)

_CONSISTENCY_FIELDS = ("company_id", "share_class_figi", "composite_figi", "code")
_CURRENT_STATE_FIELDS = (
    "code",
    "security_code",
    "exchange_mic",
    "listing_exchange_mic",
    "active",
    "delisted",
    "primary_listing",
    "primary_security",
)


def _split_list(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def plan(params: Mapping[str, str]) -> tuple[PlannedRequest, ...]:
    ticker = params["ticker"]
    requests = [
        PlannedRequest("history_by_ticker", "security_history_by_ticker", ticker, {}, 1),
        PlannedRequest(
            "securities_by_ticker",
            "securities",
            None,
            {"ticker": ticker, "include_non_figi": True, "page_size": 100},
            5,
        ),
        PlannedRequest(
            "delisted_by_ticker",
            "securities",
            None,
            {"ticker": ticker, "delisted": True, "include_non_figi": True, "page_size": 100},
            5,
        ),
    ]
    for index, identifier in enumerate(_split_list(params.get("identifiers")), start=1):
        requests.append(
            PlannedRequest(f"lookup_{index}", "security", identifier, {}, 1, required=False)
        )
        requests.append(
            PlannedRequest(
                f"history_{index}",
                "security_history_by_identifier",
                identifier,
                {},
                1,
                required=False,
            )
        )
    return tuple(requests)


def _records(saved: Mapping[str, SavedRetrieval]) -> list[tuple[str, Mapping[str, object]]]:
    found: list[tuple[str, Mapping[str, object]]] = []
    for label in sorted(saved):
        for record in objects(saved[label].records()):
            found.append((label, record))
    return found


def _check_ids_present(records: Sequence[tuple[str, Mapping[str, object]]]) -> CheckResult:
    missing = [label for label, r in records if isinstance(text(r, "id"), Missing)]
    if not records:
        return CheckResult("identity.ids_present", Outcome.INCONCLUSIVE, "no records retrieved")
    if missing:
        return CheckResult(
            "identity.ids_present",
            Outcome.FAIL,
            f"{len(missing)} of {len(records)} records lack a security id",
            tuple(f"record without id in {label}" for label in missing),
        )
    return CheckResult(
        "identity.ids_present", Outcome.PASS, f"all {len(records)} records carry a security id"
    )


def _check_ids_consistent(records: Sequence[tuple[str, Mapping[str, object]]]) -> CheckResult:
    by_id: dict[str, list[tuple[str, Mapping[str, object]]]] = defaultdict(list)
    for label, record in records:
        identifier = text(record, "id")
        if isinstance(identifier, str):
            by_id[identifier].append((label, record))
    conflicts: list[str] = []
    duplicates = 0
    for identifier, group in sorted(by_id.items()):
        within: dict[str, int] = defaultdict(int)
        for label, _ in group:
            within[label] += 1
        duplicates += sum(count - 1 for count in within.values())
        for name in _CONSISTENCY_FIELDS:
            values = {v for _, r in group if isinstance(v := text(r, name), str)}
            if len(values) > 1:
                conflicts.append(f"id {identifier}: conflicting {name} values {sorted(values)}")
    details = tuple(conflicts) + (
        (f"{duplicates} duplicate record(s) of the same id within one retrieval (kept)",)
        if duplicates
        else ()
    )
    if conflicts:
        return CheckResult(
            "identity.ids_consistent",
            Outcome.FAIL,
            f"{len(conflicts)} conflicting attribute(s) for the same security id",
            details,
        )
    if not by_id:
        return CheckResult("identity.ids_consistent", Outcome.INCONCLUSIVE, "no security ids")
    outcome = Outcome.INCONCLUSIVE if duplicates else Outcome.PASS
    summary = (
        f"{duplicates} duplicate record(s) within a retrieval"
        if duplicates
        else f"{len(by_id)} distinct ids with consistent attributes"
    )
    return CheckResult("identity.ids_consistent", outcome, summary, details)


_Span = tuple[date | Missing, date | Missing, Mapping[str, object]]
_HISTORY_ENDPOINTS = ("security_history_by_ticker", "security_history_by_identifier")


def _ranges(
    saved: Mapping[str, SavedRetrieval], labels: Sequence[str] | None = None
) -> dict[str, list[_Span]]:
    ranges: dict[str, list[_Span]] = defaultdict(list)
    for label, retrieval in saved.items():
        if retrieval.endpoint.key not in _HISTORY_ENDPOINTS:
            continue
        if labels is not None and label not in labels:
            continue
        for record in objects(retrieval.records()):
            identifier = text(record, "id")
            if isinstance(identifier, str):
                ranges[identifier].append(
                    (
                        calendar_date(record, "first_price_date"),
                        calendar_date(record, "last_price_date"),
                        record,
                    )
                )
    return ranges


def _check_history_dates(saved: Mapping[str, SavedRetrieval]) -> CheckResult:
    if "history_by_ticker" not in saved:
        return CheckResult(
            "identity.history_dates", Outcome.INCONCLUSIVE, "ticker history not retrieved"
        )
    invalid: list[str] = []
    missing = 0
    rows = 0
    for identifier, entries in sorted(_ranges(saved).items()):
        for first, last, _ in entries:
            rows += 1
            if isinstance(first, Missing) or isinstance(last, Missing):
                missing += 1
            elif first > last:
                invalid.append(f"id {identifier}: first_price_date {first} after {last}")
    if invalid:
        return CheckResult(
            "identity.history_dates",
            Outcome.FAIL,
            f"{len(invalid)} history row(s) with first date after last date",
            tuple(invalid),
        )
    if missing or not rows:
        return CheckResult(
            "identity.history_dates",
            Outcome.INCONCLUSIVE,
            f"{missing} of {rows} history row(s) lack price-date bounds",
        )
    return CheckResult(
        "identity.history_dates",
        Outcome.PASS,
        f"{rows} history row(s) with ordered price-date bounds (price extents, not ticker "
        "effective dates)",
    )


def _check_ticker_ambiguity(saved: Mapping[str, SavedRetrieval]) -> CheckResult:
    # Only the ticker's own history: per-identifier histories list other tickers too.
    ranges = _ranges(saved, ["history_by_ticker"])
    if not ranges:
        return CheckResult(
            "identity.ticker_ambiguity", Outcome.INCONCLUSIVE, "no ticker history rows"
        )
    spans: list[tuple[str, date, date, str | Missing]] = []
    unbounded: list[str] = []
    for identifier, entries in sorted(ranges.items()):
        for first, last, record in entries:
            if isinstance(first, date) and isinstance(last, date):
                spans.append((identifier, first, last, text(record, "composite_figi")))
            else:
                unbounded.append(identifier)
    details: list[str] = []
    conflicts: list[str] = []
    for i, (a_id, a_first, a_last, a_figi) in enumerate(spans):
        for b_id, b_first, b_last, b_figi in spans[i + 1 :]:
            if a_id == b_id:
                continue
            overlap = a_first <= b_last and b_first <= a_last
            if not overlap:
                details.append(
                    f"ticker reuse candidate: {a_id} [{a_first}..{a_last}] and "
                    f"{b_id} [{b_first}..{b_last}] are distinct ids over disjoint periods"
                )
            elif isinstance(a_figi, str) and a_figi == b_figi:
                conflicts.append(
                    f"ids {a_id} and {b_id} share composite_figi {a_figi} over overlapping periods"
                )
            else:
                details.append(
                    f"concurrent ids {a_id} and {b_id} share the ticker (share classes or "
                    "venues; requires review)"
                )
    if conflicts:
        return CheckResult(
            "identity.ticker_ambiguity",
            Outcome.FAIL,
            f"{len(conflicts)} conflicting mapping(s): one instrument under several ids",
            tuple(conflicts + details),
        )
    if unbounded or any(d.startswith("concurrent") for d in details):
        return CheckResult(
            "identity.ticker_ambiguity",
            Outcome.INCONCLUSIVE,
            f"{len(set(ranges))} id(s) for the ticker; some periods unbounded or concurrent",
            tuple(details + [f"id {i} lacks price-date bounds" for i in sorted(set(unbounded))]),
        )
    return CheckResult(
        "identity.ticker_ambiguity",
        Outcome.PASS,
        f"{len(set(ranges))} id(s) for the ticker, separated by disjoint price-date periods",
        tuple(details),
    )


def _check_issuer_vs_security(records: Sequence[tuple[str, Mapping[str, object]]]) -> CheckResult:
    securities_by_company: dict[str, set[str]] = defaultdict(set)
    without_company = 0
    for _, record in records:
        identifier = text(record, "id")
        company = text(record, "company_id")
        if not isinstance(identifier, str):
            continue
        if isinstance(company, str):
            securities_by_company[company].add(identifier)
        elif record.keys() & {"company_id"}:
            without_company += 1
    if not securities_by_company:
        return CheckResult(
            "identity.issuer_vs_security",
            Outcome.INCONCLUSIVE,
            "no records carry a company (issuer) id",
        )
    multi = {c: s for c, s in securities_by_company.items() if len(s) > 1}
    details = tuple(
        f"company {c}: {len(s)} securities {sorted(s)}" for c, s in sorted(multi.items())
    )
    outcome = Outcome.INCONCLUSIVE if without_company else Outcome.PASS
    return CheckResult(
        "identity.issuer_vs_security",
        outcome,
        f"issuer and security ids are distinct fields; {len(multi)} issuer(s) with several "
        f"securities; {without_company} record(s) with a null company id",
        details,
    )


def _check_historical_classification(
    records: Sequence[tuple[str, Mapping[str, object]]],
) -> CheckResult:
    seen = sorted({name for _, r in records for name in _CURRENT_STATE_FIELDS if name in r})
    dated = sorted(
        {name for _, r in records for name in r if name.endswith(("_effective_date", "_as_of"))}
    )
    if dated:
        return CheckResult(
            "identity.historical_classification",
            Outcome.INCONCLUSIVE,
            "records carry dated classification fields that need verification",
            tuple(f"dated field present: {name}" for name in dated),
        )
    return CheckResult(
        "identity.historical_classification",
        Outcome.UNSUPPORTED,
        "classification and listing fields are present-day values without effective dates; "
        "no point-in-time classification evidence",
        tuple(f"current-state field: {name}" for name in seen),
    )


def _check_delisted_discovery(saved: Mapping[str, SavedRetrieval]) -> CheckResult:
    retrieval = saved.get("delisted_by_ticker")
    if retrieval is None:
        return CheckResult(
            "identity.delisted_discovery", Outcome.INCONCLUSIVE, "delisted query not completed"
        )
    count = len(objects(retrieval.records()))
    if count == 0:
        return CheckResult(
            "identity.delisted_discovery",
            Outcome.INCONCLUSIVE,
            "no delisted securities returned for this ticker; absence is not proof of "
            "coverage or of no delisting",
        )
    return CheckResult(
        "identity.delisted_discovery",
        Outcome.PASS,
        f"{count} delisted security record(s) discoverable for this ticker",
    )


def analyze(saved: Mapping[str, SavedRetrieval], params: Mapping[str, str]) -> list[CheckResult]:
    records = _records(saved)
    return [
        _check_ids_present(records),
        _check_ids_consistent(records),
        _check_history_dates(saved),
        _check_ticker_ambiguity(saved),
        _check_issuer_vs_security(records),
        _check_historical_classification(records),
        _check_delisted_discovery(saved),
    ]


PROBE = Probe(
    probe_id="identity.reference",
    title="Security identity and reference data",
    purpose=(
        "Assess whether vendor ids, issuer ids, ticker histories and delisted records can "
        "support a point-in-time identity policy, without assuming that a ticker is an "
        "identity or that current classifications are historical."
    ),
    endpoints=(
        "security_history_by_ticker",
        "securities",
        "security",
        "security_history_by_identifier",
    ),
    parameters=(
        Parameter("ticker", "ticker symbol to investigate", required=True),
        Parameter("identifiers", "optional comma-separated vendor ids or FIGIs to look up"),
    ),
    checks=(
        ("identity.ids_present", "every record carries a security id"),
        ("identity.ids_consistent", "one id never carries conflicting issuer/FIGI/code values"),
        ("identity.history_dates", "ticker-history rows have ordered price-date bounds"),
        ("identity.ticker_ambiguity", "ticker reuse and concurrent ids are distinguishable"),
        ("identity.issuer_vs_security", "issuer and security identity are separate"),
        ("identity.historical_classification", "classifications have historical evidence"),
        ("identity.delisted_discovery", "delisted securities are discoverable"),
    ),
    uncertainties=(
        "Ticker-history price-date bounds are price extents, not documented ticker effective "
        "dates.",
        "Whether a ticker change creates a new vendor id is undocumented.",
        "Vendor ids are evidence for a future identity policy; they are not mapped to "
        "internal SecurityId values.",
    ),
    planner=plan,
    analysis=analyze,
    max_requests=40,
)
