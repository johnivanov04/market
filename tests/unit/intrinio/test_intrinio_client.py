"""Client: request construction, authentication, origin safety, retries, budget, decoding.

Synthetic responses and scripted transports only; the network is blocked (conftest).
"""

import ssl
import urllib.error
from datetime import date
from decimal import Decimal

import pytest

from equity_research.private_data.runtime_secrets import MissingCredentialError, load_secret
from equity_research.vendors.intrinio import transport as transport_module
from equity_research.vendors.intrinio.client import (
    CREDENTIAL_ENV,
    ClientConfig,
    IntrinioClient,
    RequestBudget,
    decode_json_object,
    parse_retry_after,
)
from equity_research.vendors.intrinio.endpoints import (
    API_ORIGIN,
    RequestConstructionError,
    build_url,
    endpoint,
    require_api_url,
    validate_next_page,
)
from equity_research.vendors.intrinio.errors import FailureCategory, IntrinioError, TransportError
from equity_research.vendors.intrinio.transport import HttpRequest, UrllibTransport
from support.synthetic_intrinio import (
    SYNTHETIC_KEY_VALUE,
    FakeClock,
    NetworkAccessError,
    Reply,
    ScriptedTransport,
    make_client,
    synthetic_credential,
)

PRICES = endpoint("security_prices")
OK: dict[str, object] = {"stock_prices": [], "security": {}, "next_page": None}


# --- request construction -------------------------------------------------------------


def test_request_construction_is_deterministic_and_sorted() -> None:
    query = {"start_date": date(2020, 1, 2), "frequency": "daily", "page_size": 100}
    first = build_url(PRICES, "SYN.A", query)
    second = build_url(PRICES, "SYN.A", dict(reversed(list(query.items()))))
    assert (
        first
        == second
        == (
            f"{API_ORIGIN}/securities/SYN.A/prices?frequency=daily&page_size=100&start_date=2020-01-02"
        )
    )
    assert build_url(endpoint("securities"), None, {"delisted": True}) == (
        f"{API_ORIGIN}/securities?delisted=true"
    )


@pytest.mark.parametrize(
    "identifier",
    ["../account", "a/b", "SYN?x=1", "SYN#frag", "%2e%2e", "", " SYN", "SYN\n", "http://x", "-SYN"],
)
def test_unsafe_identifiers_are_rejected(identifier: str) -> None:
    with pytest.raises(RequestConstructionError):
        build_url(PRICES, identifier, {})


@pytest.mark.parametrize(
    "query",
    [
        {"api_key": "x"},
        {"API_KEY": "x"},
        {"next_page": "abc"},
        {"undocumented": "x"},
        {"start_date": "2020-01-01&api_key=x"},
        {"frequency": "daily\r\nX-Injected: 1"},
    ],
)
def test_credentials_and_undocumented_parameters_are_rejected(query: dict[str, str]) -> None:
    with pytest.raises(RequestConstructionError):
        build_url(PRICES, "SYN", query)


@pytest.mark.parametrize(
    "url",
    [
        "http://api-v2.intrinio.com/securities",
        "https://evil.example.invalid/securities",
        "https://api-v2.intrinio.com.evil.example.invalid/x",
        "https://user:pw@api-v2.intrinio.com/securities",
        "https://api-v2.intrinio.com:8443/securities",
        "https://api-v2.intrinio.com/securities#x",
    ],
)
def test_only_the_documented_https_origin_is_accepted(url: str) -> None:
    with pytest.raises(RequestConstructionError):
        require_api_url(url)


@pytest.mark.parametrize(
    "token",
    [
        "https://evil.example.invalid/next",
        "//evil.example.invalid/next",
        "http:x",
        "abc&api_key=x",
        "abc def",
        "",
        "a" * 1025,
        123,
        None,
        ["abc"],
    ],
)
def test_malicious_or_malformed_continuation_tokens_are_rejected(token: object) -> None:
    with pytest.raises(RequestConstructionError):
        validate_next_page(token)


