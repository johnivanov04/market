"""I3: merger history splicing.

Compares a known acquisition target and its acquirer against **independently supplied**
boundaries: the target's last trading date (``target_last_date``) and, optionally, the
acquirer's own first trading date (``acquirer_first_date``). Nothing is inferred from
price patterns: no acquisition date, consideration or identity is derived from the data.

Findings are tiered. ``CONTRADICTION:`` details make a check ``FAIL`` (the vendor's
response conflicts with the supplied boundary or with itself). ``SUSPICIOUS:`` details
keep a check ``INCONCLUSIVE``: overlapping histories and identical rows are normal or
explainable on their own and do not prove improper splicing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal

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
    calendar_date,
    number,
    objects,
    text,
)

IDENTICAL_ROWS_FOR_SUSPICION = 5
"""Identical OHLCV on this many shared dates is reported as suspicious (diagnostic only)."""


def plan(params: Mapping[str, str]) -> tuple[PlannedRequest, ...]:
    boundary = date_parameter(params, "target_last_date")
    if boundary is None:
        raise ProbeParameterError("target_last_date is required (independent source)")
    acquirer_first = date_parameter(params, "acquirer_first_date")
    if acquirer_first is not None and acquirer_first > boundary:
        raise ProbeParameterError("acquirer_first_date is after target_last_date")
    window_days = int_parameter(params, "window_days", 30, 3650)
    window: dict[str, str | int | bool | date] = {
        "frequency": "daily",
        "page_size": 100,
        "start_date": boundary - timedelta(days=window_days),
        "end_date": boundary + timedelta(days=window_days),
    }
    max_pages = int_parameter(params, "max_pages", 1, 20)
    requests = [
        PlannedRequest("target_lookup", "security", params["target"], {}, 1),
        PlannedRequest("acquirer_lookup", "security", params["acquirer"], {}, 1),
        PlannedRequest("target_prices", "security_prices", params["target"], window, max_pages),
        PlannedRequest("acquirer_prices", "security_prices", params["acquirer"], window, max_pages),
    ]
    if acquirer_first is not None:
        # A narrow window around the acquirer's own first trading date: rows before it are
        # predecessor history. Decades-long windows would exceed any sensible page budget.
        early: dict[str, str | int | bool | date] = {
            "frequency": "daily",
            "page_size": 100,
            "start_date": acquirer_first - timedelta(days=window_days),
            "end_date": acquirer_first + timedelta(days=window_days),
        }
        requests.append(
            PlannedRequest(
                "acquirer_early_prices", "security_prices", params["acquirer"], early, max_pages
            )
        )
    if params.get("target_ticker"):
        requests.append(
            PlannedRequest(
                "target_ticker_history",
                "security_history_by_ticker",
                params["target_ticker"],
                {},
                1,
                required=False,
            )
        )
    return tuple(requests)


def _lookup(saved: Mapping[str, SavedRetrieval], label: str) -> Mapping[str, object] | None:
    retrieval = saved.get(label)
    return retrieval.payloads[0] if retrieval is not None and retrieval.payloads else None


def _rows(
    saved: Mapping[str, SavedRetrieval], label: str
) -> list[tuple[date, Mapping[str, object]]] | None:
    retrieval = saved.get(label)
    if retrieval is None:
        return None
    return [
        (d, r)
        for r in objects(retrieval.records())
        if isinstance(d := calendar_date(r, "date"), date)
    ]


def _result(
    check_id: str,
    contradictions: Sequence[str],
    suspicious: Sequence[str],
    ok: str,
    extra: Sequence[str] = (),
) -> CheckResult:
    details = tuple(
        [f"CONTRADICTION: {c}" for c in contradictions]
        + [f"SUSPICIOUS: {s}" for s in suspicious]
        + list(extra)
    )
    if contradictions:
        return CheckResult(
            check_id, Outcome.FAIL, f"{len(contradictions)} contradiction(s)", details
        )
    if suspicious:
        return CheckResult(
            check_id, Outcome.INCONCLUSIVE, f"{len(suspicious)} suspicious finding(s)", details
        )
    return CheckResult(check_id, Outcome.PASS, ok, details)


def _check_identities(saved: Mapping[str, SavedRetrieval]) -> CheckResult:
    target, acquirer = _lookup(saved, "target_lookup"), _lookup(saved, "acquirer_lookup")
    if target is None or acquirer is None:
        return CheckResult(
            "merger.distinct_identities", Outcome.INCONCLUSIVE, "a lookup was not completed"
        )
    contradictions: list[str] = []
    for name in ("id", "composite_figi", "share_class_figi"):
        t, a = text(target, name), text(acquirer, name)
        if isinstance(t, str) and t == a:
            contradictions.append(f"target and acquirer share {name}")
    if not isinstance(text(target, "id"), str) or not isinstance(text(acquirer, "id"), str):
        return CheckResult(
            "merger.distinct_identities", Outcome.INCONCLUSIVE, "a security id is missing"
        )
    return _result(
        "merger.distinct_identities",
        contradictions,
        [],
        "target and acquirer resolve to distinct vendor securities",
    )


def _check_target_history(
    saved: Mapping[str, SavedRetrieval], boundary: date, tolerance: int
) -> CheckResult:
    rows = _rows(saved, "target_prices")
    target = _lookup(saved, "target_lookup")
    if rows is None or target is None:
        return CheckResult(
            "merger.target_history", Outcome.INCONCLUSIVE, "target lookup or prices not completed"
        )
    if not rows:
        return _result(
            "merger.target_history",
            [
                "target resolves to a security but no prices are returned around its last "
                "trading date"
            ],
            [],
            "",
        )
    last = max(d for d, _ in rows)
    contradictions: list[str] = []
    suspicious: list[str] = []
    if last > boundary:
        contradictions.append(
            f"target prices continue to {last}, after the supplied last trading date {boundary}"
        )
    elif (boundary - last).days > tolerance:
        suspicious.append(
            f"target prices end {last}, {(boundary - last).days} days before the supplied boundary"
        )
    lookup_last = calendar_date(target, "last_stock_price")
    if isinstance(lookup_last, date) and lookup_last > boundary:
        contradictions.append(
            f"lookup last_stock_price {lookup_last} is after the supplied boundary"
        )
    return _result(
        "merger.target_history",
        contradictions,
        suspicious,
        "target history is retained and ends at the supplied boundary",
        (f"target last observation {last}",),
    )


def _ohlcv(row: Mapping[str, object]) -> tuple[Decimal | None, ...]:
    values = [number(row, n) for n in ("open", "high", "low", "close", "volume")]
    return tuple(v if isinstance(v, Decimal) else None for v in values)


def _check_acquirer_history(
    saved: Mapping[str, SavedRetrieval], boundary: date, acquirer_first: date | None
) -> CheckResult:
    rows = _rows(saved, "acquirer_prices")
    target_rows = _rows(saved, "target_prices") or []
    if rows is None:
        return CheckResult(
            "merger.acquirer_contamination", Outcome.INCONCLUSIVE, "acquirer prices not completed"
        )
    contradictions: list[str] = []
    suspicious: list[str] = []
    if acquirer_first is not None:
        early_rows = _rows(saved, "acquirer_early_prices")
        if early_rows is None:
            return CheckResult(
                "merger.acquirer_contamination",
                Outcome.INCONCLUSIVE,
                "acquirer prices around its first trading date not completed",
            )
        early = sorted(d for d, _ in [*rows, *early_rows] if d < acquirer_first)
        if early:
            contradictions.append(
                f"{len(early)} acquirer observation(s) before its supplied first trading date "
                f"{acquirer_first} (earliest {early[0]}): predecessor history in the acquirer "
                "series"
            )
    target_by_date = {d: _ohlcv(r) for d, r in target_rows}
    identical = sorted(d for d, r in rows if d <= boundary and target_by_date.get(d) == _ohlcv(r))
    if len(identical) >= IDENTICAL_ROWS_FOR_SUSPICION:
        suspicious.append(f"acquirer and target OHLCV identical on {len(identical)} date(s)")
    overlap = sum(1 for d, _ in rows if d in target_by_date)
    extra = (
        f"dates present in both series: {overlap} (overlap alone is expected before completion)",
    )
    if acquirer_first is None and not suspicious:
        return CheckResult(
            "merger.acquirer_contamination",
            Outcome.INCONCLUSIVE,
            "no independent acquirer first date supplied; contamination cannot be established",
            extra,
        )
    return _result(
        "merger.acquirer_contamination",
        contradictions,
        suspicious,
        "no predecessor observations in the acquirer series",
        extra,
    )


def _check_ticker_history(saved: Mapping[str, SavedRetrieval], boundary: date) -> CheckResult:
    history = saved.get("target_ticker_history")
    acquirer = _lookup(saved, "acquirer_lookup")
    if history is None:
        return CheckResult(
            "merger.ticker_query",
            Outcome.INCONCLUSIVE,
            "ticker history not requested or not completed",
        )
    rows = objects(history.records())
    acquirer_id = text(acquirer, "id") if acquirer is not None else None
    suspicious: list[str] = []
    for row in rows:
        first, last = calendar_date(row, "first_price_date"), calendar_date(row, "last_price_date")
        if (
            text(row, "id") == acquirer_id
            and isinstance(first, date)
            and first <= boundary
            and (not isinstance(last, date) or last > boundary)
        ):
            suspicious.append(
                "the target ticker's history row for the acquirer id spans the merger boundary"
            )
    ids = {text(r, "id") for r in rows}
    return _result(
        "merger.ticker_query",
        [],
        suspicious,
        f"ticker history lists {len(ids)} id(s) without spanning the boundary under the acquirer",
    )


def analyze(saved: Mapping[str, SavedRetrieval], params: Mapping[str, str]) -> list[CheckResult]:
    boundary = date_parameter(params, "target_last_date")
    assert boundary is not None
    tolerance = int_parameter(params, "boundary_tolerance_days", 0, 60)
    return [
        _check_identities(saved),
        _check_target_history(saved, boundary, tolerance),
        _check_acquirer_history(saved, boundary, date_parameter(params, "acquirer_first_date")),
        _check_ticker_history(saved, boundary),
    ]


PROBE = Probe(
    probe_id="identity.merger_splicing",
    title="Merger history splicing (I3)",
    purpose=(
        "Check that an acquisition target and its acquirer keep distinct vendor identities "
        "and histories, against independently supplied boundaries."
    ),
    endpoints=("security", "security_prices", "security_history_by_ticker"),
    parameters=(
        Parameter("target", "target vendor id or FIGI (not a ticker)", required=True),
        Parameter("acquirer", "acquirer vendor id or FIGI", required=True),
        Parameter(
            "target_last_date",
            "independently sourced last trading date of the target",
            required=True,
        ),
        Parameter(
            "acquirer_first_date", "independently sourced first trading date of the acquirer"
        ),
        Parameter("target_ticker", "optional ticker to test ticker-based history"),
        Parameter("window_days", "calendar days around the boundary", default="45"),
        Parameter(
            "boundary_tolerance_days", "days the target may end before the boundary", default="7"
        ),
        Parameter("max_pages", "page limit per price retrieval", default="5"),
    ),
    checks=(
        ("merger.distinct_identities", "target and acquirer are distinct vendor securities"),
        ("merger.target_history", "target history retained and bounded by the supplied date"),
        ("merger.acquirer_contamination", "no predecessor observations in the acquirer"),
        ("merger.ticker_query", "ticker-based history does not merge the two"),
    ),
    uncertainties=(
        "Boundaries are supplied, not inferred; their accuracy depends on the cited source.",
        "Overlapping histories before completion are expected and prove nothing alone.",
        "boundary_tolerance_days (default 7) absorbs suspensions and holidays; a later end "
        "than the boundary is never tolerated.",
    ),
    planner=plan,
    analysis=analyze,
    max_requests=50,
)
