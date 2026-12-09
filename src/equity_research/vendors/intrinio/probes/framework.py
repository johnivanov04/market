"""Probe framework: planning, retrieval, local analysis and reporting, kept separate.

* **Planning** (``Probe.plan``) turns parameters into ``PlannedRequest`` values. It needs
  no credential, no storage and no network.
* **Retrieval** (``execute_probe``) sends the planned requests through an injected
  client, stores every response privately and writes a run manifest.
* **Analysis** (``evaluate``) works only on retrievals reloaded from private storage, so
  a live run and a later offline rerun analyse identical bytes.
* **Reporting**: ``ProbeResult.report`` is the private detailed report (it can contain
  vendor values); ``ProbeResult.summary_lines`` contains statuses and counts only.

Status rules. A required retrieval that was denied (401/403) makes the probe
``ACCESS_DENIED``; an unexpected response structure makes it ``UNSUPPORTED``; a failed or
truncated retrieval makes it ``INCOMPLETE``; a 404 makes it ``INCONCLUSIVE`` (endpoint or
identifier not found is not an empty dataset). Otherwise the worst check outcome wins:
``FAIL`` > ``UNSUPPORTED`` > ``INCONCLUSIVE`` > ``PASS``. A successful response is not a
successful data-quality result, and no probe result establishes complete historical
coverage: every report states that it is sample-limited.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path

from equity_research.vendors.intrinio.artifacts import (
    ArtifactError,
    ArtifactStore,
    SavedRetrieval,
    query_text,
)
from equity_research.vendors.intrinio.client import IntrinioClient
from equity_research.vendors.intrinio.endpoints import QueryValue, build_url, endpoint
from equity_research.vendors.intrinio.errors import FailureCategory
from equity_research.vendors.intrinio.pagination import retrieve
from equity_research.vendors.intrinio.probes.values import as_object

SAMPLE_LIMITATION = (
    "Sample-limited: results describe only the identifiers and date ranges retrieved. "
    "They do not establish complete historical coverage."
)


class ProbeStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"
    ACCESS_DENIED = "ACCESS_DENIED"
    UNSUPPORTED = "UNSUPPORTED"
    INCOMPLETE = "INCOMPLETE"


class Outcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    INCONCLUSIVE = "INCONCLUSIVE"
    UNSUPPORTED = "UNSUPPORTED"


_SEVERITY: Mapping[Outcome, int] = {
    Outcome.PASS: 0,
    Outcome.INCONCLUSIVE: 1,
    Outcome.UNSUPPORTED: 2,
    Outcome.FAIL: 3,
}


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One check. ``summary`` must not contain vendor values; ``details`` may (private)."""

    check_id: str
    outcome: Outcome
    summary: str
    details: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PlannedRequest:
    label: str
    endpoint_key: str
    identifier: str | None
    query: Mapping[str, QueryValue]
    max_pages: int
    required: bool = True

    def url(self) -> str:
        """The unauthenticated request URL (authentication is a header, never shown)."""
        return build_url(endpoint(self.endpoint_key), self.identifier, self.query)


@dataclass(frozen=True, slots=True)
class Parameter:
    name: str
    description: str
    required: bool = False
    default: str | None = None


class ProbeParameterError(ValueError):
    """Invalid probe parameters. Nothing was planned or sent."""


def int_parameter(params: Mapping[str, str], name: str, low: int, high: int) -> int:
    try:
        value = int(params[name])
    except ValueError:
        raise ProbeParameterError(f"{name} must be an integer") from None
    if not low <= value <= high:
        raise ProbeParameterError(f"{name} must be between {low} and {high}")
    return value


def date_parameter(params: Mapping[str, str], name: str) -> date | None:
    value = params.get(name)
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ProbeParameterError(f"{name} must be an ISO date (YYYY-MM-DD)") from None


Analysis = Callable[[Mapping[str, SavedRetrieval], Mapping[str, str]], list[CheckResult]]


@dataclass(frozen=True, slots=True)
class Probe:
    probe_id: str
    title: str
    purpose: str
    endpoints: tuple[str, ...]
    parameters: tuple[Parameter, ...]
    checks: tuple[tuple[str, str], ...]
    uncertainties: tuple[str, ...]
    planner: Callable[[Mapping[str, str]], tuple[PlannedRequest, ...]] = field(repr=False)
    analysis: Analysis = field(repr=False)
    max_requests: int = 50
    """Upper bound on HTTP attempts for one live run of this probe."""

    def resolve_parameters(self, given: Mapping[str, str]) -> dict[str, str]:
        known = {p.name for p in self.parameters}
        unknown = sorted(set(given) - known)
        if unknown:
            raise ProbeParameterError(f"unknown parameter(s) for {self.probe_id}: {unknown}")
        resolved: dict[str, str] = {
            p.name: p.default for p in self.parameters if p.default is not None
        }
        resolved.update(given)
        missing = [p.name for p in self.parameters if p.required and not resolved.get(p.name)]
        if missing:
            raise ProbeParameterError(f"missing required parameter(s): {missing}")
        return resolved

    def plan(self, given: Mapping[str, str]) -> tuple[PlannedRequest, ...]:
        params = self.resolve_parameters(given)
        try:
            planned = self.planner(params)
            for request in planned:
                request.url()  # validate identifiers and parameters now
        except ProbeParameterError:
            raise
        except ValueError as error:
            raise ProbeParameterError(str(error)) from None
        labels = [request.label for request in planned]
        if len(labels) != len(set(labels)):
            raise ProbeParameterError("duplicate request labels in plan")
        if sum(request.max_pages for request in planned) > self.max_requests:
            raise ProbeParameterError(
                f"plan needs more pages than the probe's request cap ({self.max_requests})"
            )
        return planned


