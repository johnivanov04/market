# Manifest-tampering cases edit untyped JSON through lambdas.
# pyright: reportUnknownLambdaType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false
"""Phase 1D.1B hardening: transport limits, credential echo, artifact integrity, semantics.

Synthetic responses, fake streams and temporary roots only; the network is blocked.
"""

import http.client
import io
import json
import urllib.request
from pathlib import Path
from urllib.parse import quote, quote_plus

import pytest

from equity_research.private_data.runtime_secrets import SecretValue
from equity_research.private_data.storage import PRIVATE_ROOT_ENV, Area, PrivateLayout
from equity_research.vendors.intrinio import cli
from equity_research.vendors.intrinio.artifacts import ArtifactError, ArtifactStore
from equity_research.vendors.intrinio.client import ClientConfig, IntrinioClient, RequestBudget
from equity_research.vendors.intrinio.endpoints import API_ORIGIN, endpoint
from equity_research.vendors.intrinio.errors import FailureCategory, IntrinioError, TransportError
from equity_research.vendors.intrinio.pagination import Completion, retrieve
from equity_research.vendors.intrinio.probes import (
    corporate_actions,
    fundamentals,
    identity,
    prices,
)
from equity_research.vendors.intrinio.probes.framework import (
    Outcome,
    ProbeStatus,
    analyze_run,
    evaluate,
    execute_probe,
)
from equity_research.vendors.intrinio.transport import HttpRequest, UrllibTransport
from support.synthetic_intrinio import (
    SYNTHETIC_KEY_VALUE,
    FakeClock,
    Reply,
    RoutingTransport,
    ScriptedTransport,
    make_client,
    price_row,
    prices_page,
    private_layout,
)

PRICES = endpoint("security_prices")
URL = f"{API_ORIGIN}/securities/SYN/prices"


# --- 1. transport limits -------------------------------------------------------------------


class FakeStream:
    def __init__(self, data: bytes, headers: dict[str, str], *, fail_after: int | None = None):
        self.status = 200
        self.headers = headers
        self._data = io.BytesIO(data)
        self._fail_after = fail_after
        self.read_sizes: list[int] = []

    def __enter__(self) -> "FakeStream":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, size: int) -> bytes:
        self.read_sizes.append(size)
        if self._fail_after is not None and self._data.tell() >= self._fail_after:
            raise http.client.IncompleteRead(b"partial " + SYNTHETIC_KEY_VALUE.encode(), 10)
        return self._data.read(size)


def _send(stream: FakeStream, max_bytes: int = 100) -> bytes:
    transport = UrllibTransport()

    class Opener:
        def open(self, prepared: object, timeout: float) -> FakeStream:
            return stream

    transport._opener = Opener()  # type: ignore[assignment]  # pyright: ignore[reportPrivateUsage]
    return transport.send(HttpRequest("GET", URL), timeout=1, max_bytes=max_bytes).body


@pytest.mark.parametrize("variable", ["HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"])
def test_environment_proxies_are_ignored(monkeypatch: pytest.MonkeyPatch, variable: str) -> None:
    monkeypatch.setenv(variable, "http://proxy.example.invalid:3128")
    transport = UrllibTransport()
    handlers = transport._opener.handlers  # type: ignore[attr-defined]  # pyright: ignore[reportPrivateUsage]
    # urllib omits the empty ProxyHandler, and its default (environment) one is replaced.
    active = [
        h
        for h in handlers
        if isinstance(h, urllib.request.ProxyHandler) and h.proxies  # type: ignore[attr-defined]
    ]
    assert active == []


def test_body_matching_content_length_is_returned_exactly() -> None:
    assert _send(FakeStream(b'{"a": 1}', {"Content-Length": "8"})) == b'{"a": 1}'
    assert _send(FakeStream(b'{"a": 1}', {})) == b'{"a": 1}'  # no declared length


def test_declared_oversize_is_refused_before_reading() -> None:
    stream = FakeStream(b"x" * 10, {"Content-Length": "1000"})
    with pytest.raises(TransportError) as error:
        _send(stream, max_bytes=100)
    assert error.value.category is FailureCategory.RESPONSE_TOO_LARGE
    assert stream.read_sizes == []


