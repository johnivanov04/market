"""I8: OTC and historical exchange periods.

The documented API exposes only *current* listing metadata (``listing_exchange_mic``,
``delisted``) and undated price rows; it documents no effective-dated exchange history.
This probe therefore compares vendor evidence with **independently supplied** listing
periods (``listing_periods``) and reports what the vendor can and cannot establish:

* current exchange membership is never applied retrospectively;
* the existence of a price row never establishes exchange eligibility;
* without dated venue evidence from the vendor, historical membership is ``UNSUPPORTED``.

``listing_periods`` format: ``START:END:VENUE`` separated by ``;``, with ISO dates, ``END``
empty for an open period, and ``VENUE`` either a MIC (e.g. ``XNYS``) or ``OTC``. Which MICs
count as a "major U.S. exchange" is an open universe-contract question; this probe only
distinguishes OTC periods from exchange periods.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date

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
from equity_research.vendors.intrinio.probes.values import calendar_date, flag, objects, text

_VENUE = re.compile(r"OTC|[A-Z]{4}")
_DATED_SUFFIXES = ("_effective_date", "_start_date", "_end_date", "_as_of")


@dataclass(frozen=True, slots=True)
class ListingPeriod:
    start: date | None
    end: date | None  # None: open-ended or unknown
    venue: str

    @property
    def is_otc(self) -> bool:
        return self.venue == "OTC"


def parse_periods(value: str | None) -> list[ListingPeriod]:
    periods: list[ListingPeriod] = []
    for item in (value or "").split(";"):
        if not item.strip():
            continue
        parts = item.strip().split(":")
        if len(parts) != 3 or not _VENUE.fullmatch(parts[2]):
            raise ProbeParameterError(
                "listing_periods entries must be START:END:VENUE (MIC or OTC)"
            )
        try:
            start = date.fromisoformat(parts[0]) if parts[0] else None
            end = date.fromisoformat(parts[1]) if parts[1] else None
        except ValueError:
            raise ProbeParameterError("listing_periods dates must be ISO (YYYY-MM-DD)") from None
        if start and end and start > end:
            raise ProbeParameterError("a listing period starts after it ends")
        periods.append(ListingPeriod(start, end, parts[2]))
    return sorted(periods, key=lambda p: p.start or date.min)


def plan(params: Mapping[str, str]) -> tuple[PlannedRequest, ...]:
    periods = parse_periods(params.get("listing_periods"))
    identifier = params["identifier"]
    window: dict[str, str | int | bool | date] = {
        "frequency": "daily",
        "page_size": int_parameter(params, "page_size", 1, 10_000),
    }
    starts = [p.start for p in periods if p.start]
    ends = [p.end for p in periods if p.end]
    start = date_parameter(params, "start_date") or (min(starts) if starts else None)
    end = date_parameter(params, "end_date") or (
        max(ends) if ends and all(p.end for p in periods) else None
    )
    if start:
        window["start_date"] = start
    if end:
        window["end_date"] = end
    return (
        PlannedRequest("lookup", "security", identifier, {}, 1),
        PlannedRequest(
            "prices",
            "security_prices",
            identifier,
            window,
            int_parameter(params, "max_pages", 1, 40),
        ),
        PlannedRequest(
            "history", "security_history_by_identifier", identifier, {}, 1, required=False
        ),
    )


def _check_dated_membership(saved: Mapping[str, SavedRetrieval]) -> CheckResult:
    records: list[Mapping[str, object]] = []
    for label in ("lookup", "history"):
        retrieval = saved.get(label)
        if retrieval is not None:
            records.extend(objects(retrieval.records()))
    dated = sorted(
        {
            k
            for r in records
            for k in r
            if ("exchange" in k or "mic" in k) and k.endswith(_DATED_SUFFIXES)
        }
    )
    if dated:
        return CheckResult(
            "listing.historical_membership",
            Outcome.INCONCLUSIVE,
            "dated venue fields present; they need verification against supplied periods",
            tuple(dated),
        )
    return CheckResult(
        "listing.historical_membership",
        Outcome.UNSUPPORTED,
        "no effective-dated exchange membership in vendor responses; current metadata is "
        "never applied retrospectively and a price row does not establish eligibility",
    )


def _check_current(
    saved: Mapping[str, SavedRetrieval], periods: Sequence[ListingPeriod]
) -> CheckResult:
    lookup = saved.get("lookup")
    if lookup is None or not lookup.payloads:
        return CheckResult(
            "listing.current_vs_supplied", Outcome.INCONCLUSIVE, "lookup not completed"
        )
    record = lookup.payloads[0]
    mic, delisted = text(record, "listing_exchange_mic"), flag(record, "delisted")
    details = (f"vendor current: listing_exchange_mic={mic}, delisted={delisted}",)
    open_periods = [p for p in periods if p.end is None]
    if not periods:
        return CheckResult(
            "listing.current_vs_supplied",
            Outcome.INCONCLUSIVE,
            "no supplied listing history; the current classification says nothing about the past",
            details,
        )
    if not open_periods:
        if delisted is False:
            return CheckResult(
                "listing.current_vs_supplied",
                Outcome.FAIL,
                "CONTRADICTION: supplied history ends, but the vendor reports the security "
                "as not delisted",
                details,
            )
        return CheckResult(
            "listing.current_vs_supplied",
            Outcome.PASS,
            "supplied history ended; vendor reports delisted",
            details,
        )
    current = open_periods[-1]
    if delisted is True:
        return CheckResult(
            "listing.current_vs_supplied",
            Outcome.FAIL,
            "CONTRADICTION: supplied history has an open period, but the vendor reports delisted",
            details,
        )
    if isinstance(mic, str) and not current.is_otc and mic != current.venue:
        return CheckResult(
            "listing.current_vs_supplied",
            Outcome.FAIL,
            "CONTRADICTION: vendor current venue differs from the supplied open period",
            (*details, f"supplied current venue: {current.venue}"),
        )
    return CheckResult(
        "listing.current_vs_supplied",
        Outcome.PASS,
        "vendor current metadata agrees with the supplied open period (present day only)",
        details,
    )


def _check_otc_prices(
    saved: Mapping[str, SavedRetrieval], periods: Sequence[ListingPeriod]
) -> CheckResult:
    retrieval = saved.get("prices")
    if retrieval is None:
        return CheckResult(
            "listing.otc_period_prices", Outcome.INCONCLUSIVE, "prices not completed"
        )
    days = sorted(
        d for r in objects(retrieval.records()) if isinstance(d := calendar_date(r, "date"), date)
    )
    otc = [p for p in periods if p.is_otc]
    if not otc:
        return CheckResult(
            "listing.otc_period_prices", Outcome.INCONCLUSIVE, "no supplied OTC period in this case"
        )
    details: list[str] = []
    for period in otc:
        if period.start is None or (period.end is None and period is not periods[-1]):
            details.append(
                f"OTC period {period.start}..{period.end}: missing dates; cannot be evaluated"
            )
            continue
        inside = [d for d in days if d >= period.start and (period.end is None or d <= period.end)]
        details.append(
            f"OTC period {period.start}..{period.end}: {len(inside)} vendor price row(s), "
            "with no per-row venue marker"
        )
    return CheckResult(
        "listing.otc_period_prices",
        Outcome.INCONCLUSIVE,
        "OTC-period rows (if any) are not marked as OTC; exclusion must come from the "
        "supplied periods, not from the vendor series",
        tuple(details),
    )


def _check_period_dates(periods: Sequence[ListingPeriod]) -> CheckResult:
    if not periods:
        return CheckResult(
            "listing.supplied_periods", Outcome.INCONCLUSIVE, "no listing_periods supplied"
        )
    missing = [p for p in periods[:-1] if p.start is None or p.end is None] + (
        [periods[-1]] if periods[-1].start is None else []
    )
    if missing:
        return CheckResult(
            "listing.supplied_periods",
            Outcome.INCONCLUSIVE,
            f"{len(missing)} supplied period(s) lack dates; affected sessions stay unresolved",
        )
    return CheckResult(
        "listing.supplied_periods", Outcome.PASS, f"{len(periods)} dated supplied period(s)"
    )


def analyze(saved: Mapping[str, SavedRetrieval], params: Mapping[str, str]) -> list[CheckResult]:
    periods = parse_periods(params.get("listing_periods"))
    return [
        _check_dated_membership(saved),
        _check_current(saved, periods),
        _check_otc_prices(saved, periods),
        _check_period_dates(periods),
    ]


PROBE = Probe(
    probe_id="listing.exchange_history",
    title="OTC and historical exchange periods (I8)",
    purpose=(
        "Determine whether vendor data can establish effective historical exchange and OTC "
        "periods, compared with independently supplied listing history."
    ),
    endpoints=("security", "security_prices", "security_history_by_identifier"),
    parameters=(
        Parameter("identifier", "vendor id or FIGI", required=True),
        Parameter(
            "listing_periods", "independent history: START:END:VENUE;... (VENUE = MIC or OTC)"
        ),
        Parameter("start_date", "first price date (defaults to the earliest supplied start)"),
        Parameter("end_date", "last price date"),
        Parameter("page_size", "rows per page", default="1000"),
        Parameter("max_pages", "page limit for prices", default="10"),
    ),
    checks=(
        ("listing.historical_membership", "vendor provides effective-dated exchange membership"),
        ("listing.current_vs_supplied", "current vendor metadata agrees with supplied evidence"),
        ("listing.otc_period_prices", "OTC periods identifiable in vendor prices"),
        ("listing.supplied_periods", "supplied periods are fully dated"),
    ),
    uncertainties=(
        "The venue list behind 'major U.S. exchange' is an open universe-contract question.",
        "Supplied periods are only as reliable as their cited sources.",
    ),
    planner=plan,
    analysis=analyze,
    max_requests=45,
)
