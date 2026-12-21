"""Corporate-action and terminal-outcome evidence probe.

Two layers:

* ``assess`` is vendor-neutral. It decides whether supplied evidence for one event could
  support faithful normalization under the Phase 1C fail-closed accounting principles,
  and lists what is present and missing. It never infers worthlessness from bankruptcy
  or delisting, zero proceeds from a missing field, completion from an announcement,
  payment from a scheduled date, or stock delivery from announced terms.
* ``intrinio_evidence`` maps the documented Intrinio fields into that evidence. The
  documented API has adjustment rows (date, factor, dividend, split ratio), a latest
  dividend record and current security flags. It documents no acquisition
  consideration, spinoff distribution, successor identifier or terminal-proceeds field,
  so those capabilities are reported as ``UNSUPPORTED``, never guessed.

No accounting is implemented here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Final

from equity_research.vendors.intrinio.artifacts import SavedRetrieval
from equity_research.vendors.intrinio.probes.framework import (
    CheckResult,
    Outcome,
    Parameter,
    PlannedRequest,
    Probe,
    date_parameter,
)
from equity_research.vendors.intrinio.probes.values import (
    Missing,
    calendar_date,
    flag,
    number,
    objects,
    text,
)


class EventKind(StrEnum):
    SPLIT = "split"  # forward or reverse; direction comes from the documented convention
    CASH_DIVIDEND = "cash_dividend"
    CASH_ACQUISITION = "cash_acquisition"
    STOCK_ACQUISITION = "stock_acquisition"
    MIXED_ACQUISITION = "mixed_acquisition"
    SPINOFF = "spinoff"
    DELISTING = "delisting"
    ZERO_RECOVERY = "zero_recovery"


REQUIREMENTS: Final[Mapping[EventKind, tuple[str, ...]]] = {
    EventKind.SPLIT: ("ratio", "ratio_convention", "effective_session"),
    EventKind.CASH_DIVIDEND: ("amount", "currency", "ex_date", "pay_date", "amount_basis"),
    EventKind.CASH_ACQUISITION: (
        "cash_per_share",
        "currency",
        "completion_evidence",
        "payment_evidence",
    ),
    EventKind.STOCK_ACQUISITION: (
        "successor_security",
        "exchange_ratio",
        "completion_evidence",
        "delivery_evidence",
    ),
    EventKind.MIXED_ACQUISITION: (
        "cash_per_share",
        "currency",
        "successor_security",
        "exchange_ratio",
        "completion_evidence",
        "payment_evidence",
        "delivery_evidence",
    ),
    EventKind.SPINOFF: (
        "child_security",
        "distribution_ratio",
        "ex_date",
        "distribution_evidence",
    ),
    EventKind.DELISTING: ("last_trading_session", "terminal_proceeds"),
    EventKind.ZERO_RECOVERY: ("cancellation_without_consideration",),
}
"""Evidence needed before an event could be normalized faithfully."""

CORE: Final[Mapping[EventKind, tuple[str, ...]]] = {
    EventKind.SPLIT: ("ratio",),
    EventKind.CASH_DIVIDEND: ("amount",),
    EventKind.CASH_ACQUISITION: ("cash_per_share",),
    EventKind.STOCK_ACQUISITION: ("successor_security", "exchange_ratio"),
    EventKind.MIXED_ACQUISITION: ("cash_per_share", "successor_security", "exchange_ratio"),
    EventKind.SPINOFF: ("child_security", "distribution_ratio"),
    EventKind.DELISTING: ("terminal_proceeds",),
    EventKind.ZERO_RECOVERY: ("cancellation_without_consideration",),
}
"""Without these, the economic outcome itself is unknown: the event is UNSUPPORTED."""

POSITIVE_FIELDS: Final = frozenset(
    {"ratio", "amount", "cash_per_share", "exchange_ratio", "distribution_ratio"}
)


@dataclass(frozen=True, slots=True)
class EventEvidence:
    kind: EventKind
    fields: Mapping[str, object]
    source: str
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Assessment:
    kind: EventKind
    outcome: Outcome
    present: tuple[str, ...]
    missing: tuple[str, ...]
    notes: tuple[str, ...]


def _present(value: object) -> bool:
    return value is not None and value != "" and not isinstance(value, Missing)


def assess(evidence: EventEvidence) -> Assessment:
    """Can this evidence support faithful normalization? Never fills gaps."""
    required = REQUIREMENTS[evidence.kind]
    present = tuple(name for name in required if _present(evidence.fields.get(name)))
    missing = tuple(name for name in required if name not in present)
    notes = list(evidence.notes)
    invalid = [
        name
        for name in present
        if name in POSITIVE_FIELDS
        and not (isinstance(v := evidence.fields[name], Decimal | int) and v > 0)
    ]
    if invalid:
        return Assessment(
            evidence.kind,
            Outcome.FAIL,
            present,
            missing,
            (*notes, f"nonpositive or non-numeric value for {invalid}"),
        )
    if evidence.kind is EventKind.DELISTING and "terminal_proceeds" in missing:
        notes.append("terminal proceeds unknown: unresolved, never inferred as zero")
    if evidence.kind is EventKind.ZERO_RECOVERY and missing:
        notes.append(
            "bankruptcy, delisting or a missing proceeds field does not establish zero "
            "recovery; explicit cancellation-without-consideration evidence is required"
        )
    if "completion_evidence" in missing and _present(evidence.fields.get("announcement_date")):
        notes.append("an announcement is not evidence of completion")
    if "payment_evidence" in missing and _present(evidence.fields.get("scheduled_payment_date")):
        notes.append("a scheduled payment date is not evidence that cash was paid")
    if "delivery_evidence" in missing and _present(evidence.fields.get("announced_terms")):
        notes.append("announced terms are not evidence that shares were delivered")
    if evidence.kind is EventKind.CASH_DIVIDEND and "pay_date" in present:
        notes.append("pay_date is the scheduled payment date; settlement is assumed, not observed")
    unsupported = evidence.fields.get("unsupported_components")
    if _present(unsupported):
        notes.append(f"consideration includes unsupported components: {unsupported}")
        return Assessment(evidence.kind, Outcome.UNSUPPORTED, present, missing, tuple(notes))
    if any(name in missing for name in CORE[evidence.kind]):
        outcome = Outcome.UNSUPPORTED
    elif missing:
        outcome = Outcome.INCONCLUSIVE
    else:
        outcome = Outcome.PASS
    return Assessment(evidence.kind, outcome, present, missing, tuple(notes))


# --- Intrinio mapping ---------------------------------------------------------------


def _value(value: Decimal | str | date | Missing) -> object:
    return None if isinstance(value, Missing) else value


def intrinio_evidence(saved: Mapping[str, SavedRetrieval]) -> list[EventEvidence]:
    """Evidence available from the documented Intrinio fields. Nothing is inferred."""
    evidence: list[EventEvidence] = []
    adjustments = saved.get("adjustments")
    for record in objects(adjustments.records()) if adjustments else []:
        day = calendar_date(record, "date")
        split = number(record, "split_ratio")
        dividend = number(record, "dividend")
        if isinstance(split, Decimal) and split != 1:
            evidence.append(
                EventEvidence(
                    EventKind.SPLIT,
                    {
                        "ratio": split,
                        "ratio_convention": None,
                        "effective_session": None,
                        "adjustment_date": _value(day),
                        "factor": _value(number(record, "factor")),
                    },
                    "security_adjustments",
                    (
                        "split_ratio direction (e.g. 4 vs 0.25) is undocumented",
                        "the adjustment date is documented as the date before which prices "
                        "are adjusted; whether it is the first post-split session is "
                        "unverified",
                    ),
                )
            )
        if isinstance(dividend, Decimal) and dividend != 0:
            evidence.append(
                EventEvidence(
                    EventKind.CASH_DIVIDEND,
                    {
                        "amount": dividend,
                        "currency": _value(text(record, "dividend_currency")),
                        "ex_date": None,
                        "pay_date": None,
                        "amount_basis": None,
                        "adjustment_date": _value(day),
                    },
                    "security_adjustments",
                    (
                        "whether the adjustment date is the ex-date is undocumented",
                        "whether the amount is raw or split-adjusted is undocumented",
                        "no historical pay date is documented for adjustment rows",
                    ),
                )
            )
    latest = saved.get("latest_dividend")
    if latest is not None and latest.payloads:
        record = latest.payloads[0]
        evidence.append(
            EventEvidence(
                EventKind.CASH_DIVIDEND,
                {
                    "amount": _value(number(record, "ex_dividend")),
                    "currency": _value(text(record, "currency")),
                    "ex_date": None,
                    "pay_date": _value(calendar_date(record, "pay_date")),
                    "amount_basis": None,
                    "last_ex_dividend_date": _value(calendar_date(record, "last_ex_dividend_date")),
                },
                "security_latest_dividend",
                ("latest record only; no dividend history with record or pay dates",),
            )
        )
    lookup = saved.get("lookup")
    if lookup is not None and lookup.payloads and flag(lookup.payloads[0], "delisted") is True:
        record = lookup.payloads[0]
        evidence.append(
            EventEvidence(
                EventKind.DELISTING,
                {
                    "last_trading_session": None,
                    "last_recorded_price_date": _value(calendar_date(record, "last_stock_price")),
                    "terminal_proceeds": None,
                },
                "security",
                (
                    "delisted is a current flag without a date or reason",
                    "last_stock_price is the last recorded price date, not a verified "
                    "delisting or last-session date",
                ),
            )
        )
    return evidence


def plan(params: Mapping[str, str]) -> tuple[PlannedRequest, ...]:
    identifier = params["identifier"]
    window: dict[str, str | int | bool | date] = {"page_size": 100}
    start, end = date_parameter(params, "start_date"), date_parameter(params, "end_date")
    if start:
        window["start_date"] = start
    if end:
        window["end_date"] = end
    return (
        PlannedRequest("lookup", "security", identifier, {}, 1),
        PlannedRequest("adjustments", "security_adjustments", identifier, window, 10),
        PlannedRequest(
            "latest_dividend", "security_latest_dividend", identifier, {}, 1, required=False
        ),
    )


def _summarize(check_id: str, kind: EventKind, assessments: Sequence[Assessment]) -> CheckResult:
    relevant = [a for a in assessments if a.kind is kind]
    if not relevant:
        return CheckResult(check_id, Outcome.INCONCLUSIVE, f"no {kind.value} evidence in sample")
    worst = max(
        (a.outcome for a in relevant),
        key=[Outcome.PASS, Outcome.INCONCLUSIVE, Outcome.UNSUPPORTED, Outcome.FAIL].index,
    )
    details = tuple(
        f"{a.kind.value}: present={list(a.present)} missing={list(a.missing)} notes={list(a.notes)}"
        for a in relevant
    )
    return CheckResult(check_id, worst, f"{len(relevant)} {kind.value} event(s) assessed", details)


def _check_schema(saved: Mapping[str, SavedRetrieval]) -> CheckResult:
    adjustments = saved.get("adjustments")
    if adjustments is None:
        return CheckResult("corporate_actions.schema", Outcome.INCONCLUSIVE, "no adjustments")
    problems: list[str] = []
    records = adjustments.records()
    rows = objects(records)
    if len(rows) != len(records):
        problems.append(f"{len(records) - len(rows)} record(s) are not JSON objects")
    for row in rows:
        day = calendar_date(row, "date")
        factor = number(row, "factor")
        if not isinstance(day, date):
            problems.append(f"row without a valid date ({day.name})")
        if not isinstance(factor, Decimal) or factor <= 0:
            problems.append(f"row dated {_value(day)} has an invalid factor")
        for name in ("dividend", "split_ratio"):
            value = number(row, name)
            if value is Missing.INVALID or (isinstance(value, Decimal) and value < 0):
                problems.append(f"row dated {_value(day)} has an invalid {name}")
    if problems:
        return CheckResult(
            "corporate_actions.schema", Outcome.FAIL, f"{len(problems)} problem(s)", tuple(problems)
        )
    if not rows:
        return CheckResult(
            "corporate_actions.schema",
            Outcome.INCONCLUSIVE,
            "no adjustment rows: absence of rows is not evidence of no corporate actions",
        )
    return CheckResult(
        "corporate_actions.schema", Outcome.PASS, f"{len(rows)} adjustment row(s) well formed"
    )


def _not_documented(check_id: str, capability: str) -> CheckResult:
    return CheckResult(
        check_id,
        Outcome.UNSUPPORTED,
        f"no documented endpoint or field provides {capability}; it remains unsupported "
        "and is never inferred",
    )


def _check_terminal(
    saved: Mapping[str, SavedRetrieval], assessments: Sequence[Assessment]
) -> CheckResult:
    lookup = saved.get("lookup")
    if lookup is None or not lookup.payloads:
        return CheckResult(
            "corporate_actions.terminal_outcome", Outcome.INCONCLUSIVE, "lookup not completed"
        )
    if flag(lookup.payloads[0], "delisted") is not True:
        return CheckResult(
            "corporate_actions.terminal_outcome",
            Outcome.INCONCLUSIVE,
            "security is not flagged delisted; terminal outcome not exercised by this sample",
        )
    return _summarize("corporate_actions.terminal_outcome", EventKind.DELISTING, assessments)


def analyze(saved: Mapping[str, SavedRetrieval], params: Mapping[str, str]) -> list[CheckResult]:
    assessments = [assess(e) for e in intrinio_evidence(saved)]
    return [
        _check_schema(saved),
        _summarize("corporate_actions.splits", EventKind.SPLIT, assessments),
        _summarize("corporate_actions.dividends", EventKind.CASH_DIVIDEND, assessments),
        _not_documented(
            "corporate_actions.acquisitions",
            "cash, stock or mixed acquisition consideration, completion or payment evidence",
        ),
        _not_documented(
            "corporate_actions.spinoffs", "spinoff distribution ratios or child securities"
        ),
        _not_documented("corporate_actions.successor_ids", "successor security identifiers"),
        _check_terminal(saved, assessments),
    ]


PROBE = Probe(
    probe_id="corporate_actions.coverage",
    title="Corporate actions and terminal outcomes",
    purpose=(
        "Determine which corporate-action and terminal-outcome evidence the documented "
        "fields provide, what is missing, and whether it could support faithful "
        "normalization without inference."
    ),
    endpoints=("security", "security_adjustments", "security_latest_dividend"),
    parameters=(
        Parameter("identifier", "ticker, FIGI or vendor id", required=True),
        Parameter("start_date", "first adjustment date (YYYY-MM-DD)"),
        Parameter("end_date", "last adjustment date (YYYY-MM-DD)"),
    ),
    checks=(
        ("corporate_actions.schema", "adjustment rows well formed (date, factor > 0)"),
        ("corporate_actions.splits", "split evidence sufficient for normalization"),
        ("corporate_actions.dividends", "dividend evidence sufficient for normalization"),
        ("corporate_actions.acquisitions", "acquisition consideration evidence"),
        ("corporate_actions.spinoffs", "spinoff distribution evidence"),
        ("corporate_actions.successor_ids", "successor security identifiers"),
        ("corporate_actions.terminal_outcome", "terminal proceeds for delisted securities"),
    ),
    uncertainties=(
        "The vendor's help pages describe splicing an acquired security's history into a "
        "successor's; whether and when this happens is unverified.",
        "Spinoffs are not mentioned in the documentation read.",
    ),
    planner=plan,
    analysis=analyze,
    max_requests=20,
)
