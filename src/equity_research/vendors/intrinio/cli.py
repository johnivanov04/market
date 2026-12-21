"""Probe command line. Offline by default; live requests need explicit opt-in.

Usage::

    uv run python -m equity_research.vendors.intrinio.cli list
    uv run python -m equity_research.vendors.intrinio.cli describe prices.daily
    uv run python -m equity_research.vendors.intrinio.cli plan prices.daily --param identifier=XYZ
    uv run python -m equity_research.vendors.intrinio.cli analyze <run_id>
    uv run python -m equity_research.vendors.intrinio.cli compare pagination <run> <run>
    uv run python -m equity_research.vendors.intrinio.cli compare fundamentals <run> <run>
    uv run python -m equity_research.vendors.intrinio.cli compare usage <before> <after> \\
        --between <run>...
    uv run python -m equity_research.vendors.intrinio.cli evaluate --run <run> ... \\
        [--manual evidence.json]
    uv run python -m equity_research.vendors.intrinio.cli run prices.daily --param identifier=XYZ
    uv run python -m equity_research.vendors.intrinio.cli run prices.daily --param ... \\
        --live --max-requests 25

``list``, ``describe``, ``plan`` and ``run`` without ``--live`` read no credential,
touch no storage and send nothing. ``analyze``, ``compare`` and ``evaluate`` read only
previously stored responses.
``run --live`` requires an explicit request budget, a valid private storage root and the
``INTRINIO_API_KEY`` environment variable; credentials are never accepted as arguments.
Terminal output contains statuses and counts only; details go to private reports.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path

from equity_research.private_data.runtime_secrets import MissingCredentialError, load_secret
from equity_research.private_data.storage import (
    PrivateStorageError,
    check_layout,
    find_repository_root,
    resolve_private_root,
)
from equity_research.vendors.intrinio.acceptance import (
    CriterionStatus,
    ManualEvidence,
    area_rollup,
    candidate_outcome,
    evaluate_criteria,
)
from equity_research.vendors.intrinio.artifacts import ArtifactError, ArtifactStore
from equity_research.vendors.intrinio.client import (
    CREDENTIAL_ENV,
    ClientConfig,
    IntrinioClient,
    RequestBudget,
)
from equity_research.vendors.intrinio.endpoints import documentation_url, endpoint
from equity_research.vendors.intrinio.probes.comparisons import (
    ComparisonError,
    compare_fundamentals,
    compare_pagination,
    compare_usage,
)
from equity_research.vendors.intrinio.probes.framework import (
    Probe,
    ProbeParameterError,
    ProbeResult,
    analyze_run,
    execute_probe,
)
from equity_research.vendors.intrinio.probes.registry import PROBES, get_probe
from equity_research.vendors.intrinio.transport import Transport, UrllibTransport


def make_transport() -> Transport:
    """The real transport. Created only inside ``run --live``."""
    return UrllibTransport()


def client_version() -> str:
    try:
        version = metadata.version("equity-research")
    except metadata.PackageNotFoundError:
        version = "unknown"
    try:
        revision = subprocess.run(
            ["git", "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        revision = ""
    return f"equity-research {version}" + (f" (git {revision})" if revision else "")


def _store() -> ArtifactStore:
    layout = resolve_private_root(
        os.environ, repository_root=find_repository_root(Path.cwd()), home=Path.home()
    )
    problems = check_layout(layout)
    if problems:
        raise PrivateStorageError(
            "private storage is not ready (run the storage init command first):\n  "
            + "\n  ".join(problems)
        )
    return ArtifactStore(layout)


def _params(values: Sequence[str]) -> dict[str, str]:
    params: dict[str, str] = {}
    for item in values:
        name, separator, value = item.partition("=")
        if not separator or not name:
            raise ProbeParameterError(f"--param expects NAME=VALUE, got {item!r}")
        if name in params:
            raise ProbeParameterError(f"parameter {name!r} given twice")
        params[name] = value
    return params


def _describe(probe: Probe) -> list[str]:
    lines = [f"{probe.probe_id}: {probe.title}", f"  {probe.purpose}", "  parameters:"]
    for p in probe.parameters:
        marker = "required" if p.required else f"default {p.default}" if p.default else "optional"
        lines.append(f"    {p.name} ({marker}): {p.description}")
    lines.append("  endpoints:")
    for key in probe.endpoints:
        target = endpoint(key)
        lines.append(f"    {target.method} {target.path}  [{documentation_url(target)}]")
    lines.append("  checks:")
    lines.extend(f"    {check_id}: {text}" for check_id, text in probe.checks)
    lines.append(f"  request cap: {probe.max_requests}")
    return lines


def _plan_lines(probe: Probe, params: dict[str, str]) -> list[str]:
    planned = probe.plan(params)
    lines = [f"dry run for {probe.probe_id}: nothing is sent, no credential is read"]
    for request in planned:
        kind = "required" if request.required else "optional"
        lines.append(f"  {request.label} ({kind}, up to {request.max_pages} page(s)):")
        lines.append(f"    GET {request.url()}")
    lines.append(
        f"  pages planned: {sum(r.max_pages for r in planned)}; retries count against the "
        f"budget; probe request cap {probe.max_requests}"
    )
    lines.append("  authentication: Authorization header at send time (never shown or stored)")
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m equity_research.vendors.intrinio.cli",
        description="Intrinio validation probes (offline unless 'run --live').",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list probes")
    describe = sub.add_parser("describe", help="describe one probe")
    describe.add_argument("probe")
    plan = sub.add_parser("plan", help="show the request plan (dry run)")
    plan.add_argument("probe")
    plan.add_argument("--param", action="append", default=[], metavar="NAME=VALUE")
    analyze = sub.add_parser("analyze", help="re-analyse a stored run offline")
    analyze.add_argument("run_id")
    run = sub.add_parser("run", help="dry run by default; --live sends requests")
    run.add_argument("probe")
    run.add_argument("--param", action="append", default=[], metavar="NAME=VALUE")
    run.add_argument("--live", action="store_true", help="explicitly send live requests")
    run.add_argument("--max-requests", type=int, help="hard request budget (required with --live)")
    compare = sub.add_parser("compare", help="compare stored runs offline (I11, I12, T0)")
    kinds = compare.add_subparsers(dest="kind", required=True)
    pagination = kinds.add_parser("pagination", help="record sets across runs (I12)")
    pagination.add_argument("run_ids", nargs="+")
    pagination.add_argument("--label", default="exchange_prices")
    revisions = kinds.add_parser("fundamentals", help="fundamental snapshots (I11)")
    revisions.add_argument("run_ids", nargs="+")
    usage_cmd = kinds.add_parser("usage", help="vendor usage vs local requests (T0)")
    usage_cmd.add_argument("before")
    usage_cmd.add_argument("after")
    usage_cmd.add_argument("--between", nargs="*", default=[])
    evaluate = sub.add_parser("evaluate", help="evaluate acceptance criteria offline")
    evaluate.add_argument("--run", action="append", default=[], metavar="RUN_ID")
    evaluate.add_argument("--compare-pagination", action="append", default=[], metavar="RUN,RUN")
    evaluate.add_argument("--compare-fundamentals", action="append", default=[], metavar="RUN,RUN")
    evaluate.add_argument("--compare-usage", action="append", default=[], metavar="BEFORE,AFTER")
    evaluate.add_argument("--manual", type=Path, help="private JSON of manual evidence")
    args = parser.parse_args(argv)

    try:
        if args.command == "list":
            for probe in PROBES.values():
                print(f"{probe.probe_id}: {probe.title}")
            return 0
        if args.command == "describe":
            print("\n".join(_describe(get_probe(args.probe))))
            return 0
        if args.command == "plan" or (args.command == "run" and not args.live):
            probe = get_probe(args.probe)
            print("\n".join(_plan_lines(probe, _params(args.param))))
            if args.command == "run":
                print("not executed: add --live and --max-requests N to send requests")
            return 0
        if args.command == "analyze":
            store = _store()
            run_record = store.load_run(args.run_id)
            probe = get_probe(str(run_record.get("probe_id")))
            result = analyze_run(probe, store, args.run_id)
            report_name = f"{args.run_id}.reanalysis.{uuid.uuid4().hex[:8]}"
            report = {"run_id": args.run_id, **result.report()}
            path = store.save_report(report_name, report)
            print("\n".join(result.summary_lines()))
            print(f"private report: {path}")
            return 0
        if args.command == "compare":
            return _compare(_store(), args)
        if args.command == "evaluate":
            return _evaluate(_store(), args)
        return _run_live(get_probe(args.probe), _params(args.param), args.max_requests)
    except (KeyError, ProbeParameterError, ComparisonError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except (PrivateStorageError, ArtifactError, MissingCredentialError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


def _ids(value: str) -> list[str]:
    return [item for item in value.split(",") if item]


def _comparison(store: ArtifactStore, kind: str, ids: Sequence[str], label: str) -> ProbeResult:
    if kind == "pagination":
        return compare_pagination(store, ids, label)
    if kind == "fundamentals":
        return compare_fundamentals(store, ids)
    if len(ids) < 2:
        raise ComparisonError("usage comparison needs BEFORE and AFTER run ids")
    return compare_usage(store, ids[0], ids[-1], ids[1:-1])


def _compare(store: ArtifactStore, args: argparse.Namespace) -> int:
    usage_ids = [args.before, *args.between, args.after] if args.kind == "usage" else []
    ids = usage_ids or list(args.run_ids)
    result = _comparison(store, args.kind, ids, getattr(args, "label", ""))
    path = store.save_report(f"compare-{args.kind}-{uuid.uuid4().hex[:12]}", result.report())
    print("\n".join(result.summary_lines()))
    print(f"private report: {path}")
    return 0


def _manual_evidence(path: Path | None) -> dict[str, ManualEvidence]:
    if path is None:
        return {}
    try:
        loaded = json.loads(path.read_text())
        entries = {
            str(key): ManualEvidence(CriterionStatus(value["status"]), str(value["evidence"]))
            for key, value in loaded.items()
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise ProbeParameterError(
            f"invalid manual evidence file ({type(error).__name__})"
        ) from None
    return entries


def _evaluate(store: ArtifactStore, args: argparse.Namespace) -> int:
    results: list[ProbeResult] = []
    for run_id in args.run:
        probe = get_probe(str(store.load_run(run_id).get("probe_id")))
        results.append(analyze_run(probe, store, run_id))
    for spec in args.compare_pagination:
        label, _, runs = spec.rpartition(":")
        results.append(compare_pagination(store, _ids(runs), label or "exchange_prices"))
    for spec in args.compare_fundamentals:
        results.append(compare_fundamentals(store, _ids(spec)))
    for spec in args.compare_usage:
        results.append(_comparison(store, "usage", _ids(spec), ""))
    evaluated = evaluate_criteria(results, _manual_evidence(args.manual))
    outcome, reasons = candidate_outcome(evaluated)
    worksheet = {
        "inputs": {
            "runs": args.run,
            "compare_pagination": args.compare_pagination,
            "compare_fundamentals": args.compare_fundamentals,
            "compare_usage": args.compare_usage,
        },
        "results": [r.report() for r in results],
        "criteria": [
            {
                "criterion_id": r.criterion.criterion_id,
                "area": r.criterion.area,
                "category": r.criterion.category.value,
                "mandatory": r.criterion.mandatory,
                "status": r.status.value,
                "notes": list(r.notes),
            }
            for r in evaluated
        ],
        "candidate_outcome": outcome.value,
        "reasons": list(reasons),
        "area_rollup": {k: v.value for k, v in area_rollup(evaluated).items()},
        "note": "Advisory only; the recorded vendor decision is unchanged.",
    }
    path = store.save_report(f"evaluation-{uuid.uuid4().hex[:12]}", worksheet)
    for r in evaluated:
        marker = "mandatory" if r.criterion.mandatory else "optional"
        print(f"{r.criterion.criterion_id} ({marker}): {r.status.value}")
    print(f"candidate outcome (advisory): {outcome.value}")
    print(f"private worksheet: {path}")
    return 0


def _run_live(probe: Probe, params: dict[str, str], max_requests: int | None) -> int:
    if max_requests is None or not 1 <= max_requests <= probe.max_requests:
        raise ProbeParameterError(
            f"--live requires --max-requests between 1 and {probe.max_requests}"
        )
    probe.plan(params)  # validate before touching storage or credentials
    store = _store()
    credential = load_secret(os.environ, CREDENTIAL_ENV)
    client = IntrinioClient(
        make_transport(), credential, RequestBudget(max_requests), ClientConfig()
    )
    outcome = execute_probe(
        probe, params, client=client, store=store, client_version=client_version(), mode="live"
    )
    print("\n".join(outcome.result.summary_lines()))
    print(f"requests used: {client.budget.used} of {max_requests}")
    print(f"run id: {outcome.run_id}")
    print(f"private report: {outcome.report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