def test_valid_continuation_token_is_only_a_query_value() -> None:
    url = build_url(PRICES, "SYN", {}, next_page="MjAx+OC0w/Ni0x=")
    assert url.startswith(f"{API_ORIGIN}/securities/SYN/prices?next_page=")
    assert "MjAx%2BOC0w%2FNi0x%3D" in url


# --- authentication ---------------------------------------------------------------------


def test_header_authentication_never_puts_the_key_in_url_or_repr() -> None:
    transport = ScriptedTransport([Reply(payload=OK)])
    client = make_client(transport)
    page = client.get(PRICES, "SYN", {"frequency": "daily"})
    request = transport.requests[0]
    assert request.credential is not None
    assert request.credential.reveal() == SYNTHETIC_KEY_VALUE
    for text in (request.url, repr(request), repr(client), repr(page), page.url):
        assert SYNTHETIC_KEY_VALUE not in text
    assert "api_key" not in request.url
    assert dict(request.headers) == {"Accept": "application/json"}


def test_missing_credential_fails_before_any_client_exists() -> None:
    with pytest.raises(MissingCredentialError, match=CREDENTIAL_ENV):
        load_secret({}, CREDENTIAL_ENV)
    with pytest.raises(TypeError, match="SecretValue"):
        IntrinioClient(ScriptedTransport([]), SYNTHETIC_KEY_VALUE, RequestBudget(1))  # type: ignore[arg-type]


def test_urllib_transport_adds_bearer_header_only_at_send_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[object] = []

    class Recorder:
        def open(self, prepared: object, timeout: float) -> object:
            sent.append(prepared)
            raise urllib.error.URLError(OSError("synthetic"))

    transport = UrllibTransport()
    monkeypatch.setattr(transport, "_opener", Recorder())
    request = HttpRequest("GET", f"{API_ORIGIN}/securities/SYN", synthetic_credential())
    with pytest.raises(TransportError) as error:
        transport.send(request, timeout=5, max_bytes=100)
    assert error.value.category is FailureCategory.TRANSPORT
    assert SYNTHETIC_KEY_VALUE not in str(error.value)
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__
    prepared = sent[0]
    assert prepared.get_header("Authorization") == f"Bearer {SYNTHETIC_KEY_VALUE}"  # type: ignore[attr-defined]
    assert SYNTHETIC_KEY_VALUE not in prepared.full_url  # type: ignore[attr-defined]


def test_urllib_transport_refuses_other_origins_before_connecting() -> None:
    transport = UrllibTransport()
    with pytest.raises(RequestConstructionError):
        transport.send(
            HttpRequest("GET", "https://evil.example.invalid/x", synthetic_credential()),
            timeout=5,
            max_bytes=100,
        )


def test_urllib_transport_keeps_tls_verification_and_refuses_redirects() -> None:
    transport = UrllibTransport()
    assert transport._context.verify_mode is ssl.CERT_REQUIRED  # pyright: ignore[reportPrivateUsage]
    assert transport._context.check_hostname  # pyright: ignore[reportPrivateUsage]
    handler = transport_module._RefuseRedirects()  # pyright: ignore[reportPrivateUsage]
    assert handler.redirect_request() is None


def test_real_transport_cannot_reach_the_network_in_tests() -> None:
    transport = UrllibTransport()
    with pytest.raises(NetworkAccessError):
        transport.send(HttpRequest("GET", f"{API_ORIGIN}/securities/SYN"), timeout=1, max_bytes=10)


# --- status classification and retries ----------------------------------------------------


