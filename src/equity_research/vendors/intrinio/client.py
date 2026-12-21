"""Synchronous, deterministic Intrinio API v2 client.

* Authentication uses the documented ``Authorization: Bearer`` header, never the
  ``api_key`` query parameter, so request URLs carry no credential.
* Requests go only to the fixed API origin (see ``endpoints``); callers cannot supply
  URLs, hosts or raw paths.
* Every attempt, including retries, consumes one unit of an explicit ``RequestBudget``.
* Only rate limiting, 5xx responses, timeouts and connection failures are retried, with
  bounded, deterministic exponential backoff. Permanent failures are raised at once.
* ``Retry-After`` is not documented by Intrinio. If a 429/503 response carries a
  delta-seconds value, it is honoured up to ``max_retry_after_seconds``; a larger value
  fails the request instead of sleeping. HTTP-date values are ignored (backoff applies).
* An elapsed-time budget (``max_elapsed_seconds``, per client, i.e. per probe run) is
  checked before every attempt and before every pause; a pause that would cross it
  fails instead, and socket timeouts are shortened to the time remaining. It cannot
  interrupt a single blocking read that keeps receiving data.
* A response whose body or headers contain the request credential (raw, URL-encoded or
  JSON-escaped) is rejected as ``credential_echo``; its bytes are discarded, never
  returned, stored or printed.
* Response bytes that pass those checks are preserved exactly. Decoding requires a single
  UTF-8 JSON object;
  floats are decoded as ``Decimal``, and duplicate keys, ``NaN`` and ``Infinity`` are
  rejected as malformed.

Constructing a client performs no I/O. A client requires a ``SecretValue`` credential,
so the missing-key failure happens before any client exists (``load_secret``).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final
from urllib.parse import quote, quote_plus

from equity_research.private_data.runtime_secrets import SecretValue
from equity_research.vendors.intrinio.endpoints import (
    Endpoint,
    QueryValue,
    RequestConstructionError,
    build_url,
)
from equity_research.vendors.intrinio.errors import (
    RETRYABLE,
    FailureCategory,
    IntrinioError,
    TransportError,
)
from equity_research.vendors.intrinio.transport import HttpRequest, HttpResponse, Transport

CREDENTIAL_ENV: Final = "INTRINIO_API_KEY"
"""The runtime environment variable holding the key (read only for live execution)."""


@dataclass(frozen=True, slots=True)
class ClientConfig:
    """Explicit limits. Defaults are conservative, not vendor-verified."""

    timeout_seconds: float = 30.0
    """Socket timeout for connect and for each read (urllib has no total deadline).
    Intrinio documents that requests taking over 25 s are dropped with a 503."""
    max_attempts: int = 3
    backoff_initial_seconds: float = 2.0
    backoff_max_seconds: float = 30.0
    max_retry_after_seconds: float = 60.0
    min_interval_seconds: float = 1.0
    """Minimum spacing between requests (the documented paid limit for page_size > 100)."""
    max_response_bytes: int = 64 * 1024 * 1024
    max_elapsed_seconds: float = 3600.0
    """Wall-clock budget for all attempts, pauses and pages made through one client."""

    def __post_init__(self) -> None:
        if self.max_attempts < 1 or self.max_attempts > 10:
            raise ValueError("max_attempts must be between 1 and 10")
        for name in (
            "timeout_seconds",
            "backoff_initial_seconds",
            "backoff_max_seconds",
            "max_retry_after_seconds",
            "min_interval_seconds",
        ):
            value: float = getattr(self, name)
            if not 0 <= value <= 600:
                raise ValueError(f"{name} must be between 0 and 600 seconds")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.max_response_bytes < 1:
            raise ValueError("max_response_bytes must be positive")
        if not 0 < self.max_elapsed_seconds <= 86_400:
            raise ValueError("max_elapsed_seconds must be between 0 and 86400 seconds")


class RequestBudget:
    """A hard cap on HTTP attempts (retries included). It never resets."""

    def __init__(self, max_requests: int) -> None:
        if max_requests < 0:
            raise ValueError("max_requests must be non-negative")
        self.max_requests = max_requests
        self.used = 0

    @property
    def remaining(self) -> int:
        return self.max_requests - self.used

    def consume(self) -> None:
        if self.used >= self.max_requests:
            raise IntrinioError(
                FailureCategory.BUDGET_EXHAUSTED,
                f"request budget of {self.max_requests} exhausted; nothing further was sent",
            )
        self.used += 1


@dataclass(frozen=True, slots=True)
class PageResponse:
    """One successful response: exact bytes plus the decoded JSON object."""

    url: str
    """The request URL. It never contains a credential (header authentication)."""
    status: int
    body: bytes = field(repr=False)
    payload: Mapping[str, object] = field(repr=False)
    attempts: int
    requested_at: datetime
    received_at: datetime


def _reject_constant(name: str) -> object:
    raise ValueError(f"non-finite JSON number {name}")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON object key")
        result[key] = value
    return result


def decode_json_object(body: bytes) -> Mapping[str, object]:
    """Strictly decode one JSON object, preserving numeric precision as ``Decimal``."""
    try:
        text = body.decode("utf-8")
        decoded: object = json.loads(
            text,
            parse_float=Decimal,
            parse_constant=_reject_constant,
            object_pairs_hook=_unique_object,
        )
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise IntrinioError(
            FailureCategory.MALFORMED_RESPONSE, "response body is not valid UTF-8 JSON"
        ) from None
    if not isinstance(decoded, dict):
        raise IntrinioError(FailureCategory.UNSUPPORTED_STRUCTURE, "response JSON is not an object")
    return decoded  # pyright: ignore[reportUnknownVariableType]


def classify_status(status: int) -> FailureCategory | None:
    """``None`` for 2xx; otherwise the failure category for the status."""
    if 200 <= status < 300:
        return None
    if 300 <= status < 400:
        return FailureCategory.REDIRECT_REFUSED
    if status == 401:
        return FailureCategory.AUTHENTICATION
    if status == 403:
        return FailureCategory.AUTHORIZATION
    if status == 404:
        return FailureCategory.NOT_FOUND
    if status == 429:
        return FailureCategory.RATE_LIMITED
    if 500 <= status < 600:
        return FailureCategory.SERVER_ERROR
    return FailureCategory.INVALID_REQUEST


_MESSAGES: Final[Mapping[FailureCategory, str]] = {
    FailureCategory.AUTHENTICATION: "authentication failed (401); check the runtime key",
    FailureCategory.AUTHORIZATION: (
        "not authorized for this data (403); this is a subscription or entitlement "
        "restriction, not evidence that the data does not exist"
    ),
    FailureCategory.NOT_FOUND: (
        "not found (404); the endpoint or identifier was not found. This is not an empty dataset"
    ),
    FailureCategory.REDIRECT_REFUSED: "redirect refused; redirects are never followed",
    FailureCategory.RATE_LIMITED: "rate limited (429)",
    FailureCategory.SERVER_ERROR: "server error (5xx)",
    FailureCategory.INVALID_REQUEST: "request rejected (4xx)",
    FailureCategory.CREDENTIAL_ECHO: (
        "response contained the request credential; the response was discarded and not stored"
    ),
}


def credential_forms(secret: SecretValue) -> tuple[bytes, ...]:
    """Byte forms in which a server could echo the credential (raw, URL, JSON-escaped)."""
    value = secret.reveal()
    if not value:
        return ()
    escaped = json.dumps(value)[1:-1]
    forms = {value, quote(value, safe=""), quote_plus(value), escaped, escaped.replace("/", "\\/")}
    return tuple(sorted(form.encode() for form in forms if form))


def parse_retry_after(headers: Mapping[str, str]) -> float | None:
    """Delta-seconds ``Retry-After`` only; anything else is ignored."""
    value = headers.get("retry-after", "").strip()
    if value.isdigit() and len(value) <= 6:
        return float(int(value))
    return None


def _utc_now() -> datetime:
    return datetime.now(UTC)


class IntrinioClient:
    """Builds, sends and classifies requests. No I/O happens before ``get``."""

    def __init__(
        self,
        transport: Transport,
        credential: SecretValue,
        budget: RequestBudget,
        config: ClientConfig | None = None,
        *,
        clock: Callable[[], datetime] = _utc_now,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not isinstance(credential, SecretValue):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError("credential must be a SecretValue (see runtime_secrets.load_secret)")
        self._transport = transport
        self._credential = credential
        self.budget = budget
        self.config = config or ClientConfig()
        self._clock = clock
        self._monotonic = monotonic
        self._sleep = sleep
        self._last_sent: float | None = None
        self._deadline: float | None = None
        self._echo_forms = credential_forms(credential)

    def __repr__(self) -> str:
        return f"IntrinioClient(credential={self._credential!r}, budget={self.budget.remaining})"

    def now(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None or moment.utcoffset() is None:
            raise ValueError("clock must return timezone-aware datetimes")
        return moment.astimezone(UTC)

    def _remaining(self) -> float:
        if self._deadline is None:
            self._deadline = self._monotonic() + self.config.max_elapsed_seconds
        remaining = self._deadline - self._monotonic()
        if remaining <= 0:
            raise IntrinioError(
                FailureCategory.BUDGET_EXHAUSTED,
                f"elapsed-time budget of {self.config.max_elapsed_seconds:.0f}s exhausted; "
                "nothing further was sent",
            )
        return remaining

    def _pause(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if seconds >= self._remaining():
            raise IntrinioError(
                FailureCategory.BUDGET_EXHAUSTED,
                "waiting would exceed the elapsed-time budget; nothing further was sent",
            )
        self._sleep(seconds)

    def _pace(self) -> None:
        if self._last_sent is not None:
            self._pause(self.config.min_interval_seconds - (self._monotonic() - self._last_sent))
        self._last_sent = self._monotonic()

    def _echoes_credential(self, response: HttpResponse) -> bool:
        if any(form in response.body for form in self._echo_forms):
            return True
        header_text = "\n".join(f"{k}: {v}" for k, v in response.headers.items()).encode(
            "utf-8", errors="replace"
        )
        return any(form in header_text for form in self._echo_forms)

    def _backoff(self, attempt: int) -> float:
        delay = self.config.backoff_initial_seconds * (2 ** (attempt - 1))
        return min(delay, self.config.backoff_max_seconds)

    def get(
        self,
        target: Endpoint,
        identifier: str | None,
        query: Mapping[str, QueryValue],
        next_page: str | None = None,
    ) -> PageResponse:
        """One logical request with bounded retries. Raises ``IntrinioError``."""
        try:
            url = build_url(target, identifier, query, next_page)
        except RequestConstructionError as error:
            raise IntrinioError(FailureCategory.INVALID_REQUEST, str(error)) from None
        request = HttpRequest(method=target.method, url=url, credential=self._credential)
        requested_at = self.now()
        attempt = 0
        while True:
            attempt += 1
            self._pace()
            self._remaining()
            self.budget.consume()
            category, status, response = self._attempt(request)
            if category is None and response is not None:
                try:
                    payload = decode_json_object(response.body)
                except IntrinioError as error:
                    raise IntrinioError(
                        error.category, str(error), status, body=response.body
                    ) from None
                return PageResponse(
                    url=url,
                    status=status or 0,
                    body=response.body,
                    payload=payload,
                    attempts=attempt,
                    requested_at=requested_at,
                    received_at=self.now(),
                )
            assert category is not None
            message = _MESSAGES.get(category, str(category))
            if category not in RETRYABLE or attempt >= self.config.max_attempts:
                suffix = f" after {attempt} attempt(s)" if category in RETRYABLE else ""
                body = response.body if response is not None else None
                raise IntrinioError(category, message + suffix, status, body=body)
            delay = self._backoff(attempt)
            if response is not None and status in (429, 503):
                retry_after = parse_retry_after(response.headers)
                if retry_after is not None:
                    if retry_after > self.config.max_retry_after_seconds:
                        raise IntrinioError(
                            category,
                            f"{message}; Retry-After {retry_after:.0f}s exceeds the "
                            f"configured maximum, not waiting",
                            status,
                            body=response.body,
                        )
                    delay = max(delay, retry_after)
            self._pause(delay)

    def _attempt(
        self, request: HttpRequest
    ) -> tuple[FailureCategory | None, int | None, HttpResponse | None]:
        try:
            response = self._transport.send(
                request,
                timeout=min(self.config.timeout_seconds, self._remaining()),
                max_bytes=self.config.max_response_bytes,
            )
        except TransportError as error:
            return error.category, None, None
        if self._echoes_credential(response):
            # Checked before anything else: the bytes must not reach storage or messages.
            raise IntrinioError(
                FailureCategory.CREDENTIAL_ECHO,
                _MESSAGES[FailureCategory.CREDENTIAL_ECHO],
                response.status,
            )
        if len(response.body) > self.config.max_response_bytes:
            raise IntrinioError(
                FailureCategory.RESPONSE_TOO_LARGE,
                f"response exceeds {self.config.max_response_bytes} bytes",
                response.status,
            )
        return classify_status(response.status), response.status, response