@pytest.mark.parametrize("headers", [{}, {"Content-Length": "5"}])
def test_actual_bytes_are_limited_even_if_content_length_lies(headers: dict[str, str]) -> None:
    stream = FakeStream(b"x" * 10_000, headers)
    with pytest.raises(TransportError) as error:
        _send(stream, max_bytes=100)
    assert error.value.category in (FailureCategory.RESPONSE_TOO_LARGE, FailureCategory.TRANSPORT)
    assert stream._data.tell() <= 101  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("data", "headers"),
    [
        (b'{"a": 1}', {"Content-Length": "100"}),  # body shorter than declared
        (b'{"a": 1}', {"Content-Length": "abc"}),  # invalid declared length
    ],
)
def test_truncated_or_inconsistent_bodies_are_transport_failures(
    data: bytes, headers: dict[str, str]
) -> None:
    with pytest.raises(TransportError) as error:
        _send(FakeStream(data, headers))
    assert error.value.category is FailureCategory.TRANSPORT


def test_interrupted_read_is_classified_and_sanitized() -> None:
    with pytest.raises(TransportError) as error:
        _send(FakeStream(b'{"a": 1}' * 4, {"Content-Length": "32"}, fail_after=8))
    assert error.value.category is FailureCategory.TRANSPORT
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__
    assert SYNTHETIC_KEY_VALUE not in str(error.value)
    assert "IncompleteRead" in str(error.value)


def test_interrupted_responses_never_complete_a_retrieval() -> None:
    interrupted = Reply(error=TransportError(FailureCategory.TRANSPORT, "connection failed"))
    first = Reply(payload=prices_page([price_row("2024-01-02", 10)], "T1"))
    transport = ScriptedTransport([first, interrupted, interrupted, interrupted])
    result = retrieve(make_client(transport), PRICES, "SYN", {}, max_pages=5)
    assert result.completion is Completion.FAILED
    assert result.failure is FailureCategory.TRANSPORT
    assert len(result.pages) == 1
    assert len(transport.requests) == 4  # every attempt counted


def test_every_attempt_consumes_budget_including_permanent_failures() -> None:
    client = make_client(ScriptedTransport([Reply(status=403, payload={})]))
    with pytest.raises(IntrinioError):
        client.get(PRICES, "SYN", {})
    assert client.budget.used == 1


def test_elapsed_budget_stops_retries_before_overrunning() -> None:
    clock = FakeClock()
    config = ClientConfig(
        min_interval_seconds=0,
        backoff_initial_seconds=2,
        max_elapsed_seconds=5,
        max_attempts=5,
    )
    transport = ScriptedTransport([Reply(status=503, payload={})] * 5)
    client = make_client(transport, clock=clock, config=config)
    with pytest.raises(IntrinioError, match="elapsed-time budget") as error:
        client.get(PRICES, "SYN", {})
    assert error.value.category is FailureCategory.BUDGET_EXHAUSTED
    assert clock.slept == [2]  # the 4 s backoff would cross the 5 s budget
    assert len(transport.requests) == 2
    assert client.budget.used == 2


def test_elapsed_budget_spans_pagination_and_shortens_socket_timeouts() -> None:
    clock = FakeClock()
    config = ClientConfig(min_interval_seconds=4, max_elapsed_seconds=10, timeout_seconds=30)
    pages = [
        Reply(payload=prices_page([price_row(f"2024-01-0{i}", 10)], f"T{i}")) for i in range(2, 9)
    ]
    transport = ScriptedTransport(pages)
    result = retrieve(
        make_client(transport, clock=clock, config=config), PRICES, "SYN", {}, max_pages=7
    )
    assert result.completion is Completion.INCOMPLETE_LIMIT
    assert result.failure is FailureCategory.BUDGET_EXHAUSTED
    assert len(result.pages) == 3  # at 0 s, 4 s and 8 s; the next pause would cross 10 s
    assert transport.timeouts == [10, 6, 2]


def test_elapsed_budget_must_be_bounded() -> None:
    with pytest.raises(ValueError, match="max_elapsed_seconds"):
        ClientConfig(max_elapsed_seconds=0)


# --- 2. credential echo ----------------------------------------------------------------------