@dataclass(frozen=True, slots=True)
class RetrievalStatus:
    label: str
    required: bool
    retrieval_id: str | None
    completion: str
    failure: str | None
    pages: int


@dataclass(frozen=True, slots=True)
class ProbeResult:
    probe_id: str
    status: ProbeStatus
    parameters: Mapping[str, str]
    checks: tuple[CheckResult, ...]
    retrievals: tuple[RetrievalStatus, ...]
    uncertainties: tuple[str, ...]

    def report(self) -> dict[str, object]:
        """The private detailed report. It may contain vendor values."""
        return {
            "probe_id": self.probe_id,
            "status": self.status.value,
            "parameters": dict(self.parameters),
            "retrievals": [vars_of(r) for r in self.retrievals],
            "checks": [
                {
                    "check_id": c.check_id,
                    "outcome": c.outcome.value,
                    "summary": c.summary,
                    "details": list(c.details),
                }
                for c in self.checks
            ],
            "uncertainties": list(self.uncertainties),
        }

    def summary_lines(self) -> list[str]:
        """Statuses and counts only: safe to print to a terminal."""
        lines = [f"probe {self.probe_id}: {self.status.value}"]
        for r in self.retrievals:
            failure = f", failure={r.failure}" if r.failure else ""
            lines.append(f"  retrieval {r.label}: {r.completion}, pages={r.pages}{failure}")
        for c in self.checks:
            lines.append(f"  check {c.check_id}: {c.outcome.value}")
        lines.append(f"  uncertainties: {len(self.uncertainties)} (see the private report)")
        return lines


def vars_of(status: RetrievalStatus) -> dict[str, object]:
    return {
        "label": status.label,
        "required": status.required,
        "retrieval_id": status.retrieval_id,
        "completion": status.completion,
        "failure": status.failure,
        "pages": status.pages,
    }


def _retrieval_override(failure: FailureCategory | None, complete: bool) -> ProbeStatus | None:
    if complete:
        return None
    if failure in (FailureCategory.AUTHENTICATION, FailureCategory.AUTHORIZATION):
        return ProbeStatus.ACCESS_DENIED
    if failure in (FailureCategory.UNSUPPORTED_STRUCTURE, FailureCategory.MALFORMED_RESPONSE):
        return ProbeStatus.UNSUPPORTED
    if failure is FailureCategory.NOT_FOUND:
        return ProbeStatus.INCONCLUSIVE
    return ProbeStatus.INCOMPLETE


_OVERRIDE_ORDER = (
    ProbeStatus.ACCESS_DENIED,
    ProbeStatus.UNSUPPORTED,
    ProbeStatus.INCOMPLETE,
    ProbeStatus.INCONCLUSIVE,
)


def evaluate(
    probe: Probe,
    params: Mapping[str, str],
    planned: Sequence[PlannedRequest],
    saved: Mapping[str, SavedRetrieval],
) -> ProbeResult:
    """Analyse saved retrievals. Only complete retrievals reach the checks."""
    statuses: list[RetrievalStatus] = []
    overrides: list[ProbeStatus] = []
    uncertainties = [SAMPLE_LIMITATION, *probe.uncertainties]
    complete: dict[str, SavedRetrieval] = {}
    for request in planned:
        retrieval = saved.get(request.label)
        if retrieval is None:
            statuses.append(
                RetrievalStatus(request.label, request.required, None, "not_retrieved", None, 0)
            )
            if request.required:
                overrides.append(ProbeStatus.INCOMPLETE)
            else:
                uncertainties.append(
                    f"Optional retrieval {request.label!r} was not run; checks that need it "
                    "are inconclusive."
                )
            continue
        statuses.append(
            RetrievalStatus(
                label=request.label,
                required=request.required,
                retrieval_id=retrieval.retrieval_id,
                completion=retrieval.completion.value,
                failure=retrieval.failure.value if retrieval.failure else None,
                pages=len(retrieval.payloads),
            )
        )
        override = _retrieval_override(retrieval.failure, retrieval.is_complete)
        if override is None:
            complete[request.label] = retrieval
        elif request.required:
            overrides.append(override)
        else:
            uncertainties.append(
                f"Optional retrieval {request.label!r} did not complete "
                f"({retrieval.completion}); checks that need it are inconclusive."
            )
        if retrieval.failure is FailureCategory.NOT_FOUND:
            uncertainties.append(
                f"{request.label!r} returned 404: the endpoint or identifier was not found. "
                "This is not evidence of an empty dataset."
            )
    checks = tuple(probe.analysis(complete, params))
    status = next((s for s in _OVERRIDE_ORDER if s in overrides), None)
    if status is None:
        worst = max((c.outcome for c in checks), key=_SEVERITY.__getitem__, default=None)
        status = ProbeStatus.INCONCLUSIVE if worst is None else ProbeStatus(worst.value)
    return ProbeResult(
        probe_id=probe.probe_id,
        status=status,
        parameters=dict(params),
        checks=checks,
        retrievals=tuple(statuses),
        uncertainties=tuple(uncertainties),
    )


