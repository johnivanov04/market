"""Pagination: completion status, cycles, limits and failures. Synthetic pages only."""

import pytest

from equity_research.vendors.intrinio.endpoints import endpoint
from equity_research.vendors.intrinio.errors import FailureCategory, IntrinioError
from equity_research.vendors.intrinio.pagination import Completion, retrieve
from support.synthetic_intrinio import Reply, ScriptedTransport, make_client, price_row, prices_page

PRICES = endpoint("security_prices")


def run(replies: list[Reply], *, max_pages: int = 10, budget: int = 50):
    transport = ScriptedTransport(replies)
    result = retrieve(make_client(transport, budget=budget), PRICES, "SYN", {}, max_pages=max_pages)
    return result, transport


def page(day: str, token: str | None) -> Reply:
    return Reply(payload=prices_page([price_row(day, 10)], token))


def test_multi_page_retrieval_preserves_every_page_in_order() -> None:
    result, transport = run(
        [page("2024-01-02", "T1"), page("2024-01-03", "T2"), page("2024-01-04", None)]
    )
    assert result.completion is Completion.COMPLETE
    assert result.failure is None
    assert [len(p.body) > 0 for p in result.pages] == [True, True, True]
    assert result.tokens == ("T1", "T2")
    assert [r["date"] for r in result.records()] == ["2024-01-02", "2024-01-03", "2024-01-04"]  # type: ignore[index]
    assert "next_page" not in transport.requests[0].url
    assert transport.requests[1].url.endswith("next_page=T1")
    assert transport.requests[2].url.endswith("next_page=T2")


def test_repeated_token_is_a_cycle_not_completion() -> None:
    result, transport = run([page("2024-01-02", "T1"), page("2024-01-03", "T1")])
    assert result.completion is Completion.INCOMPLETE_CYCLE
    assert result.failure is FailureCategory.INCOMPLETE_PAGINATION
    assert len(result.pages) == 2
    assert len(transport.requests) == 2
    with pytest.raises(IntrinioError):
        result.records()


def test_longer_pagination_cycle_is_detected() -> None:
    replies = [
        page("2024-01-02", "A"),
        page("2024-01-03", "B"),
        page("2024-01-04", "C"),
        page("2024-01-05", "A"),
    ]
    result, _ = run(replies)
    assert result.completion is Completion.INCOMPLETE_CYCLE
    assert len(result.pages) == 4


def test_overlapping_records_are_kept_not_deduplicated() -> None:
    result, _ = run([page("2024-01-02", "T1"), page("2024-01-02", None)])
    assert result.is_complete
    assert len(result.records()) == 2


def test_page_limit_stops_as_incomplete() -> None:
    result, transport = run([page("2024-01-02", "T1"), page("2024-01-03", "T2")], max_pages=2)
    assert result.completion is Completion.INCOMPLETE_LIMIT
    assert result.failure is FailureCategory.BUDGET_EXHAUSTED
    assert len(transport.requests) == 2
    assert len(result.records(require_complete=False)) == 2


def test_budget_exhaustion_mid_retrieval_is_incomplete_and_keeps_pages() -> None:
    result, transport = run([page("2024-01-02", "T1"), page("2024-01-03", "T2")], budget=2)
    assert result.completion is Completion.INCOMPLETE_LIMIT
    assert len(result.pages) == 2
    assert len(transport.requests) == 2


def test_authorization_failure_during_pagination_is_failed_not_empty() -> None:
    result, _ = run([page("2024-01-02", "T1"), Reply(status=403, payload={"message": "synthetic"})])
    assert result.completion is Completion.FAILED
    assert result.failure is FailureCategory.AUTHORIZATION
    assert len(result.pages) == 1
    assert result.failure_status == 403
    assert result.failure_body == b'{"message": "synthetic"}'
    with pytest.raises(IntrinioError) as error:
        result.records()
    assert error.value.category is FailureCategory.AUTHORIZATION


def test_failure_on_first_page_returns_no_records() -> None:
    result, _ = run([Reply(status=404, payload={})])
    assert result.completion is Completion.FAILED
    assert result.pages == ()
    assert result.failure is FailureCategory.NOT_FOUND


@pytest.mark.parametrize(
    ("payload", "completion"),
    [
        ({"stock_prices": []}, Completion.INCOMPLETE_MALFORMED),  # next_page field missing
        ({"stock_prices": [], "next_page": ""}, Completion.INCOMPLETE_MALFORMED),
        ({"stock_prices": [], "next_page": 7}, Completion.INCOMPLETE_MALFORMED),
        (
            {"stock_prices": [], "next_page": "https://evil.example.invalid/p2"},
            Completion.INCOMPLETE_MALFORMED,
        ),
        (
            {"stock_prices": [], "next_page": "//evil.example.invalid"},
            Completion.INCOMPLETE_MALFORMED,
        ),
        ({"stock_prices": [], "next_page": "a&api_key=b"}, Completion.INCOMPLETE_MALFORMED),
    ],
)
def test_malformed_continuation_metadata_is_never_complete(
    payload: dict[str, object], completion: Completion
) -> None:
    result, transport = run([Reply(payload=payload)])
    assert result.completion is completion
    assert len(transport.requests) == 1  # nothing followed
    assert all(r.url.startswith("https://api-v2.intrinio.com/") for r in transport.requests)


def test_unexpected_structure_is_failed_and_bytes_kept() -> None:
    result, _ = run([Reply(payload={"rows": [], "next_page": None})])
    assert result.completion is Completion.FAILED
    assert result.failure is FailureCategory.UNSUPPORTED_STRUCTURE
    assert len(result.pages) == 1


def test_empty_pages_follow_documented_semantics() -> None:
    result, _ = run([Reply(payload=prices_page([], "T1")), Reply(payload=prices_page([], None))])
    assert result.is_complete
    assert result.records() == []
    assert len(result.pages) == 2


def test_single_object_endpoint_is_one_request() -> None:
    transport = ScriptedTransport([Reply(payload={"id": "sec_SYN1", "next_page": "ignored"})])
    result = retrieve(make_client(transport), endpoint("security"), "SYN", {}, max_pages=3)
    assert result.is_complete
    assert len(transport.requests) == 1


def test_malformed_page_mid_retrieval_is_failed() -> None:
    result, _ = run([page("2024-01-02", "T1"), Reply(raw=b"{broken")])
    assert result.completion is Completion.FAILED
    assert result.failure is FailureCategory.MALFORMED_RESPONSE
    assert result.failure_body == b"{broken"
    assert len(result.pages) == 1