ODD_KEY = "syn+th/Kq7Zp2=Lm9" + "Xv4"  # synthetic, with characters that change when encoded


def _odd_client(transport: object) -> IntrinioClient:
    clock = FakeClock()
    return IntrinioClient(
        transport,  # type: ignore[arg-type]
        SecretValue("INTRINIO_API_KEY", ODD_KEY),
        RequestBudget(20),
        ClientConfig(min_interval_seconds=0),
        clock=clock.now,
        monotonic=clock.monotonic,
        sleep=clock.sleep,
    )


ECHOES = {
    "success body": Reply(
        raw=json.dumps({"stock_prices": [], "echo": ODD_KEY, "next_page": None}).encode()
    ),
    "error body": Reply(status=401, raw=f'{{"error": "invalid key {ODD_KEY}"}}'.encode()),
    "malformed body": Reply(raw=f"<html>{ODD_KEY}".encode()),
    "url-encoded diagnostic": Reply(
        raw=f'{{"url": "/x?api_key={quote(ODD_KEY, safe="")}"}}'.encode()
    ),
    "form-encoded diagnostic": Reply(raw=f'{{"q": "api_key={quote_plus(ODD_KEY)}"}}'.encode()),
    "json-escaped": Reply(raw=('{"k": "' + ODD_KEY.replace("/", "\\/") + '"}').encode()),
    "header": Reply(
        payload={"stock_prices": [], "next_page": None}, headers={"X-Debug": f"key={ODD_KEY}"}
    ),
}


@pytest.mark.parametrize("case", sorted(ECHOES))
def test_credential_echo_is_rejected_and_bytes_discarded(case: str) -> None:
    client = _odd_client(ScriptedTransport([ECHOES[case]]))
    with pytest.raises(IntrinioError) as error:
        client.get(PRICES, "SYN", {})
    assert error.value.category is FailureCategory.CREDENTIAL_ECHO
    assert error.value.body is None
    assert ODD_KEY not in str(error.value)
    assert client.budget.used == 1  # never retried


def test_echo_in_a_pagination_token_keeps_earlier_pages_and_stores_nothing_sensitive(
    tmp_path: Path,
) -> None:
    layout = private_layout(tmp_path)
    first = Reply(payload=prices_page([price_row("2024-01-02", 10)], "T1"))
    echo = Reply(payload=prices_page([], quote_plus(ODD_KEY)))
    result = retrieve(_odd_client(ScriptedTransport([first, echo])), PRICES, "SYN", {}, max_pages=5)
    assert result.completion is Completion.FAILED
    assert result.failure is FailureCategory.CREDENTIAL_ECHO
    assert result.failure_body is None
    assert len(result.pages) == 1
    ArtifactStore(layout).save_retrieval(result, retrieval_id="echo-1", client_version="t")
    forms = {ODD_KEY, quote(ODD_KEY, safe=""), quote_plus(ODD_KEY)}
    for file in layout.root.rglob("*"):
        if file.is_file():
            content = file.read_bytes()
            assert not any(form.encode() in content for form in forms), file.name
    manifest = json.loads(
        (layout.path(Area.MANIFESTS) / "intrinio" / "retrievals" / "echo-1.json").read_text()
    )
    assert manifest["failure"] == "credential_echo"
    assert manifest["failure_response"] is None
    with pytest.raises(IntrinioError):
        ArtifactStore(layout).load_retrieval("echo-1").records()


def test_credential_echo_makes_the_probe_incomplete(tmp_path: Path) -> None:
    layout = private_layout(tmp_path)

    def vendor(path: str, query: dict[str, str]) -> Reply:
        if path.endswith("/prices"):
            return Reply(
                payload={"stock_prices": [], "note": SYNTHETIC_KEY_VALUE, "next_page": None}
            )
        return Reply(payload={"id": "sec_SYN1", "stock_price_adjustments": [], "next_page": None})

    run = execute_probe(
        prices.PROBE,
        {"identifier": "SYN"},
        client=make_client(RoutingTransport(vendor)),
        store=ArtifactStore(layout),
        client_version="t",
        mode="synthetic",
    )
    assert run.result.status is ProbeStatus.INCOMPLETE
    for file in layout.root.rglob("*"):
        if file.is_file():
            assert SYNTHETIC_KEY_VALUE.encode() not in file.read_bytes()


