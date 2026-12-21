"""``next_page`` traversal with explicit completion status.

Documented convention (API v2 paging page): ``next_page`` in the response body is an
opaque token; ``null`` means the last page. Everything else is treated conservatively:

* a missing ``next_page`` field on a paginated endpoint, an empty-string token or a
  malformed token is ``INCOMPLETE_MALFORMED`` (undocumented, so not assumed final);
* a token seen before is ``INCOMPLETE_CYCLE`` (this covers repeated tokens and longer
  cycles);
* hitting the page limit or the request budget is ``INCOMPLETE_LIMIT``;
* any classified request failure after zero or more pages is ``FAILED`` with its
  category, and every page already received is kept.

An empty page with a non-null token is kept and traversal continues; an empty final page
is complete. Records are never deduplicated or reordered here. Ordering and stability of
pages are not documented by the vendor and are measured by the probes, not assumed.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import cast

from equity_research.vendors.intrinio.client import IntrinioClient, PageResponse
from equity_research.vendors.intrinio.endpoints import (
    Endpoint,
    QueryValue,
    RequestConstructionError,
    validate_next_page,
)
from equity_research.vendors.intrinio.errors import FailureCategory, IntrinioError


class Completion(StrEnum):
    COMPLETE = "complete"
    FAILED = "failed"
    INCOMPLETE_LIMIT = "incomplete_limit"
    INCOMPLETE_CYCLE = "incomplete_cycle"
    INCOMPLETE_MALFORMED = "incomplete_malformed"


@dataclass(frozen=True, slots=True)
class Retrieval:
    """Everything one logical retrieval produced, in page order."""

    endpoint: Endpoint
    identifier: str | None
    query: Mapping[str, QueryValue]
    pages: tuple[PageResponse, ...]
    completion: Completion
    failure: FailureCategory | None
    detail: str
    started_at: datetime
    completed_at: datetime
    max_pages: int
    tokens: tuple[str, ...] = field(default=())
    """Continuation tokens in the order received (the last page's is absent)."""
    failure_status: int | None = None
    failure_body: bytes | None = field(default=None, repr=False)
    """Exact bytes of the failed response, when one was received (private)."""

    @property
    def is_complete(self) -> bool:
        return self.completion is Completion.COMPLETE

    def records(self, *, require_complete: bool = True) -> list[object]:
        """Records from every page, in order. Refuses an incomplete retrieval by default."""
        if require_complete and not self.is_complete:
            raise IntrinioError(
                self.failure or FailureCategory.INCOMPLETE_PAGINATION,
                f"retrieval is {self.completion}; refusing to present it as a dataset",
            )
        return [record for page in self.pages for record in page_records(self.endpoint, page)]


def page_records(target: Endpoint, page: PageResponse) -> Sequence[object]:
    if target.collection is None:
        return [page.payload]
    value = page.payload.get(target.collection)
    if not isinstance(value, list):
        raise IntrinioError(
            FailureCategory.UNSUPPORTED_STRUCTURE,
            f"response field {target.collection!r} is missing or not a list",
        )
    return cast(list[object], value)


def retrieve(
    client: IntrinioClient,
    target: Endpoint,
    identifier: str | None,
    query: Mapping[str, QueryValue],
    *,
    max_pages: int,
    on_page: Callable[[int, PageResponse], None] | None = None,
) -> Retrieval:
    """Retrieve every page up to ``max_pages``. Never raises for retrieval failures.

    ``on_page(index, page)`` is called as soon as each page is received (for incremental
    persistence); exceptions it raises propagate.
    """
    if max_pages < 1:
        raise ValueError("max_pages must be at least 1")
    started = client.now()
    pages: list[PageResponse] = []
    tokens: list[str] = []
    seen: set[str] = set()
    token: str | None = None

    def finish(
        completion: Completion,
        failure: FailureCategory | None,
        detail: str,
        error: IntrinioError | None = None,
    ) -> Retrieval:
        return Retrieval(
            endpoint=target,
            identifier=identifier,
            query=dict(query),
            pages=tuple(pages),
            completion=completion,
            failure=failure,
            detail=detail,
            started_at=started,
            completed_at=client.now(),
            max_pages=max_pages,
            tokens=tuple(tokens),
            failure_status=error.status if error else None,
            failure_body=error.body if error else None,
        )

    while True:
        if len(pages) >= max_pages:
            return finish(
                Completion.INCOMPLETE_LIMIT,
                FailureCategory.BUDGET_EXHAUSTED,
                f"stopped at the page limit ({max_pages}) with a continuation token pending",
            )
        try:
            page = client.get(target, identifier, query, token)
        except IntrinioError as error:
            if error.category is FailureCategory.BUDGET_EXHAUSTED:
                return finish(Completion.INCOMPLETE_LIMIT, error.category, str(error))
            return finish(Completion.FAILED, error.category, str(error), error)
        pages.append(page)  # kept even if its structure is wrong, for diagnosis
        if on_page is not None:
            on_page(len(pages), page)
        try:
            page_records(target, page)
        except IntrinioError as error:
            return finish(Completion.FAILED, error.category, str(error))
        if not target.paginated:
            return finish(Completion.COMPLETE, None, "single-response endpoint")
        if "next_page" not in page.payload:
            return finish(
                Completion.INCOMPLETE_MALFORMED,
                FailureCategory.INCOMPLETE_PAGINATION,
                "paginated response has no next_page field (undocumented; not assumed final)",
            )
        raw_token = page.payload["next_page"]
        if raw_token is None:
            return finish(Completion.COMPLETE, None, f"next_page null after {len(pages)} page(s)")
        try:
            token = validate_next_page(raw_token)
        except RequestConstructionError as error:
            return finish(
                Completion.INCOMPLETE_MALFORMED, FailureCategory.INCOMPLETE_PAGINATION, str(error)
            )
        if token in seen:
            return finish(
                Completion.INCOMPLETE_CYCLE,
                FailureCategory.INCOMPLETE_PAGINATION,
                f"continuation token repeated after {len(pages)} page(s) (pagination cycle)",
            )
        seen.add(token)
        tokens.append(token)
