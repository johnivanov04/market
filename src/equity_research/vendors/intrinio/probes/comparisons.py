"""Offline comparisons across independently stored runs (I11, I12, T0).

Every input run is reloaded through ``load_run``: hashes, page sequence, continuation chain
and planned scope are verified first. Comparisons never send requests and never modify
stored snapshots; earlier and later values are reported side by side.

* ``compare_pagination`` (I12): record multisets, ordering, duplicate multiplicities and
  key-level differences across runs of an equivalent scope (page size may differ).
  A difference is never reported as a pagination failure by itself: vendor revisions or
  changed underlying data can explain it.
* ``compare_fundamentals`` (I11): fundamental records, filing and revision metadata, and
  as-reported values across snapshots of the same scope. Retrieval times are when we
  observed a response, never when a value became available; no ``KnownAt`` is created.
* ``compare_usage`` (T0): vendor-counted usage before and after a set of runs, against
  locally attempted requests and stored successful responses.

Incompatible scopes raise ``ComparisonError``. Incomplete inputs yield ``INCOMPLETE``
results with no comparison, never a comparison of partial datasets.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal

from equity_research.vendors.intrinio.artifacts import ArtifactStore, SavedRetrieval
from equity_research.vendors.intrinio.probes import exchange_prices, usage
from equity_research.vendors.intrinio.probes.framework import (
    SAMPLE_LIMITATION,
    CheckResult,
    Outcome,
    ProbeResult,
    ProbeStatus,
    RetrievalStatus,
    StoredRun,
    load_run,
)
from equity_research.vendors.intrinio.probes.registry import get_probe
from equity_research.vendors.intrinio.probes.values import as_list, as_object, objects, text

OBSERVATION_NOTE = (
    "Retrieval timestamps record when this project observed a response; they do not "
    "establish when any historical value first became available."
)
SHORT_INTERVAL_NOTE = (
    "No observed change across a short interval does not establish historical "
    "point-in-time integrity."
)


class ComparisonError(ValueError):
    """The runs cannot be compared (different probes, scopes or identities)."""


_SEVERITY = {Outcome.PASS: 0, Outcome.INCONCLUSIVE: 1, Outcome.UNSUPPORTED: 2, Outcome.FAIL: 3}


def _load(store: ArtifactStore, run_id: str, probe_id: str | None = None) -> StoredRun:
    record = store.load_run(run_id)
    found = str(record.get("probe_id"))
    if probe_id is not None and found != probe_id:
        raise ComparisonError(f"run {run_id} is a {found!r} run, expected {probe_id!r}")
    return load_run(get_probe(found), store, run_id)


def _status(run: StoredRun, label: str) -> RetrievalStatus:
    saved = run.saved.get(label)
    if saved is None:
        return RetrievalStatus(f"{run.run_id}/{label}", True, None, "not_retrieved", None, 0)
    return RetrievalStatus(
        f"{run.run_id}/{label}",
        True,
        saved.retrieval_id,
        saved.completion.value,
        saved.failure.value if saved.failure else None,
        len(saved.payloads),
    )


def _result(
    probe_id: str,
    params: Mapping[str, str],
    checks: Sequence[CheckResult],
    statuses: Sequence[RetrievalStatus],
    uncertainties: Sequence[str],
) -> ProbeResult:
    worst = max((c.outcome for c in checks), key=_SEVERITY.__getitem__, default=None)
    status = ProbeStatus.INCONCLUSIVE if worst is None else ProbeStatus(worst.value)
    return ProbeResult(
        probe_id, status, dict(params), tuple(checks), tuple(statuses),
        (SAMPLE_LIMITATION, *uncertainties),
    )  # fmt: skip


def _incomplete(
    probe_id: str, params: Mapping[str, str], statuses: Sequence[RetrievalStatus]
) -> ProbeResult:
    return ProbeResult(
        probe_id,
        ProbeStatus.INCOMPLETE,
        dict(params),
        (),
        tuple(statuses),
        (SAMPLE_LIMITATION, "An input retrieval is incomplete; nothing was compared."),
    )


def canonical(record: object) -> str:
    return json.dumps(record, sort_keys=True, default=str)


# --- I12: pagination determinism -----------------------------------------------------------


KeyFunction = Callable[[Mapping[str, object]], tuple[str, ...]]


def _key_function(endpoint_key: str) -> KeyFunction:
    if endpoint_key == "exchange_prices":
        return exchange_prices.record_key
    if endpoint_key == "security_prices":
        return lambda r: (str(r.get("date")),)
    return lambda r: (canonical(r),)


def compare_pagination(store: ArtifactStore, run_ids: Sequence[str], label: str) -> ProbeResult:
    if len(run_ids) < 2:
        raise ComparisonError("compare at least two runs")
    runs = [_load(store, run_id) for run_id in run_ids]
    params = {"label": label, "runs": ",".join(run_ids)}
    statuses = [_status(run, label) for run in runs]
    retrievals = [run.saved.get(label) for run in runs]
    if any(r is None or not r.is_complete for r in retrievals):
        return _incomplete("compare.pagination", params, statuses)
    complete = [r for r in retrievals if r is not None]
    base = complete[0]
    scope = (
        base.endpoint.key,
        base.identifier,
        {k: v for k, v in base.query.items() if k != "page_size"},
    )
    for other in complete[1:]:
        other_scope = (
            other.endpoint.key,
            other.identifier,
            {k: v for k, v in other.query.items() if k != "page_size"},
        )
        if other_scope != scope:
            raise ComparisonError("runs have different endpoints, identifiers or filters")
    key_of = _key_function(base.endpoint.key)
    sequences = [[canonical(r) for r in objects(r.records())] for r in complete]
    multisets = [Counter(seq) for seq in sequences]
    structure = tuple(
        f"{run.run_id}: {len(r.payloads)} page(s), page_size={r.query.get('page_size')}, "
        f"{len(seq)} record(s)"
        for run, r, seq in zip(runs, complete, sequences, strict=True)
    )
    content: list[str] = []
    for run, r, multiset in zip(runs[1:], complete[1:], multisets[1:], strict=True):
        if multiset == multisets[0]:
            continue
        base_keys = {key_of(o): canonical(o) for o in objects(base.records())}
        other_keys = {key_of(o): canonical(o) for o in objects(r.records())}
        missing = sorted(set(base_keys) - set(other_keys))
        added = sorted(set(other_keys) - set(base_keys))
        changed = sorted(
            k for k in set(base_keys) & set(other_keys) if base_keys[k] != other_keys[k]
        )
        multiplicity = sorted(
            k for k in multiset.keys() | multisets[0].keys() if multiset[k] != multisets[0][k]
        )
        content.append(
            f"{run.run_id} vs {runs[0].run_id}: {len(missing)} missing key(s), {len(added)} "
            f"additional, {len(changed)} changed observation(s), {len(multiplicity)} record(s) "
            "with different multiplicity"
        )
        content.extend(f"  missing {k}" for k in missing)
        content.extend(f"  additional {k}" for k in added)
        content.extend(f"  changed {k}: {base_keys[k]} -> {other_keys[k]}" for k in changed)
    checks = [
        CheckResult(
            "pagination.record_multiset",
            Outcome.INCONCLUSIVE if content else Outcome.PASS,
            (
                "record multisets differ: pagination instability, vendor revision or changed "
                "underlying data (not established which)"
                if content
                else "identical record multisets across runs (page boundaries may differ)"
            ),
            structure + tuple(content),
        )
    ]
    same_content = not content
    same_order = all(seq == sequences[0] for seq in sequences[1:])
    checks.append(
        CheckResult(
            "pagination.ordering",
            Outcome.PASS if same_content and same_order else Outcome.INCONCLUSIVE,
            "identical record order"
            if same_content and same_order
            else "order differs with identical content"
            if same_content
            else "ordering not comparable: content differs",
        )
    )
    duplicated = [
        f"{run.run_id}: {sum(n - 1 for n in m.values() if n > 1)} duplicated record(s)"
        for run, m in zip(runs, multisets, strict=True)
        if any(n > 1 for n in m.values())
    ]
    checks.append(
        CheckResult(
            "pagination.duplicates",
            Outcome.INCONCLUSIVE if duplicated else Outcome.PASS,
            "duplicated records within a run (kept)" if duplicated else "no duplicated records",
            tuple(duplicated),
        )
    )
    return _result("compare.pagination", params, checks, statuses, (OBSERVATION_NOTE,))


# --- I11: fundamental revisions ------------------------------------------------------------

LIST_LABELS = ("fundamentals_reported", "fundamentals_restated", "fundamentals_all")
IDENTITY_FIELDS = (
    "statement_code",
    "fiscal_year",
    "fiscal_period",
    "type",
    "start_date",
    "end_date",
)
FILING_FIELDS = ("filing_date",)
REVISION_FIELDS = (
    "updated_date",
    "is_latest",
    "standardized_signature",
    "reported_signature",
    "first_calculable",
    "earnings_disclosed_at",
)
_SCOPE_PARAMETERS = ("company", "statement_code", "fiscal_year", "fundamental_ids")


def _by_id(retrieval: SavedRetrieval) -> dict[str, Mapping[str, object]]:
    records: dict[str, Mapping[str, object]] = {}
    for record in objects(retrieval.records()):
        identifier = text(record, "id")
        if isinstance(identifier, str):
            records.setdefault(identifier, record)
    return records


def _reported_values(retrieval: SavedRetrieval) -> dict[tuple[str, ...], object]:
    values: dict[tuple[str, ...], object] = {}
    for item in objects(retrieval.records()):
        tag = text(as_object(item.get("xbrl_tag")) or {}, "tag")
        dimensions = tuple(canonical(d) for d in as_list(item.get("dimensions")) or [])
        values[(str(tag), *dimensions)] = item.get("value")
    return values


def _changed(
    before: Mapping[str, object], after: Mapping[str, object], fields: Sequence[str]
) -> list[str]:
    return [f for f in fields if canonical(before.get(f)) != canonical(after.get(f))]


def compare_fundamentals(store: ArtifactStore, run_ids: Sequence[str]) -> ProbeResult:
    if len(run_ids) < 2:
        raise ComparisonError("compare at least two snapshots")
    runs = [_load(store, run_id, "fundamentals.availability") for run_id in run_ids]
    base_scope = {k: runs[0].params.get(k) for k in _SCOPE_PARAMETERS}
    for run in runs[1:]:
        if {k: run.params.get(k) for k in _SCOPE_PARAMETERS} != base_scope:
            raise ComparisonError("snapshots differ in company, statement, fiscal year or ids")
    params = {"runs": ",".join(run_ids), **{k: v for k, v in base_scope.items() if v}}
    statuses = [_status(run, label) for run in runs for label in LIST_LABELS]
    if any(s.completion != "complete" for s in statuses):
        return _incomplete("compare.fundamentals", params, statuses)

    identity: list[str] = []
    records: list[str] = []
    revision: list[str] = []
    base = runs[0]
    for later in runs[1:]:
        observed = f"{base.run_id} -> {later.run_id}"
        for label in LIST_LABELS:
            before, after = _by_id(base.saved[label]), _by_id(later.saved[label])
            for fid in sorted(before.keys() & after.keys()):
                if conflict := _changed(before[fid], after[fid], IDENTITY_FIELDS):
                    identity.append(f"{observed} {label} {fid}: identity fields changed {conflict}")
                if changed := _changed(before[fid], after[fid], FILING_FIELDS):
                    records.append(
                        f"{observed} {label} {fid}: filing metadata {changed} "
                        f"{[before[fid].get(f) for f in changed]} -> "
                        f"{[after[fid].get(f) for f in changed]}"
                    )
                if changed := _changed(before[fid], after[fid], REVISION_FIELDS):
                    revision.append(
                        f"{observed} {label} {fid}: revision metadata changed {changed}"
                    )
            records.extend(
                f"{observed} {label} {fid}: removed" for fid in sorted(before.keys() - after.keys())
            )
            records.extend(
                f"{observed} {label} {fid}: newly appearing"
                for fid in sorted(after.keys() - before.keys())
            )

    values_checked = 0
    silent: list[str] = []
    revised: list[str] = []
    for later in runs[1:]:
        for label in sorted(x for x in base.saved if x.startswith("reported_financials_")):
            before_r, after_r = base.saved.get(label), later.saved.get(label)
            if (
                before_r is None
                or after_r is None
                or not (before_r.is_complete and after_r.is_complete)
            ):
                continue
            index = label.rsplit("_", 1)[1]
            meta_before = base.saved.get(f"fundamental_{index}")
            meta_after = later.saved.get(f"fundamental_{index}")
            revision_marked = bool(
                meta_before
                and meta_after
                and meta_before.payloads
                and meta_after.payloads
                and _changed(meta_before.payloads[0], meta_after.payloads[0], REVISION_FIELDS)
            )
            old, new = _reported_values(before_r), _reported_values(after_r)
            values_checked += len(old.keys() & new.keys())
            for key in sorted(old.keys() & new.keys()):
                if canonical(old[key]) == canonical(new[key]):
                    continue
                entry = (
                    f"{base.run_id} -> {later.run_id} {label} {key}: "
                    f"original {old[key]} later {new[key]}"
                )
                (revised if revision_marked else silent).append(entry)
            for key in sorted(old.keys() ^ new.keys()):
                (revised if revision_marked else silent).append(
                    f"{base.run_id} -> {later.run_id} {label} {key}: present in only one snapshot"
                )

    checks = [
        CheckResult(
            "revisions.identity_consistency",
            Outcome.FAIL if identity else Outcome.PASS,
            f"{len(identity)} record(s) changed period or statement identity under the same id"
            if identity
            else "fundamental ids keep their period and statement identity",
            tuple(identity),
        ),
        CheckResult(
            "revisions.records",
            Outcome.INCONCLUSIVE if records else Outcome.PASS,
            f"{len(records)} new, removed or re-dated record(s)"
            if records
            else "no records added, removed or re-dated",
            tuple(records),
        ),
        CheckResult(
            "revisions.revision_metadata",
            Outcome.INCONCLUSIVE if revision else Outcome.PASS,
            f"{len(revision)} record(s) with changed revision metadata"
            if revision
            else "revision metadata unchanged",
            tuple(revision),
        ),
    ]
    if silent:
        values = CheckResult(
            "revisions.values",
            Outcome.FAIL,
            f"{len(silent)} as-reported value change(s) without any revision metadata change",
            tuple(silent + revised),
        )
    elif revised:
        values = CheckResult(
            "revisions.values",
            Outcome.INCONCLUSIVE,
            f"{len(revised)} as-reported value change(s) with revision metadata; the original is "
            "kept only in our earlier snapshot",
            tuple(revised),
        )
    elif values_checked:
        values = CheckResult(
            "revisions.values", Outcome.PASS, f"{values_checked} as-reported value(s) unchanged"
        )
    else:
        values = CheckResult(
            "revisions.values",
            Outcome.INCONCLUSIVE,
            "no as-reported value snapshots to compare (supply fundamental_ids)",
        )
    checks.append(values)
    return _result(
        "compare.fundamentals", params, checks, statuses, (OBSERVATION_NOTE, SHORT_INTERVAL_NOTE)
    )


# --- T0: usage accounting -------------------------------------------------------------------


def _usage_counts(run: StoredRun) -> dict[str, tuple[Decimal | None, Decimal | None]]:
    saved = run.saved.get("usage")
    entries = usage.usage_entries(saved) if saved is not None and saved.is_complete else None
    return {
        str(e.get("access_code")): (
            usage.parse_quantity(e.get("count")),
            usage.parse_quantity(e.get("limit")),
        )
        for e in entries or []
    }


def compare_usage(
    store: ArtifactStore, before_id: str, after_id: str, between_ids: Sequence[str]
) -> ProbeResult:
    before = _load(store, before_id, "account.usage")
    after = _load(store, after_id, "account.usage")
    between = [_load(store, run_id) for run_id in between_ids]
    params = {"before": before_id, "after": after_id, "between": ",".join(between_ids)}
    statuses = [_status(before, "usage"), _status(after, "usage")]
    if any(s.completion != "complete" for s in statuses):
        return _incomplete("compare.usage", params, statuses)
    starts = [
        datetime.fromisoformat(str(r.record.get("started_at"))) for r in (before, *between, after)
    ]
    if starts != sorted(starts):
        raise ComparisonError("runs are not in chronological order (before, between..., after)")
    attempted = sum(int(str(r.record.get("requests_used", 0))) for r in between)
    successful = sum(len(s.payloads) for r in between for s in r.saved.values())
    counts_before, counts_after = _usage_counts(before), _usage_counts(after)
    details = [
        f"attempted locally between the usage calls: {attempted} "
        "(plus 1 for the second usage call)",
        f"successful responses stored: {successful} (lower bound on vendor-accepted requests)",
    ]
    deltas: list[Decimal] = []
    unknown: list[str] = []
    for code in sorted(counts_before.keys() | counts_after.keys()):
        (c0, l0), (c1, l1) = (
            counts_before.get(code, (None, None)),
            counts_after.get(code, (None, None)),
        )
        if c0 is None or c1 is None:
            unknown.append(code)
            continue
        deltas.append(c1 - c0)
        remaining = f"; remaining {l1 - c1}" if l1 is not None else "; remaining unknown"
        limit_note = f"; limit changed {l0} -> {l1}" if l0 != l1 else ""
        details.append(f"{code}: vendor-counted {c1 - c0} ({c0} -> {c1}){remaining}{limit_note}")
    if not deltas:
        consumption = CheckResult(
            "usage.consumption", Outcome.INCONCLUSIVE, "vendor usage unknown", tuple(details)
        )
    else:
        total = sum(deltas, Decimal(0))
        consistent = attempted <= total <= attempted + 1
        consumption = CheckResult(
            "usage.consumption",
            Outcome.PASS if consistent and not unknown else Outcome.INCONCLUSIVE,
            "vendor-counted usage matches local attempts"
            if consistent
            else "vendor-counted usage differs from local attempts: failed requests, other "
            "clients, several access codes or reporting lag may explain it",
            tuple(
                [*details, f"access codes with unknown counts: {unknown}"] if unknown else details
            ),
        )
    return _result(
        "compare.usage",
        params,
        [consumption],
        statuses,
        ("What the vendor counts per request is undocumented; local and vendor counts are "
         "reported separately.",),
    )  # fmt: skip