# --- 3. incremental persistence and artifact integrity ------------------------------------


@pytest.fixture
def layout(tmp_path: Path) -> PrivateLayout:
    return private_layout(tmp_path)


class Interrupting:
    """Serves the lookup and first price page, then simulates a process interruption."""

    def __init__(self) -> None:
        self.calls = 0

    def send(self, request: HttpRequest, *, timeout: float, max_bytes: int) -> object:
        self.calls += 1
        if "/prices" not in request.url:
            return Reply(payload={"id": "sec_SYN1"}).response()
        if "next_page" not in request.url:
            return Reply(payload=prices_page([price_row("2024-01-02", 10)], "T1")).response()
        raise KeyboardInterrupt


def test_pages_survive_an_interrupted_run_and_are_marked_unfinished(layout: PrivateLayout) -> None:
    store = ArtifactStore(layout)
    with pytest.raises(KeyboardInterrupt):
        execute_probe(
            prices.PROBE,
            {"identifier": "SYN"},
            client=make_client(Interrupting()),
            store=store,
            client_version="t",
            mode="synthetic",
        )
    unfinished = store.unfinished_retrievals()
    assert len(unfinished) == 1
    assert unfinished[0].endswith("-prices")
    saved_page = layout.path(Area.RAW_RESPONSES) / "intrinio" / unfinished[0] / "page-0001.json"
    assert json.loads(saved_page.read_bytes())["next_page"] == "T1"
    with pytest.raises(ArtifactError, match="unfinished"):
        store.load_retrieval(unfinished[0])
    assert list((layout.path(Area.MANIFESTS) / "intrinio").glob("runs/*")) == []


def _stored(layout: PrivateLayout, pages: int = 3, retrieval_id: str = "r-1") -> Path:
    replies = [
        Reply(
            payload=prices_page(
                [price_row(f"2024-01-0{i + 2}", 10)], f"T{i}" if i < pages - 1 else None
            )
        )
        for i in range(pages)
    ]
    result = retrieve(make_client(ScriptedTransport(replies)), PRICES, "SYN", {}, max_pages=5)
    assert result.is_complete
    return ArtifactStore(layout).save_retrieval(
        result, retrieval_id=retrieval_id, client_version="t"
    )


def _rewrite(path: Path, change: object) -> None:
    manifest = json.loads(path.read_text())
    change(manifest)  # type: ignore[operator]
    path.chmod(0o600)
    path.write_text(json.dumps(manifest))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda m: m["pages"].append(m["pages"][0]), "missing, duplicated or out of order"),
        (lambda m: m["pages"].reverse(), "missing, duplicated or out of order"),
        (lambda m: m["pages"].pop(1), "missing, duplicated or out of order"),
        (lambda m: m.update(page_count=7), "missing, duplicated or out of order"),
        (lambda m: (m["pages"].pop(), m.update(page_count=2)), "last page continues"),
        (
            lambda m: m["pages"][2].update(request="https://api-v2.intrinio.com/x?next_page=ZZ"),
            "chain",
        ),
        (lambda m: m.update(retrieval_id="other"), "does not describe"),
        (lambda m: m.update(manifest_version=99), "does not describe"),
        (lambda m: m.pop("completion"), "malformed manifest"),
        (lambda m: m.update(pages="nope"), "not a list"),
        (lambda m: m.update(query=["x"]), "not a JSON object"),
        (lambda m: m.update(completion="bogus"), "malformed manifest"),
        (lambda m: m.update(endpoint="unknown_endpoint"), "malformed manifest"),
        (lambda m: m.update(failure="authorization"), "complete without pages or with a failure"),
    ],
)
def test_inconsistent_manifests_are_refused(
    layout: PrivateLayout, change: object, message: str
) -> None:
    path = _stored(layout)
    _rewrite(path, change)
    with pytest.raises(ArtifactError, match=message):
        ArtifactStore(layout).load_retrieval("r-1")


