"""The documented Intrinio API v2 endpoints used by the validation probes.

The catalogue is deliberately small: only read-only reference, price, adjustment,
company, fundamental and filing endpoints needed for vendor validation. Path templates
and query-parameter names follow Intrinio's public API v2 documentation as read on
2026-12-05. A documented endpoint is not evidence that a given subscription (including
the trial) may access it, and a documented field is not evidence that it is populated.

Request construction is strict and deterministic:

* the origin is fixed (``https://api-v2.intrinio.com``); callers can never supply an
  absolute URL, a host, a scheme or a raw path;
* identifiers are single path segments from a conservative character set, so they
  cannot traverse paths or inject query strings;
* only the parameters documented for an endpoint are accepted, they are encoded in sorted
  order, and credentials can never be passed as query parameters;
* ``next_page`` is supplied only by the paginator, and only as an opaque query value.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Final
from urllib.parse import quote, urlencode, urlsplit

API_ORIGIN: Final = "https://api-v2.intrinio.com"
API_HOST: Final = "api-v2.intrinio.com"
DOCS_BASE: Final = "https://docs.intrinio.com/documentation/web_api/"

QueryValue = str | int | bool | date

_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,63}")
_QUERY_TEXT = re.compile(r"[A-Za-z0-9 ._,:&\-]{1,128}")
_NEXT_PAGE = re.compile(r"[A-Za-z0-9+/=_\-.~:|]{1,1024}")
_FORBIDDEN_PARAMETERS: Final = frozenset({"api_key", "apikey", "next_page"})


class RequestConstructionError(ValueError):
    """A request could not be built safely. Nothing was sent."""


@dataclass(frozen=True, slots=True)
class Endpoint:
    """One documented endpoint.

    ``collection`` is the response field holding the records (``None`` for single-object
    responses). ``paginated`` is True only where ``next_page`` is documented for the
    endpoint. ``method_documented`` records whether the documentation page states the
    HTTP method; where it does not, GET is an assumption to verify.
    """

    key: str
    path: str
    collection: str | None
    paginated: bool
    parameters: frozenset[str]
    doc_slug: str
    method_documented: bool = True
    method: str = "GET"

    @property
    def path_fields(self) -> tuple[str, ...]:
        return tuple(re.findall(r"\{([a-z_]+)\}", self.path))


def _endpoint(
    key: str,
    path: str,
    collection: str | None,
    *,
    paginated: bool,
    parameters: tuple[str, ...] = (),
    doc_slug: str,
    method_documented: bool = True,
    page_size: bool = True,
) -> Endpoint:
    sized = paginated and page_size
    allowed = frozenset(parameters) | ({"page_size"} if sized else frozenset[str]())
    return Endpoint(
        key=key,
        path=path,
        collection=collection,
        paginated=paginated,
        parameters=frozenset(allowed),
        doc_slug=doc_slug,
        method_documented=method_documented,
    )


_SECURITY_FILTERS = (
    "active",
    "delisted",
    "code",
    "currency",
    "ticker",
    "name",
    "composite_mic",
    "exchange_mic",
    "stock_prices_after",
    "stock_prices_before",
    "cik",
    "figi",
    "composite_figi",
    "share_class_figi",
    "include_non_figi",
    "primary_listing",
)

ENDPOINTS: Final[Mapping[str, Endpoint]] = {
    e.key: e
    for e in (
        _endpoint(
            "securities",
            "/securities",
            "securities",
            paginated=True,
            parameters=_SECURITY_FILTERS,
            doc_slug="get_all_securities_v2",
        ),
        _endpoint(
            "security",
            "/securities/{identifier}",
            None,
            paginated=False,
            doc_slug="get_security_by_id_v2",
        ),
        _endpoint(
            "security_history_by_identifier",
            "/securities/history-by-identifier/{identifier}",
            "securities",
            paginated=False,
            doc_slug="get_security_history_by_identifier_v2",
        ),
        _endpoint(
            "security_history_by_ticker",
            "/securities/history-by-ticker/{identifier}",
            "securities",
            paginated=False,
            doc_slug="get_security_history_by_ticker_v2",
        ),
        _endpoint(
            "exchange_securities",
            "/stock_exchanges/{identifier}/securities",
            "securities",
            paginated=True,
            doc_slug="get_stock_exchange_securities_v2",
        ),
        _endpoint(
            "security_prices",
            "/securities/{identifier}/prices",
            "stock_prices",
            paginated=True,
            parameters=("start_date", "end_date", "frequency"),
            doc_slug="get_security_stock_prices_v2",
        ),
        _endpoint(
            "security_adjustments",
            "/securities/{identifier}/prices/adjustments",
            "stock_price_adjustments",
            paginated=True,
            parameters=("start_date", "end_date"),
            doc_slug="get_security_stock_price_adjustments_v2",
        ),
        _endpoint(
            "security_dividends",
            "/securities/{identifier}/prices/adjustments/dividends",
            "stock_price_adjustments",
            paginated=True,
            parameters=("start_date", "end_date"),
            doc_slug="get_security_stock_price_adjustments_dividends_v2",
        ),
        _endpoint(
            "security_splits",
            "/securities/{identifier}/prices/adjustments/splits",
            "stock_price_adjustments",
            paginated=True,
            parameters=("start_date", "end_date"),
            doc_slug="get_security_stock_price_adjustments_splits_v2",
        ),
        _endpoint(
            "security_latest_dividend",
            "/securities/{identifier}/dividends/latest",
            None,
            paginated=False,
            doc_slug="get_security_latest_dividend_record_v2",
        ),
        _endpoint(
            "exchange_prices",
            "/stock_exchanges/{identifier}/prices",
            "stock_prices",
            paginated=True,
            parameters=("date", "start_date", "end_date", "tickers"),
            doc_slug="get_stock_exchange_prices_v2",
        ),
        _endpoint(
            "company",
            "/companies/{identifier}",
            None,
            paginated=False,
            doc_slug="get_company_v2",
            method_documented=False,
        ),
        _endpoint(
            "company_fundamentals",
            "/companies/{identifier}/fundamentals",
            "fundamentals",
            paginated=True,
            parameters=(
                "filed_after",
                "filed_before",
                "reported_only",
                "fiscal_year",
                "statement_code",
                "type",
                "fundamental_type",
                "start_date",
                "end_date",
                "updated_after",
                "updated_before",
                "latest_only",
            ),
            doc_slug="get_company_fundamentals_v2",
            method_documented=False,
        ),
        _endpoint(
            "company_filings",
            "/companies/{identifier}/filings",
            "filings",
            paginated=True,
            parameters=("report_type", "start_date", "end_date"),
            doc_slug="get_company_filings_v2",
            method_documented=False,
        ),
        _endpoint(
            "fundamental",
            "/fundamentals/{identifier}",
            None,
            paginated=False,
            doc_slug="get_fundamental_by_id_v2",
            method_documented=False,
        ),
        _endpoint(
            "filing",
            "/filings/{identifier}",
            None,
            paginated=False,
            doc_slug="get_filing_by_id_v2",
            method_documented=False,
        ),
        _endpoint(
            "fundamental_reported_financials",
            "/fundamentals/{identifier}/reported_financials",
            "reported_financials",
            paginated=True,
            doc_slug="get_fundamental_reported_financials_v2",
            method_documented=False,
            page_size=False,  # only next_page is documented
        ),
        _endpoint(
            "account_usage",
            "/account/current_usage",
            None,
            paginated=False,
            doc_slug="get_account_current_usage_v2",
            method_documented=False,  # GET per the help centre, not the reference page
        ),
    )
}


def endpoint(key: str) -> Endpoint:
    try:
        return ENDPOINTS[key]
    except KeyError:
        raise RequestConstructionError(f"unknown endpoint: {key!r}") from None


def validate_identifier(value: str) -> str:
    """A single safe path segment (ticker, Intrinio ID, FIGI, CUSIP, CIK, lookup code)."""
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise RequestConstructionError(
            "identifier must be 1-64 characters from [A-Za-z0-9._-], starting with a letter "
            "or digit"
        )
    return value


def validate_next_page(value: object) -> str:
    """An opaque continuation token. It is only ever sent as a query value."""
    if not isinstance(value, str) or not _NEXT_PAGE.fullmatch(value):
        raise RequestConstructionError("malformed next_page continuation token")
    lowered = value.casefold()
    if "://" in value or lowered.startswith(("http", "//")):
        raise RequestConstructionError("next_page continuation token looks like a URL")
    return value


def _encode_value(value: QueryValue) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if not _QUERY_TEXT.fullmatch(value):
        raise RequestConstructionError("query value contains unsupported characters")
    return value


def encode_query(target: Endpoint, query: Mapping[str, QueryValue]) -> list[tuple[str, str]]:
    """Validated, sorted query pairs (no credentials, no continuation token)."""
    pairs: list[tuple[str, str]] = []
    for name in sorted(query):
        if name.casefold() in _FORBIDDEN_PARAMETERS:
            raise RequestConstructionError(f"query parameter {name!r} may not be set by callers")
        if name not in target.parameters:
            raise RequestConstructionError(
                f"parameter {name!r} is not documented for endpoint {target.key!r}"
            )
        pairs.append((name, _encode_value(query[name])))
    return pairs


def build_url(
    target: Endpoint,
    identifier: str | None,
    query: Mapping[str, QueryValue],
    next_page: str | None = None,
) -> str:
    """The full request URL on the fixed origin. Never contains a credential."""
    if target.path_fields:
        if identifier is None:
            raise RequestConstructionError(f"endpoint {target.key!r} requires an identifier")
        path = target.path.replace("{identifier}", quote(validate_identifier(identifier), safe=""))
    else:
        if identifier is not None:
            raise RequestConstructionError(f"endpoint {target.key!r} takes no identifier")
        path = target.path
    pairs = encode_query(target, query)
    if next_page is not None:
        if not target.paginated:
            raise RequestConstructionError(f"endpoint {target.key!r} is not paginated")
        pairs.append(("next_page", validate_next_page(next_page)))
    url = API_ORIGIN + path + (("?" + urlencode(pairs)) if pairs else "")
    require_api_url(url)
    return url


def require_api_url(url: str) -> None:
    """Refuse anything that is not an HTTPS URL on the documented API host."""
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.hostname != API_HOST
        or parts.port is not None
        or parts.username is not None
        or parts.password is not None
        or not parts.path.startswith("/")
        or parts.fragment
    ):
        raise RequestConstructionError("refusing a URL outside the documented API origin")


def documentation_url(target: Endpoint) -> str:
    return DOCS_BASE + target.doc_slug
