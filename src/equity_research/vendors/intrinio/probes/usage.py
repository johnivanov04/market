"""T0: account usage and practical request limits.

Reads the documented ``/account/current_usage`` endpoint (per access code: ``count``,
``limit``, ``seconds_until_reset``, ``percentage_used``, all documented as strings). The
documentation does not define what is counted (pages, failed requests, the usage call
itself), the unit of ``limit``, the reset window or whether trial accounts differ, so this
probe records what is reported and never infers an allowance.

Four quantities are kept apart:

* requests attempted locally (``RequestBudget.used`` in run manifests);
* successful responses received (stored pages, a lower bound on vendor-accepted requests);
* requests counted against the subscription (the vendor's ``count``);
* remaining vendor allowance (``limit - count`` only when both parse as numbers).

Anything else is unknown. ``compare usage`` (``probes.comparisons``) relates them across
runs. The account email returned by the endpoint stays in the private report only.
"""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

from equity_research.vendors.intrinio.artifacts import SavedRetrieval
from equity_research.vendors.intrinio.probes.framework import (
    CheckResult,
    Outcome,
    PlannedRequest,
    Probe,
)
from equity_research.vendors.intrinio.probes.values import as_list, objects

USAGE_FIELDS = ("access_code", "count", "limit", "seconds_until_reset", "percentage_used")
PERCENT_TOLERANCE = Decimal("0.5")
"""Absolute tolerance, in percentage points, between ``percentage_used`` and count/limit.
Chosen only to absorb rounding of a displayed percentage; not a vendor value."""


def plan(params: Mapping[str, str]) -> tuple[PlannedRequest, ...]:
    return (PlannedRequest("usage", "account_usage", None, {}, 1),)


def parse_quantity(value: object) -> Decimal | None:
    """A documented string (or number) quantity; ``None`` when absent or unparseable."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | Decimal):
        return Decimal(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = Decimal(value.strip().rstrip("%"))
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def usage_entries(saved: SavedRetrieval) -> list[Mapping[str, object]] | None:
    if not saved.payloads:
        return None
    usage = as_list(saved.payloads[0].get("usage"))
    return None if usage is None else objects(usage)


def _check_schema(entries: list[Mapping[str, object]] | None) -> CheckResult:
    if entries is None:
        return CheckResult(
            "usage.schema", Outcome.INCONCLUSIVE, "no usage list in the response: usage unknown"
        )
    if not entries:
        return CheckResult("usage.schema", Outcome.INCONCLUSIVE, "empty usage list")
    missing = sorted({f for e in entries for f in USAGE_FIELDS if f not in e})
    if missing:
        return CheckResult(
            "usage.schema",
            Outcome.INCONCLUSIVE,
            f"{len(entries)} access code(s); documented fields missing: {missing}",
        )
    return CheckResult(
        "usage.schema", Outcome.PASS, f"{len(entries)} access code(s) with documented fields"
    )


def _check_allowance(entries: list[Mapping[str, object]] | None) -> CheckResult:
    if not entries:
        return CheckResult("usage.allowance", Outcome.INCONCLUSIVE, "remaining allowance unknown")
    details: list[str] = []
    conflicts: list[str] = []
    unknown = 0
    for entry in entries:
        code = str(entry.get("access_code"))
        count = parse_quantity(entry.get("count"))
        limit = parse_quantity(entry.get("limit"))
        percent = parse_quantity(entry.get("percentage_used"))
        if count is None or limit is None or limit <= 0:
            unknown += 1
            details.append(f"{code}: count={count} limit={limit}: remaining allowance unknown")
            continue
        remaining = limit - count
        details.append(f"{code}: counted {count} of {limit}; remaining {remaining}")
        if count > limit:
            conflicts.append(f"{code}: count {count} exceeds limit {limit}")
        if percent is not None:
            expected = count / limit * 100
            # The scale (0-1 or 0-100) is undocumented: accept either, flag neither-match.
            if (
                abs(percent - expected) > PERCENT_TOLERANCE
                and abs(percent * 100 - expected) > PERCENT_TOLERANCE
            ):
                conflicts.append(
                    f"{code}: percentage_used {percent} disagrees with count/limit "
                    f"({expected:.2f}%)"
                )
    if conflicts:
        return CheckResult(
            "usage.allowance",
            Outcome.INCONCLUSIVE,
            f"{len(conflicts)} conflicting reported limit(s); do not rely on the reported "
            "allowance",
            tuple(conflicts + details),
        )
    if unknown:
        return CheckResult(
            "usage.allowance",
            Outcome.INCONCLUSIVE,
            f"remaining allowance unknown for {unknown} of {len(entries)} access code(s)",
            tuple(details),
        )
    return CheckResult(
        "usage.allowance",
        Outcome.PASS,
        "count and limit reported and mutually consistent (unit and counting rules undocumented)",
        tuple(details),
    )


def _check_reset(entries: list[Mapping[str, object]] | None) -> CheckResult:
    seconds = [parse_quantity(e.get("seconds_until_reset")) for e in entries or []]
    known = [s for s in seconds if s is not None]
    if not known:
        return CheckResult(
            "usage.reset",
            Outcome.INCONCLUSIVE,
            "no reset information; the reset period is undocumented",
        )
    return CheckResult(
        "usage.reset",
        Outcome.INCONCLUSIVE,
        "seconds_until_reset reported; whether it is the time remaining or the period "
        "length, and the window type, are undocumented",
        tuple(f"seconds_until_reset: {s}" for s in known),
    )


def analyze(saved: Mapping[str, SavedRetrieval], params: Mapping[str, str]) -> list[CheckResult]:
    retrieval = saved.get("usage")
    entries = usage_entries(retrieval) if retrieval is not None else None
    return [_check_schema(entries), _check_allowance(entries), _check_reset(entries)]


PROBE = Probe(
    probe_id="account.usage",
    title="Account usage and request limits (T0)",
    purpose=(
        "Record the vendor-reported usage, limit and reset information per access code, "
        "without assuming it equals local request counts or applies unchanged to the trial."
    ),
    endpoints=("account_usage",),
    parameters=(),
    checks=(
        ("usage.schema", "documented usage fields present"),
        ("usage.allowance", "count and limit reported and consistent; remaining allowance"),
        ("usage.reset", "reset information (period semantics undocumented)"),
    ),
    uncertainties=(
        "Whether pages, failed requests or the usage call itself are counted is undocumented.",
        "The unit of 'limit', the reset window and trial-specific limits are undocumented.",
    ),
    planner=plan,
    analysis=analyze,
    max_requests=3,
)