def test_unparseable_manifest_is_an_artifact_error(layout: PrivateLayout) -> None:
    path = _stored(layout)
    path.chmod(0o600)
    path.write_text("{not json")
    with pytest.raises(ArtifactError, match="malformed manifest"):
        ArtifactStore(layout).load_retrieval("r-1")


def test_single_record_endpoints_need_no_pagination_metadata(layout: PrivateLayout) -> None:
    result = retrieve(
        make_client(ScriptedTransport([Reply(payload={"id": "sec_SYN1"})])),
        endpoint("security"),
        "SYN",
        {},
        max_pages=1,
    )
    assert result.is_complete
    ArtifactStore(layout).save_retrieval(result, retrieval_id="single", client_version="t")
    assert ArtifactStore(layout).load_retrieval("single").records() == [{"id": "sec_SYN1"}]


def test_stored_page_without_its_collection_cannot_yield_records(layout: PrivateLayout) -> None:
    path = _stored(layout, pages=1)
    page = layout.path(Area.RAW_RESPONSES) / "intrinio" / "r-1" / "page-0001.json"
    replaced = b'{"rows": [], "next_page": null}'
    page.chmod(0o600)
    page.write_bytes(replaced)
    import hashlib

    _rewrite(
        path,
        lambda m: m["pages"][0].update(
            bytes=len(replaced), sha256=hashlib.sha256(replaced).hexdigest()
        ),
    )
    saved = ArtifactStore(layout).load_retrieval("r-1")  # hashes match: a coordinated edit
    with pytest.raises(IntrinioError) as error:
        saved.records()
    assert error.value.category is FailureCategory.UNSUPPORTED_STRUCTURE


def _synthetic_vendor(path: str, query: dict[str, str]) -> Reply:
    if path == "/securities/SYN":
        return Reply(payload={"id": "sec_SYN1", "first_stock_price": "2024-01-02"})
    if path == "/securities/SYN/prices":
        return Reply(
            payload=prices_page([price_row("2024-01-02", 10), price_row("2024-01-03", 10)], None)
        )
    return Reply(payload={"stock_price_adjustments": [], "next_page": None})


def _run(layout: PrivateLayout) -> str:
    run = execute_probe(
        prices.PROBE,
        {"identifier": "SYN"},
        client=make_client(RoutingTransport(_synthetic_vendor)),
        store=ArtifactStore(layout),
        client_version="t",
        mode="synthetic",
    )
    return run.run_id


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda r: r["retrievals"].update(prices=r["retrievals"]["lookup"]), "planned scope"),
        (lambda r: r["parameters"].update(start_date="2020-01-01"), "planned scope"),
        (lambda r: r["retrievals"].update(extra=r["retrievals"]["lookup"]), "plan lacks"),
        (lambda r: r.update(run_id="another"), "does not describe run"),
    ],
)
def test_run_and_retrieval_metadata_must_agree(
    layout: PrivateLayout, change: object, message: str
) -> None:
    run_id = _run(layout)
    _rewrite(layout.path(Area.MANIFESTS) / "intrinio" / "runs" / f"{run_id}.json", change)
    with pytest.raises(ArtifactError, match=message):
        analyze_run(prices.PROBE, ArtifactStore(layout), run_id)


def test_cli_reports_corrupted_runs_as_errors_not_results(
    layout: PrivateLayout,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import subprocess

    run_id = _run(layout)
    page = next((layout.path(Area.RAW_RESPONSES) / "intrinio").glob("*-prices/page-0001.json"))
    page.chmod(0o600)
    page.write_bytes(page.read_bytes().replace(b"2024-01-03", b"2024-01-04"))
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(layout.root))
    assert cli.main(["analyze", run_id]) == 1
    captured = capsys.readouterr()
    assert "does not match its hash" in captured.err
    assert "PASS" not in captured.out


# --- 4. probe result semantics ---------------------------------------------------------------


def _saved_for(probe_label: str, key: str, payload: object):
    from equity_research.vendors.intrinio.artifacts import SavedRetrieval
    from equity_research.vendors.intrinio.client import decode_json_object
    from support.synthetic_intrinio import body

    return SavedRetrieval(
        retrieval_id=f"syn-{probe_label}",
        endpoint=endpoint(key),
        identifier="SYN",
        query={},
        completion=Completion.COMPLETE,
        failure=None,
        detail="",
        payloads=(decode_json_object(body(payload)),),
        started_at="2026-12-07T00:00:00+00:00",
        completed_at="2026-12-07T00:00:01+00:00",
    )


