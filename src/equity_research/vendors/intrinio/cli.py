"""Probe command line. Offline by default; live requests need explicit opt-in.

Usage::

    uv run python -m equity_research.vendors.intrinio.cli list
    uv run python -m equity_research.vendors.intrinio.cli describe prices.daily
    uv run python -m equity_research.vendors.intrinio.cli plan prices.daily --param identifier=XYZ
    uv run python -m equity_research.vendors.intrinio.cli analyze <run_id>
    uv run python -m equity_research.vendors.intrinio.cli run prices.daily --param identifier=XYZ
    uv run python -m equity_research.vendors.intrinio.cli run prices.daily --param ... \\
        --live --max-requests 25

``list``, ``describe``, ``plan`` and ``run`` without ``--live`` read no credential,
touch no storage and send nothing. ``analyze`` reads only previously stored responses.
``run --live`` requires an explicit request budget, a valid private storage root and the
``INTRINIO_API_KEY`` environment variable; credentials are never accepted as arguments.
Terminal output contains statuses and counts only; details go to private reports.
"""

from __future__ import annotations

import argparse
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
from equity_research.vendors.intrinio.artifacts import ArtifactError, ArtifactStore
from equity_research.vendors.intrinio.client import (
    CREDENTIAL_ENV,
    ClientConfig,
    IntrinioClient,
    RequestBudget,
)
from equity_research.vendors.intrinio.endpoints import documentation_url, endpoint
from equity_research.vendors.intrinio.probes.framework import (
    Probe,
    ProbeParameterError,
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
        return _run_live(get_probe(args.probe), _params(args.param), args.max_requests)
    except (KeyError, ProbeParameterError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except (PrivateStorageError, ArtifactError, MissingCredentialError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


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
