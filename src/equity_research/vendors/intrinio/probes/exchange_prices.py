"""I12 retrieval: per-date exchange prices, for cross-run pagination comparison.

One run retrieves the documented ``/stock_exchanges/{identifier}/prices`` endpoint for a
fixed date at a chosen ``page_size``. Determinism is judged offline by
``compare pagination`` over two or more completed runs (different page sizes and
retrieval times). A ``tickers`` filter keeps the request count bounded.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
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
from equity_research.vendors.intrinio.probes.values import as_object, objects, text

LABEL = "exchange_prices"


def plan(params: Mapping[str, str]) -> tuple[PlannedRequest, ...]:
    day = date_parameter(params, "date")
    if day is None:
        raise ProbeParameterError("date is required (a fixed historical session)")
    query: dict[str, str | int | bool | date] = {
        "date": day,
        "page_size": int_parameter(params, "page_size", 1, 10_000),
    }
    if params.get("tickers"):
        query["tickers"] = params["tickers"]
    return (
        PlannedRequest(
            LABEL,
            "exchange_prices",
            params["exchange"],
            query,
            int_parameter(params, "max_pages", 1, 100),
        ),
    )


def record_key(record: Mapping[str, object]) -> tuple[str, str]:
    """(security id or ticker, date): the identity of one price observation."""
    security = as_object(record.get("security")) or {}
    identity = text(security, "id")
    if not isinstance(identity, str):
        identity = text(security, "ticker")
    day = text(record, "date")
    return (
        identity if isinstance(identity, str) else "?",
        day if isinstance(day, str) else "?",
    )


def analyze(saved: Mapping[str, SavedRetrieval], params: Mapping[str, str]) -> list[CheckResult]:
    retrieval = saved.get(LABEL)
    if retrieval is None:
        return [CheckResult("exchange_prices.rows", Outcome.INCONCLUSIVE, "not completed")]
    rows = objects(retrieval.records())
    requested = params.get("date")
    keys = Counter(record_key(r) for r in rows)
    duplicates = {k: n for k, n in keys.items() if n > 1}
    other_dates = sorted({k[1] for k in keys if k[1] != requested})
    unidentified = sum(n for k, n in keys.items() if "?" in k)
    checks = [
        CheckResult(
            "exchange_prices.rows",
            Outcome.PASS if rows else Outcome.INCONCLUSIVE,
            f"{len(rows)} row(s) over {len(retrieval.payloads)} page(s)",
        ),
        CheckResult(
            "exchange_prices.date_scope",
            Outcome.INCONCLUSIVE if other_dates or not rows else Outcome.PASS,
            (
                f"{len(other_dates)} other date(s): the endpoint may fall back to the latest "
                "available date"
                if other_dates
                else "all rows carry the requested date"
            ),
            tuple(other_dates),
        ),
        CheckResult(
            "exchange_prices.duplicates",
            Outcome.INCONCLUSIVE if duplicates or unidentified or not rows else Outcome.PASS,
            f"{len(duplicates)} duplicated observation key(s); {unidentified} row(s) without "
            "a security identity",
            tuple(f"{k}: {n} rows" for k, n in sorted(duplicates.items())),
        ),
    ]
    return checks


PROBE = Probe(
    probe_id="pagination.exchange_prices",
    title="Per-date exchange prices for pagination comparison (I12)",
    purpose=(
        "Retrieve one fixed session for an exchange at a chosen page size, so that "
        "independent runs can be compared offline for record-set determinism."
    ),
    endpoints=("exchange_prices",),
    parameters=(
        Parameter("date", "fixed historical session (YYYY-MM-DD)", required=True),
        Parameter("exchange", "exchange MIC or vendor id", default="USCOMP"),
        Parameter("tickers", "optional comma-separated ticker filter (bounds the request count)"),
        Parameter("page_size", "rows per page (vary between runs)", default="100"),
        Parameter("max_pages", "page limit", default="20"),
    ),
    checks=(
        ("exchange_prices.rows", "rows returned"),
        ("exchange_prices.date_scope", "rows carry the requested date"),
        ("exchange_prices.duplicates", "one row per security and date"),
    ),
    uncertainties=(
        "Without a ticker filter one session may need many pages; page stability across "
        "runs is judged only by 'compare pagination'.",
    ),
    planner=plan,
    analysis=analyze,
    max_requests=100,
)
