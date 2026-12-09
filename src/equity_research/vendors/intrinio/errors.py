"""Failure categories for Intrinio retrieval.

Each failure is classified so that callers never confuse an access problem, a missing
endpoint or a broken response with an empty dataset. Messages never contain credentials,
authentication headers or raw transport exception text.
"""

from __future__ import annotations

from enum import StrEnum


class FailureCategory(StrEnum):
    AUTHENTICATION = "authentication"  # 401: key missing, wrong or revoked
    AUTHORIZATION = "authorization"  # 403: not subscribed to the requested data
    NOT_FOUND = "not_found"  # 404: endpoint (or identifier) not found; NOT an empty dataset
    INVALID_REQUEST = "invalid_request"  # other 4xx, or a request rejected before sending
    RATE_LIMITED = "rate_limited"  # 429
    SERVER_ERROR = "server_error"  # 5xx (503 also signals throttling or the 25 s limit)
    TRANSPORT = "transport"  # connection-level failure
    TIMEOUT = "timeout"  # client-side timeout
    REDIRECT_REFUSED = "redirect_refused"  # any 3xx: redirects are never followed
    MALFORMED_RESPONSE = "malformed_response"  # not a single valid JSON object
    UNSUPPORTED_STRUCTURE = "unsupported_structure"  # valid JSON, unexpected shape
    RESPONSE_TOO_LARGE = "response_too_large"
    INCOMPLETE_PAGINATION = "incomplete_pagination"  # cycle, repeated or malformed token
    BUDGET_EXHAUSTED = "budget_exhausted"  # request, page or elapsed-time budget reached
    CREDENTIAL_ECHO = "credential_echo"  # response contained the credential; bytes discarded


RETRYABLE: frozenset[FailureCategory] = frozenset(
    {
        FailureCategory.RATE_LIMITED,
        FailureCategory.SERVER_ERROR,
        FailureCategory.TRANSPORT,
        FailureCategory.TIMEOUT,
    }
)
"""Only these are retried, and only within the configured attempt and budget limits."""


class IntrinioError(Exception):
    """A classified retrieval failure. ``status`` is the HTTP status when one was received."""

    def __init__(
        self,
        category: FailureCategory,
        message: str,
        status: int | None = None,
        *,
        body: bytes | None = None,
    ):
        super().__init__(f"[{category}] {message}")
        self.category = category
        self.status = status
        self.body = body
        """The failed response's exact bytes, kept for private diagnosis; never printed."""


class TransportError(Exception):
    """Raised by transports. Carries a category and a sanitized message only."""

    def __init__(self, category: FailureCategory, message: str):
        super().__init__(message)
        self.category = category