def test_optional_access_failure_does_not_erase_a_data_quality_failure() -> None:
    from equity_research.vendors.intrinio.artifacts import SavedRetrieval

    bad = price_row("2024-01-02", 10, low=11)
    denied = SavedRetrieval(
        "syn-lookup", endpoint("security"), "SYN", {}, Completion.FAILED,
        FailureCategory.AUTHORIZATION, "", (), "", "",
    )  # fmt: skip
    params = prices.PROBE.resolve_parameters({"identifier": "SYN"})
    data = {
        "prices": _saved_for("prices", "security_prices", prices_page([bad], None)),
        "lookup": denied,
    }
    result = evaluate(prices.PROBE, params, prices.PROBE.plan(params), data)
    assert result.status is ProbeStatus.FAIL
    assert any("'lookup'" in u for u in result.uncertainties)
    assert any("'adjustments'" in u and "not run" in u for u in result.uncertainties)


@pytest.mark.parametrize(
    ("probe", "params", "data"),
    [
        (
            prices.PROBE,
            {"identifier": "SYN"},
            {"prices": ("security_prices", prices_page([], None))},
        ),
        (
            identity.PROBE,
            {"ticker": "SYN"},
            {
                "history_by_ticker": ("security_history_by_ticker", {"securities": []}),
                "securities_by_ticker": ("securities", {"securities": [], "next_page": None}),
                "delisted_by_ticker": ("securities", {"securities": [], "next_page": None}),
            },
        ),
        (
            corporate_actions.PROBE,
            {"identifier": "SYN"},
            {
                "lookup": ("security", {"id": "sec_SYN1"}),
                "adjustments": (
                    "security_adjustments",
                    {"stock_price_adjustments": [], "next_page": None},
                ),
            },
        ),
        (
            fundamentals.PROBE,
            {"company": "SYN", "decision_times": "2024-05-02T21:00:00+00:00"},
            {
                label: ("company_fundamentals", {"fundamentals": [], "next_page": None})
                for label in ("fundamentals_reported", "fundamentals_restated", "fundamentals_all")
            },
        ),
    ],
)
def test_empty_results_never_pass_any_check(
    probe: object, params: dict[str, str], data: dict[str, tuple[str, object]]
) -> None:
    from equity_research.vendors.intrinio.probes.framework import Probe

    assert isinstance(probe, Probe)
    resolved = probe.resolve_parameters(params)
    saved = {label: _saved_for(label, key, payload) for label, (key, payload) in data.items()}
    result = evaluate(probe, resolved, probe.plan(resolved), saved)
    assert result.status is not ProbeStatus.PASS
    passing = [c.check_id for c in result.checks if c.outcome is Outcome.PASS]
    assert passing == []


def _corporate_vendor(path: str, query: dict[str, str]) -> Reply:
    if path == "/securities/SYN":
        return Reply(payload={"id": "sec_SYN1", "delisted": False})
    if path == "/securities/SYN/dividends/latest":
        return Reply(payload={"ex_dividend": 0.1, "currency": "USD"})
    return Reply(payload={"stock_price_adjustments": [], "next_page": None})


def test_retrieval_from_a_different_endpoint_with_the_same_scope_is_refused(
    layout: PrivateLayout,
) -> None:
    run = execute_probe(
        corporate_actions.PROBE,
        {"identifier": "SYN"},
        client=make_client(RoutingTransport(_corporate_vendor)),
        store=ArtifactStore(layout),
        client_version="t",
        mode="synthetic",
    )
    # lookup and latest_dividend share identifier and (empty) query; only the endpoint differs.
    _rewrite(
        layout.path(Area.MANIFESTS) / "intrinio" / "runs" / f"{run.run_id}.json",
        lambda r: r["retrievals"].update(lookup=r["retrievals"]["latest_dividend"]),
    )
    with pytest.raises(ArtifactError, match="planned scope"):
        analyze_run(corporate_actions.PROBE, ArtifactStore(layout), run.run_id)
