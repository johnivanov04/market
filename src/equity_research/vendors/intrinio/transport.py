"""Injectable HTTPS transport.

The client talks to a ``Transport``; tests inject a synthetic one, so no test can reach
the network. ``UrllibTransport`` is the only real implementation. It:

* is inert until ``send`` is called (construction opens no connection);
* uses the standard library's default TLS context (certificate and host verification
  on; there is no option to disable it);
* never follows redirects: a 3xx response is returned to the client, which refuses it;
* adds the ``Authorization`` header from the ``SecretValue`` only at send time, so
  request objects and their ``repr`` never hold the revealed key;
* ignores environment proxy settings (``HTTPS_PROXY`` and similar), so the
  authenticated request goes directly to the API host;
* reads at most ``max_bytes`` (a larger declared ``Content-Length`` is refused before
  reading, and the limit is also enforced on bytes actually read), and refuses a body
  shorter than its declared length as interrupted;
* converts every connection-level exception (including ``http.client`` protocol errors
  such as an interrupted body) into a ``TransportError`` with a fixed, sanitized
  message, without chaining the original exception.

The socket timeout bounds each blocking connect or read, not the whole request: a
server that keeps sending bytes slowly can hold a request open longer. The client's
elapsed-time budget is checked between attempts, not during one.
"""

from __future__ import annotations

import http.client
import ssl
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol

from equity_research.private_data.runtime_secrets import SecretValue
from equity_research.vendors.intrinio.endpoints import require_api_url
from equity_research.vendors.intrinio.errors import FailureCategory, TransportError


@dataclass(frozen=True, slots=True)
class HttpRequest:
    """A fully built request. ``credential`` is attached as a Bearer header at send time."""

    method: str
    url: str
    credential: SecretValue | None = field(default=None, repr=False)
    headers: tuple[tuple[str, str], ...] = (("Accept", "application/json"),)


@dataclass(frozen=True, slots=True)
class HttpResponse:
    """Status, lower-cased headers and the exact body bytes."""

    status: int
    headers: Mapping[str, str]
    body: bytes = field(repr=False)


class Transport(Protocol):
    def send(self, request: HttpRequest, *, timeout: float, max_bytes: int) -> HttpResponse:
        """Send one request. Raise ``TransportError`` for connection-level failures."""
        ...


class _RefuseRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None  # urllib then surfaces the 3xx response as an HTTPError


def _read_body(stream: object, headers: Mapping[str, str], max_bytes: int) -> bytes:
    """Read the body without trusting ``Content-Length`` and without exceeding the limit."""
    declared: int | None = None
    if "content-length" in headers:
        text = headers["content-length"].strip()
        if not text.isdigit():
            raise TransportError(FailureCategory.TRANSPORT, "invalid Content-Length header")
        declared = int(text)
        if declared > max_bytes:
            raise TransportError(
                FailureCategory.RESPONSE_TOO_LARGE, "declared response size exceeds the limit"
            )
    read = getattr(stream, "read")  # noqa: B009 - both response types expose read()
    chunks: list[bytes] = []
    total = 0
    while total <= max_bytes:
        chunk: bytes = read(min(65536, max_bytes + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    if total > max_bytes:
        raise TransportError(FailureCategory.RESPONSE_TOO_LARGE, "response exceeds the size limit")
    if declared is not None and total != declared:
        raise TransportError(
            FailureCategory.TRANSPORT, "response body length differs from Content-Length"
        )
    return b"".join(chunks)


class UrllibTransport:
    """Standard-library HTTPS transport with redirects disabled."""

    def __init__(self) -> None:
        self._context = ssl.create_default_context()
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),  # no implicit environment proxy discovery
            _RefuseRedirects(),
            urllib.request.HTTPSHandler(context=self._context),
        )

    def send(self, request: HttpRequest, *, timeout: float, max_bytes: int) -> HttpResponse:
        require_api_url(request.url)
        headers = dict(request.headers)
        if request.credential is not None:
            headers["Authorization"] = f"Bearer {request.credential.reveal()}"
        prepared = urllib.request.Request(request.url, headers=headers, method=request.method)
        try:
            with self._opener.open(prepared, timeout=timeout) as response:
                status = int(response.status)
                response_headers = {k.lower(): v for k, v in response.headers.items()}
                body = _read_body(response, response_headers, max_bytes)
        except urllib.error.HTTPError as error:
            status = int(error.code)
            response_headers = {k.lower(): v for k, v in (error.headers or {}).items()}
            try:
                body = _read_body(error, response_headers, max_bytes)
            except (OSError, ValueError, http.client.HTTPException, TransportError):
                body = b""  # the status already classifies the failure
            finally:
                error.close()
        except TimeoutError:
            raise TransportError(FailureCategory.TIMEOUT, "request timed out") from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise TransportError(FailureCategory.TIMEOUT, "request timed out") from None
            raise TransportError(
                FailureCategory.TRANSPORT,
                f"connection failed ({type(error.reason).__name__})",
            ) from None
        except (OSError, ValueError, http.client.HTTPException) as error:
            raise TransportError(
                FailureCategory.TRANSPORT, f"connection failed ({type(error).__name__})"
            ) from None
        return HttpResponse(status=status, headers=response_headers, body=body)