@pytest.mark.parametrize(
    ("status", "category"),
    [
        (401, FailureCategory.AUTHENTICATION),
        (403, FailureCategory.AUTHORIZATION),
        (404, FailureCategory.NOT_FOUND),
        (400, FailureCategory.INVALID_REQUEST),
        (422, FailureCategory.INVALID_REQUEST),
        (301, FailureCategory.REDIRECT_REFUSED),
        (302, FailureCategory.REDIRECT_REFUSED),
    ],
)
def test_permanent_failures_are_not_retried(status: int, category: FailureCategory) -> None:
    transport = ScriptedTransport(
        [Reply(status=status, payload={"error": "synthetic"}, headers={"Location": "https://x"})]
    )
    clock = FakeClock()
    client = make_client(transport, clock=clock)
    with pytest.raises(IntrinioError) as error:
        client.get(PRICES, "SYN", {})
    assert error.value.category is category
    assert error.value.status == status
    assert len(transport.requests) == 1
    assert clock.slept == []
    assert error.value.body == b'{"error": "synthetic"}'
    assert "synthetic" not in str(error.value)  # the body is kept, never printed


def test_authorization_and_not_found_are_never_empty_results() -> None:
    for status in (403, 404):
        client = make_client(ScriptedTransport([Reply(status=status, payload=OK)]))
        with pytest.raises(IntrinioError, match="not"):
            client.get(PRICES, "SYN", {})


@pytest.mark.parametrize(
    "failure",
    [
        Reply(status=500, payload={}),
        Reply(status=503, payload={}),
        Reply(status=429, payload={}),
        Reply(error=TransportError(FailureCategory.TIMEOUT, "request timed out")),
        Reply(error=TransportError(FailureCategory.TRANSPORT, "connection failed")),
    ],
)
def test_transient_failures_are_retried_with_bounded_backoff(failure: Reply) -> None:
    transport = ScriptedTransport([failure, failure, Reply(payload=OK)])
    clock = FakeClock()
    client = make_client(
        transport,
        clock=clock,
        config=ClientConfig(
            min_interval_seconds=0, backoff_initial_seconds=2, backoff_max_seconds=3
        ),
    )
    page = client.get(PRICES, "SYN", {})
    assert page.attempts == 3
    assert clock.slept == [2, 3]  # 2, then 4 capped at 3
    assert client.budget.used == 3


def test_retries_stop_at_max_attempts() -> None:
    transport = ScriptedTransport([Reply(status=503, payload={})] * 3)
    client = make_client(transport)
    with pytest.raises(IntrinioError, match="after 3 attempt") as error:
        client.get(PRICES, "SYN", {})
    assert error.value.category is FailureCategory.SERVER_ERROR
    assert len(transport.requests) == 3


def test_retry_after_is_honoured_up_to_the_configured_maximum() -> None:
    clock = FakeClock()
    transport = ScriptedTransport(
        [Reply(status=429, payload={}, headers={"Retry-After": "7"}), Reply(payload=OK)]
    )
    make_client(transport, clock=clock).get(PRICES, "SYN", {})
    assert clock.slept == [7]

    clock = FakeClock()
    transport = ScriptedTransport([Reply(status=429, payload={}, headers={"Retry-After": "3600"})])
    with pytest.raises(IntrinioError, match="exceeds the configured maximum"):
        make_client(transport, clock=clock).get(PRICES, "SYN", {})
    assert clock.slept == []
    assert len(transport.requests) == 1


@pytest.mark.parametrize(
    ("value", "expected"),
    [("5", 5.0), (" 12 ", 12.0), ("Wed, 21 Oct 2026 07:28:00 GMT", None), ("-1", None), ("", None)],
)
def test_retry_after_parsing(value: str, expected: float | None) -> None:
    assert parse_retry_after({"retry-after": value}) == expected


def test_request_budget_counts_retries_and_is_never_exceeded() -> None:
    transport = ScriptedTransport([Reply(status=503, payload={})] * 5)
    client = make_client(transport, budget=2)
    with pytest.raises(IntrinioError) as error:
        client.get(PRICES, "SYN", {})
    assert error.value.category is FailureCategory.BUDGET_EXHAUSTED
    assert len(transport.requests) == 2
    with pytest.raises(IntrinioError, match="exhausted"):
        client.get(PRICES, "SYN", {})
    assert len(transport.requests) == 2


