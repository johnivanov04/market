"""Pre-registered vendor acceptance criteria and a conservative candidate outcome.

Each criterion names the probe checks that supply its evidence. Evaluation is strict:

* no evidence is ``NOT_EVALUATED``, never a pass;
* any ``FAIL`` or ``UNSUPPORTED`` evidence is ``NOT_MET``;
* ``MET`` needs every listed check observed and passing in every result, and no result
  that was denied or incomplete;
* criteria marked ``manual`` (raw-price references, calendars, licensing, quotas) can only
  be ``MET`` with recorded manual evidence, and manual evidence can never upgrade an
  automatic ``NOT_MET``.

The candidate outcome is advisory and never changes the recorded vendor decision.
``APPROVED_FOR_LIMITED_SCOPE`` is a human judgment from the per-area rollup; it is never
produced automatically. Detailed pass/fail definitions, sample scopes and consequences
are pre-registered in the private trial documents.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Final

from equity_research.vendors.intrinio.probes.framework import Outcome, ProbeResult, ProbeStatus


class Category(StrEnum):
    HARD = "hard"  # derived from the frozen research contracts
    OPERATIONAL = "operational"  # practical feasibility thresholds
    DIAGNOSTIC = "diagnostic"  # informative only; never decides suitability


class CriterionStatus(StrEnum):
    MET = "MET"
    NOT_MET = "NOT_MET"
    INCONCLUSIVE = "INCONCLUSIVE"
    NOT_EVALUATED = "NOT_EVALUATED"


class VendorOutcome(StrEnum):
    APPROVED_AS_PRIMARY = "INTRINIO_APPROVED_AS_PRIMARY"
    APPROVED_FOR_LIMITED_SCOPE = "INTRINIO_APPROVED_FOR_LIMITED_SCOPE"
    REQUIRES_SUPPLEMENTAL_SOURCE = "INTRINIO_REQUIRES_SUPPLEMENTAL_SOURCE"
    REJECTED = "INTRINIO_REJECTED"
    INCONCLUSIVE = "INTRINIO_INCONCLUSIVE"


@dataclass(frozen=True, slots=True)
class Criterion:
    criterion_id: str
    area: str
    category: Category
    requirement: str
    evidence: tuple[str, ...]
    mandatory: bool
    supplemental_allowed: bool
    manual: bool = False


CRITERIA: Final[tuple[Criterion, ...]] = (
    Criterion("AC-COV-1", "coverage", Category.HARD,
              "Delisted securities are discoverable and keep their own history",
              ("identity.delisted_discovery", "merger.target_history"), True, True),
    Criterion("AC-COV-2", "coverage", Category.HARD,
              "Accessible price history reaches the documented first price date",
              ("prices.extent",), True, True),
    Criterion("AC-ID-1", "identity", Category.HARD,
              "Security ids are present, consistent and distinct across economic instruments",
              ("identity.ids_present", "identity.ids_consistent", "merger.distinct_identities"),
              True, False),
    Criterion("AC-ID-2", "identity", Category.HARD,
              "Ticker changes and ticker reuse are distinguishable from identity",
              ("identity.ticker_ambiguity", "identity.history_dates"), True, True),
    Criterion("AC-ID-3", "identity", Category.HARD,
              "No acquired-company history is spliced into another security",
              ("merger.target_history", "merger.acquirer_contamination", "merger.ticker_query"),
              True, False),
    Criterion("AC-EL-1", "eligibility", Category.HARD,
              "Effective-dated exchange membership, including OTC periods",
              ("listing.historical_membership", "listing.otc_period_prices",
               "listing.current_vs_supplied"), True, True),
    Criterion("AC-EL-2", "eligibility", Category.HARD,
              "Point-in-time security type sufficient for the universe exclusions",
              ("identity.historical_classification",), True, True),
    Criterion("AC-PX-1", "prices", Category.HARD,
              "Valid, non-conflicting daily OHLCV records",
              ("prices.schema", "prices.frequency", "prices.duplicates", "prices.ohlcv_validity"),
              True, False),
    Criterion("AC-PX-2", "prices", Category.HARD,
              "Unadjusted OHLCV identified and matching independent raw references",
              ("prices.adjustment_consistency",), True, False, manual=True),
    Criterion("AC-PX-3", "prices", Category.HARD,
              "Price dates align with verified exchange sessions",
              ("prices.session_gaps",), True, False, manual=True),
    Criterion("AC-CA-1", "corporate_actions", Category.HARD,
              "Split ratio direction and effective session boundaries established",
              ("corporate_actions.splits",), True, True, manual=True),
    Criterion("AC-CA-2", "corporate_actions", Category.HARD,
              "Ordinary cash dividends with amount, ex-date and payment evidence",
              ("corporate_actions.dividends",), True, True),
    Criterion("AC-CA-3", "corporate_actions", Category.HARD,
              "Acquisition and spinoff consideration with successor identifiers",
              ("corporate_actions.acquisitions", "corporate_actions.spinoffs",
               "corporate_actions.successor_ids"), True, True),
    Criterion("AC-CA-4", "corporate_actions", Category.HARD,
              "Terminal outcomes of delisted securities resolved, never assumed",
              ("corporate_actions.terminal_outcome",), True, True),
    Criterion("AC-FD-1", "fundamentals", Category.HARD,
              "Fundamental availability timestamps support a defensible known_at",
              ("fundamentals.timestamp_semantics", "fundamentals.period_end_leakage"),
              False, True, manual=True),
    Criterion("AC-FD-2", "fundamentals", Category.HARD,
              "Original reported values retained after revisions and restatements",
              ("fundamentals.revisions", "revisions.identity_consistency", "revisions.values"),
              False, True),
    Criterion("AC-OPS-1", "operational", Category.OPERATIONAL,
              "Request allowance known and sufficient for the planned history",
              ("usage.allowance", "usage.consumption"), True, False, manual=True),
    Criterion("AC-OPS-2", "operational", Category.OPERATIONAL,
              "Paginated retrieval returns the same record set across runs",
              ("pagination.record_multiset", "pagination.duplicates"), True, False),
    Criterion("AC-LIC-1", "licensing", Category.OPERATIONAL,
              "Applicable terms, billing, cancellation and retention verified at registration",
              (), True, False, manual=True),
    Criterion("AC-DX-1", "diagnostics", Category.DIAGNOSTIC,
              "Ordering, precision and page structure recorded",
              ("prices.ordering", "prices.precision", "pagination.ordering"), False, True),
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class ManualEvidence:
    status: CriterionStatus
    evidence: str

    def __post_init__(self) -> None:
        if self.status is CriterionStatus.NOT_EVALUATED or not self.evidence.strip():
            raise ValueError("manual evidence needs MET, NOT_MET or INCONCLUSIVE and a reference")


@dataclass(frozen=True, slots=True)
class CriterionResult:
    criterion: Criterion
    status: CriterionStatus
    notes: tuple[str, ...]


def _observations(results: Iterable[ProbeResult]) -> dict[str, list[Outcome]]:
    observed: dict[str, list[Outcome]] = {}
    for result in results:
        degraded = result.status in (ProbeStatus.ACCESS_DENIED, ProbeStatus.INCOMPLETE)
        for check in result.checks:
            outcome = check.outcome
            if degraded and outcome is Outcome.PASS:
                outcome = Outcome.INCONCLUSIVE  # partial evidence cannot pass
            observed.setdefault(check.check_id, []).append(outcome)
    return observed


def evaluate_criterion(
    criterion: Criterion,
    observed: Mapping[str, Sequence[Outcome]],
    manual: ManualEvidence | None,
) -> CriterionResult:
    outcomes = [o for check in criterion.evidence for o in observed.get(check, [])]
    missing = [check for check in criterion.evidence if check not in observed]
    notes = [f"evidence not observed: {missing}"] if missing else []
    if any(o in (Outcome.FAIL, Outcome.UNSUPPORTED) for o in outcomes):
        status = CriterionStatus.NOT_MET
    elif not outcomes:
        status = CriterionStatus.NOT_EVALUATED
    elif all(o is Outcome.PASS for o in outcomes) and not missing:
        status = CriterionStatus.MET
    else:
        status = CriterionStatus.INCONCLUSIVE
    if criterion.manual and status is CriterionStatus.MET and manual is None:
        status = CriterionStatus.INCONCLUSIVE
        notes.append("automatic evidence passed; manual verification still required")
    if manual is not None:
        notes.append(f"manual: {manual.status} ({manual.evidence})")
        if status is CriterionStatus.NOT_MET:
            if manual.status is not CriterionStatus.NOT_MET:
                notes.append("manual evidence cannot override failed or unsupported evidence")
        elif criterion.manual:
            if status is CriterionStatus.NOT_EVALUATED and criterion.evidence:
                notes.append("manual evidence needs at least one observed probe check")
            else:
                status = manual.status  # manual verification decides these criteria
        elif manual.status is not CriterionStatus.MET:
            status = manual.status  # for automatic criteria, manual evidence only downgrades
    return CriterionResult(criterion, status, tuple(notes))


def evaluate_criteria(
    results: Iterable[ProbeResult],
    manual: Mapping[str, ManualEvidence] | None = None,
    criteria: Sequence[Criterion] = CRITERIA,
) -> list[CriterionResult]:
    known = {c.criterion_id for c in criteria}
    unknown = sorted(set(manual or {}) - known)
    if unknown:
        raise ValueError(f"manual evidence for unknown criteria: {unknown}")
    observed = _observations(results)
    return [evaluate_criterion(c, observed, (manual or {}).get(c.criterion_id)) for c in criteria]


def candidate_outcome(
    evaluated: Sequence[CriterionResult],
) -> tuple[VendorOutcome, tuple[str, ...]]:
    """Advisory outcome from mandatory criteria only. Never ``APPROVED_FOR_LIMITED_SCOPE``."""
    mandatory = [r for r in evaluated if r.criterion.mandatory]
    blocking = [r for r in mandatory if r.status is CriterionStatus.NOT_MET]
    reasons = tuple(
        f"{r.criterion.criterion_id}: {r.status}"
        for r in mandatory
        if r.status is not CriterionStatus.MET
    )
    if any(not r.criterion.supplemental_allowed for r in blocking):
        return VendorOutcome.REJECTED, reasons
    if blocking:
        return VendorOutcome.REQUIRES_SUPPLEMENTAL_SOURCE, reasons
    if reasons:
        return VendorOutcome.INCONCLUSIVE, reasons
    return VendorOutcome.APPROVED_AS_PRIMARY, reasons


def area_rollup(evaluated: Sequence[CriterionResult]) -> dict[str, CriterionStatus]:
    """Worst mandatory status per area, for a human limited-scope judgment."""
    order = [
        CriterionStatus.MET,
        CriterionStatus.INCONCLUSIVE,
        CriterionStatus.NOT_EVALUATED,
        CriterionStatus.NOT_MET,
    ]
    rollup: dict[str, CriterionStatus] = {}
    for result in evaluated:
        if not result.criterion.mandatory:
            continue
        current = rollup.get(result.criterion.area, CriterionStatus.MET)
        rollup[result.criterion.area] = max(current, result.status, key=order.index)
    return rollup