@dataclass(frozen=True, slots=True)
class ProbeRun:
    run_id: str
    result: ProbeResult
    run_manifest: Path
    report: Path


def execute_probe(
    probe: Probe,
    given: Mapping[str, str],
    *,
    client: IntrinioClient,
    store: ArtifactStore,
    client_version: str,
    mode: str,
) -> ProbeRun:
    """Retrieve, store, reload and analyse. Every response is stored before analysis."""
    params = probe.resolve_parameters(given)
    planned = probe.plan(params)
    started: datetime = client.now()
    run_id = ArtifactStore.new_id(probe.probe_id.replace(".", "-"), started)
    retrieval_ids: dict[str, str] = {}
    for request in planned:
        target = endpoint(request.endpoint_key)
        retrieval_id = f"{run_id}-{request.label}"
        writer = store.begin_retrieval(
            retrieval_id,
            target,
            request.identifier,
            request.query,
            started_at=client.now(),
            client_version=client_version,
        )
        retrieval = retrieve(
            client,
            target,
            request.identifier,
            request.query,
            max_pages=request.max_pages,
            on_page=writer.write_page,  # each page is persisted as soon as it arrives
        )
        writer.finish(retrieval)
        retrieval_ids[request.label] = retrieval_id
    run_manifest = store.save_run(
        run_id,
        {
            "run_id": run_id,
            "probe_id": probe.probe_id,
            "mode": mode,
            "parameters": params,
            "retrievals": retrieval_ids,
            "requests_used": client.budget.used,
            "request_budget": client.budget.max_requests,
            "started_at": started.isoformat(),
            "completed_at": client.now().isoformat(),
            "client_version": client_version,
        },
    )
    result = analyze_run(probe, store, run_id)
    report = store.save_report(run_id, result.report())
    return ProbeRun(run_id=run_id, result=result, run_manifest=run_manifest, report=report)


@dataclass(frozen=True, slots=True)
class StoredRun:
    """A stored run reloaded and validated against its probe's plan."""

    run_id: str
    record: Mapping[str, object]
    params: Mapping[str, str]
    planned: tuple[PlannedRequest, ...]
    saved: Mapping[str, SavedRetrieval]


def analyze_run(probe: Probe, store: ArtifactStore, run_id: str) -> ProbeResult:
    """Offline analysis of a stored run. Sends nothing."""
    run = load_run(probe, store, run_id)
    return evaluate(probe, run.params, run.planned, run.saved)


def load_run(probe: Probe, store: ArtifactStore, run_id: str) -> StoredRun:
    """Reload a run, checking every retrieval against the planned scope of its label."""
    run = store.load_run(run_id)
    if run.get("probe_id") != probe.probe_id:
        raise ProbeParameterError(f"run {run_id} belongs to probe {run.get('probe_id')!r}")
    params_value = as_object(run.get("parameters"))
    retrievals_value = as_object(run.get("retrievals"))
    if params_value is None or retrievals_value is None:
        raise ProbeParameterError("run manifest is malformed")
    params = {key: str(value) for key, value in params_value.items()}
    ids = {key: str(value) for key, value in retrievals_value.items()}
    planned = {request.label: request for request in probe.plan(params)}
    saved: dict[str, SavedRetrieval] = {}
    for label, retrieval_id in ids.items():
        request = planned.get(label)
        if request is None:
            raise ArtifactError(f"run {run_id} lists retrieval {label!r}, which the plan lacks")
        retrieval = store.load_retrieval(retrieval_id)
        expected_query = {k: query_text(v) for k, v in request.query.items()}
        if (
            retrieval.endpoint.key != request.endpoint_key
            or retrieval.identifier != request.identifier
            or dict(retrieval.query) != expected_query
        ):
            raise ArtifactError(
                f"retrieval {retrieval_id} does not match the planned scope of {label!r} "
                "(endpoint, identifier or query differ)"
            )
        saved[label] = retrieval
    return StoredRun(run_id, run, params, tuple(planned.values()), saved)