def test_minimum_request_interval_is_enforced() -> None:
    clock = FakeClock()
    transport = ScriptedTransport([Reply(payload=OK), Reply(payload=OK)])
    client = make_client(transport, clock=clock, config=ClientConfig(min_interval_seconds=1.0))
    client.get(PRICES, "SYN", {})
    client.get(PRICES, "SYN", {})
    assert clock.slept == [1.0]


def test_timeout_configuration_is_passed_to_the_transport() -> None:
    transport = ScriptedTransport([Reply(payload=OK)])
    make_client(transport, config=ClientConfig(timeout_seconds=12.5, min_interval_seconds=0)).get(
        PRICES, "SYN", {}
    )
    assert transport.timeouts == [12.5]


@pytest.mark.parametrize(
    "config",
    [
        {"max_attempts": 0},
        {"max_attempts": 11},
        {"timeout_seconds": 0},
        {"backoff_max_seconds": -1},
    ],
)
def test_invalid_configuration_is_rejected(config: dict[str, float]) -> None:
    with pytest.raises(ValueError, match="must be"):
        ClientConfig(**config)  # type: ignore[arg-type]


# --- decoding -------------------------------------------------------------------------------


def test_response_bytes_are_preserved_and_numbers_decoded_exactly() -> None:
    raw = b'{"stock_prices": [{"close": 10.1, "volume": 3}], "next_page": null}'
    page = make_client(ScriptedTransport([Reply(raw=raw)])).get(PRICES, "SYN", {})
    assert page.body == raw
    row = page.payload["stock_prices"][0]  # type: ignore[index]
    assert row == {"close": Decimal("10.1"), "volume": 3}


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b'{"a": 1',
        b"\xff\xfe{}",
        b'{"a": NaN}',
        b'{"a": Infinity}',
        b'{"a": 1, "a": 2}',
        b"",
    ],
)
def test_malformed_json_is_classified(raw: bytes) -> None:
    with pytest.raises(IntrinioError) as error:
        make_client(ScriptedTransport([Reply(raw=raw)])).get(PRICES, "SYN", {})
    assert error.value.category is FailureCategory.MALFORMED_RESPONSE
    assert error.value.body == raw


@pytest.mark.parametrize("raw", [b"[]", b"null", b'"text"', b"3"])
def test_non_object_json_is_unsupported_structure(raw: bytes) -> None:
    with pytest.raises(IntrinioError) as error:
        decode_json_object(raw)
    assert error.value.category is FailureCategory.UNSUPPORTED_STRUCTURE


def test_oversized_response_is_refused() -> None:
    client = make_client(
        ScriptedTransport([Reply(raw=b"{" + b" " * 100 + b"}")]),
        config=ClientConfig(max_response_bytes=50, min_interval_seconds=0),
    )
    with pytest.raises(IntrinioError) as error:
        client.get(PRICES, "SYN", {})
    assert error.value.category is FailureCategory.RESPONSE_TOO_LARGE


def test_clock_must_be_timezone_aware() -> None:
    from datetime import datetime

    client = IntrinioClient(
        ScriptedTransport([]),
        synthetic_credential(),
        RequestBudget(1),
        clock=lambda: datetime(2026, 1, 1),
    )
    with pytest.raises(ValueError, match="timezone-aware"):
        client.now()


def test_credential_parameters_are_refused_even_if_an_endpoint_listed_them() -> None:
    from dataclasses import replace

    permissive = replace(PRICES, parameters=PRICES.parameters | {"api_key", "next_page"})
    for name in ("api_key", "next_page"):
        with pytest.raises(RequestConstructionError, match="may not be set"):
            build_url(permissive, "SYN", {name: "x"})
