"""Synthetic Intrinio-shaped responses and a scripted transport. No real data.

All payloads are invented for tests (identifiers like ``sec_SYN1``, round prices). They
follow the documented field names only; they are not copies of vendor responses.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from equity_research.private_data.runtime_secrets import SecretValue
from equity_research.private_data.storage import PrivateLayout, ensure_layout, validate_private_root
from equity_research.vendors.intrinio.client import ClientConfig, IntrinioClient, RequestBudget
from equity_research.vendors.intrinio.errors import TransportError
from equity_research.vendors.intrinio.transport import HttpRequest, HttpResponse

SYNTHETIC_KEY_NAME = "INTRINIO_API_KEY"
# Assembled at runtime so no credential-shaped literal exists in the repository.
SYNTHETIC_KEY_VALUE = "synthetic" + "-" + "Kq7Zp2Lm9Xv4"


class NetworkAccessError(AssertionError):
    """Raised by the Intrinio tests' network block when a test attempts network access."""


def synthetic_credential() -> SecretValue:
    return SecretValue(SYNTHETIC_KEY_NAME, SYNTHETIC_KEY_VALUE)


def body(payload: object) -> bytes:
    return json.dumps(payload).encode()


@dataclass(frozen=True)
class Reply:
    status: int = 200
    payload: object | None = None
    raw: bytes | None = None
    headers: Mapping[str, str] = field(default_factory=dict[str, str])
    error: TransportError | None = None

    def response(self) -> HttpResponse:
        data = self.raw if self.raw is not None else body(self.payload)
        return HttpResponse(self.status, {k.lower(): v for k, v in self.headers.items()}, data)


class ScriptedTransport:
    """Replies in order; records every request. Fails the test if over-used."""

    def __init__(self, replies: Iterable[Reply]) -> None:
        self.replies = list(replies)
        self.requests: list[HttpRequest] = []
        self.timeouts: list[float] = []

    def send(self, request: HttpRequest, *, timeout: float, max_bytes: int) -> HttpResponse:
        self.requests.append(request)
        self.timeouts.append(timeout)
        if not self.replies:
            raise AssertionError("transport called more often than scripted")
        reply = self.replies.pop(0)
        if reply.error is not None:
            raise reply.error
        return reply.response()


Handler = Callable[[str, dict[str, str]], Reply]


class RoutingTransport:
    """Replies by URL path and query (including ``next_page``)."""

    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.requests: list[HttpRequest] = []

    def send(self, request: HttpRequest, *, timeout: float, max_bytes: int) -> HttpResponse:
        self.requests.append(request)
        parts = urlsplit(request.url)
        reply = self.handler(parts.path, dict(parse_qsl(parts.query)))
        if reply.error is not None:
            raise reply.error
        return reply.response()


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
        self.slept: list[float] = []
        self.ticks = 0.0

    def now(self) -> datetime:
        self.current += timedelta(seconds=1)
        return self.current

    def monotonic(self) -> float:
        return self.ticks

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.ticks += seconds


def make_client(
    transport: object,
    *,
    budget: int = 100,
    config: ClientConfig | None = None,
    clock: FakeClock | None = None,
) -> IntrinioClient:
    clock = clock or FakeClock()
    return IntrinioClient(
        transport,  # type: ignore[arg-type]
        synthetic_credential(),
        RequestBudget(budget),
        config or ClientConfig(min_interval_seconds=0),
        clock=clock.now,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )


def private_layout(tmp_path: Path) -> PrivateLayout:
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    repo.mkdir(exist_ok=True)
    home.mkdir(exist_ok=True)
    layout = validate_private_root(tmp_path / "private", repository_root=repo, home=home)
    ensure_layout(layout)
    return layout


# --- synthetic record builders ------------------------------------------------------


def price_row(day: str, close: float, **overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "date": day,
        "intraperiod": False,
        "frequency": "daily",
        "open": close,
        "high": close + 1,
        "low": close - 1,
        "close": close,
        "volume": 1000,
        "adj_open": close,
        "adj_high": close + 1,
        "adj_low": close - 1,
        "adj_close": close,
        "adj_volume": 1000,
        "factor": 1,
        "split_ratio": 1,
        "dividend": 0,
    }
    row.update(overrides)
    return row


def prices_page(rows: list[dict[str, object]], next_page: str | None) -> dict[str, object]:
    return {"stock_prices": rows, "security": {"id": "sec_SYN1"}, "next_page": next_page}


def security(identifier: str, ticker: str, **overrides: object) -> dict[str, object]:
    record: dict[str, object] = {
        "id": identifier,
        "company_id": "com_SYN1",
        "ticker": ticker,
        "code": "EQS",
        "composite_figi": f"FIGI{identifier[-4:]}",
        "share_class_figi": f"SCF{identifier[-4:]}",
        "exchange_mic": "USCOMP",
    }
    record.update(overrides)
    return record


def history_row(
    identifier: str, ticker: str, first: str | None, last: str | None
) -> dict[str, object]:
    return {
        "id": identifier,
        "ticker": ticker,
        "name": "Synthetic Corp",
        "security_code": "EQS",
        "composite_figi": f"FIGI{identifier[-4:]}",
        "first_price_date": first,
        "last_price_date": last,
    }


def fundamental(identifier: str, **overrides: object) -> dict[str, object]:
    record: dict[str, object] = {
        "id": identifier,
        "statement_code": "income_statement",
        "fiscal_year": 2024,
        "fiscal_period": "Q1",
        "type": "QTR",
        "start_date": "2024-01-01",
        "end_date": "2024-03-31",
        "filing_date": "2024-05-02T16:05:00-04:00",
        "is_latest": True,
        "updated_date": "2024-05-02T16:30:00-04:00",
    }
    record.update(overrides)
    return record


# --- stored-run helpers (Phase 1D.1C) ------------------------------------------------


def saved_retrieval(
    key: str, *payloads: object, completion: str = "complete", failure: str | None = None
) -> object:
    """A ``SavedRetrieval`` built from synthetic payloads (decoded exactly like stored pages)."""
    from equity_research.vendors.intrinio.artifacts import SavedRetrieval
    from equity_research.vendors.intrinio.client import decode_json_object
    from equity_research.vendors.intrinio.endpoints import endpoint
    from equity_research.vendors.intrinio.errors import FailureCategory
    from equity_research.vendors.intrinio.pagination import Completion

    return SavedRetrieval(
        retrieval_id=f"syn-{key}",
        endpoint=endpoint(key),
        identifier="SYN",
        query={},
        completion=Completion(completion),
        failure=FailureCategory(failure) if failure else None,
        detail="synthetic",
        payloads=tuple(decode_json_object(body(p)) for p in payloads),
        started_at="2026-12-07T00:00:00+00:00",
        completed_at="2026-12-07T00:00:01+00:00",
    )


def store_run(
    layout: PrivateLayout,
    probe_id: str,
    params: dict[str, str],
    handler: Handler,
    *,
    budget: int = 100,
    clock: FakeClock | None = None,
) -> str:
    """Execute a probe against a synthetic routing transport; return the stored run id."""
    from equity_research.vendors.intrinio.artifacts import ArtifactStore
    from equity_research.vendors.intrinio.probes.framework import execute_probe
    from equity_research.vendors.intrinio.probes.registry import get_probe

    run = execute_probe(
        get_probe(probe_id),
        params,
        client=make_client(RoutingTransport(handler), budget=budget, clock=clock),
        store=ArtifactStore(layout),
        client_version="synthetic",
        mode="synthetic",
    )
    return run.run_id
