"""Phase 1D.1C probes (T0, I3, I8), offline comparisons (I11, I12, T0) and acceptance.

Synthetic responses, mocked transports and temporary private roots only.
"""

# Synthetic JSON handlers and tampering use untyped dictionaries.
# pyright: reportUnknownLambdaType=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownArgumentType=false

import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from equity_research.private_data.storage import Area, PrivateLayout
from equity_research.vendors.intrinio.acceptance import (
    CRITERIA,
    CriterionResult,
    CriterionStatus,
    ManualEvidence,
    VendorOutcome,
    candidate_outcome,
    evaluate_criteria,
)
from equity_research.vendors.intrinio.artifacts import ArtifactError, ArtifactStore
from equity_research.vendors.intrinio.probes import listing, merger, usage
from equity_research.vendors.intrinio.probes.comparisons import (
    SHORT_INTERVAL_NOTE,
    ComparisonError,
    compare_fundamentals,
    compare_pagination,
    compare_usage,
)
from equity_research.vendors.intrinio.probes.framework import (
    CheckResult,
    Outcome,
    Probe,
    ProbeParameterError,
    ProbeResult,
    ProbeStatus,
    analyze_run,
    evaluate,
)
from equity_research.vendors.intrinio.probes.registry import get_probe
from support.synthetic_intrinio import (
    FakeClock,
    Reply,
    history_row,
    price_row,
    prices_page,
    private_layout,
    saved_retrieval,
    security,
    store_run,
)

Handler = Callable[[str, dict[str, str]], Reply]


def run_analysis(probe: Probe, params: dict[str, str], data: dict[str, object]) -> ProbeResult:
    resolved = probe.resolve_parameters(params)
    return evaluate(probe, resolved, probe.plan(resolved), data)  # type: ignore[arg-type]


def checks(result: ProbeResult) -> Mapping[str, CheckResult]:
    return {c.check_id: c for c in result.checks}


@pytest.fixture
def layout(tmp_path: Path) -> PrivateLayout:
    return private_layout(tmp_path)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


# --- T0: account usage ----------------------------------------------------------------------


def usage_payload(**entry: object) -> dict[str, object]:
    base: dict[str, object] = {
        "access_code": "synthetic_feed",
        "count": "120",
        "limit": "1000",
        "seconds_until_reset": "3600",
        "percentage_used": "12",
    }
    base.update(entry)
    return {"usage": [base], "account": {"email": "synthetic@example.invalid"}}


def usage_result(payload: object) -> ProbeResult:
    return run_analysis(usage.PROBE, {}, {"usage": saved_retrieval("account_usage", payload)})


def test_valid_usage_is_reported_without_assuming_units() -> None:
    result = usage_result(usage_payload())
    c = checks(result)
    assert c["usage.schema"].outcome is Outcome.PASS
    assert c["usage.allowance"].outcome is Outcome.PASS
    assert any("remaining 880" in d for d in c["usage.allowance"].details)
    assert c["usage.reset"].outcome is Outcome.INCONCLUSIVE  # period semantics undocumented
    assert "synthetic@example.invalid" not in "\n".join(result.summary_lines())


@pytest.mark.parametrize(
    "payload",
    [usage_payload(limit=None), usage_payload(limit="unlimited"), usage_payload(count="")],
)
def test_missing_quota_information_leaves_allowance_unknown(payload: object) -> None:
    allowance = checks(usage_result(payload))["usage.allowance"]
    assert allowance.outcome is Outcome.INCONCLUSIVE
    assert "unknown" in allowance.summary


def test_missing_usage_list_and_reset_are_unknown() -> None:
    c = checks(usage_result({"account": {}}))
    assert c["usage.schema"].outcome is Outcome.INCONCLUSIVE
    assert c["usage.reset"].outcome is Outcome.INCONCLUSIVE
    assert "undocumented" in c["usage.reset"].summary


@pytest.mark.parametrize(
    "payload",
    [usage_payload(count="1200", percentage_used="120"), usage_payload(percentage_used="55")],
)
def test_conflicting_reported_limits_are_flagged(payload: object) -> None:
    allowance = checks(usage_result(payload))["usage.allowance"]
    assert allowance.outcome is Outcome.INCONCLUSIVE
    assert "conflicting" in allowance.summary


def test_fractional_percentage_scale_is_accepted() -> None:
    assert (
        checks(usage_result(usage_payload(percentage_used="0.12")))["usage.allowance"].outcome
        is Outcome.PASS
    )


def test_usage_authorization_failure_is_access_denied() -> None:
    denied = saved_retrieval("account_usage", completion="failed", failure="authorization")
    assert run_analysis(usage.PROBE, {}, {"usage": denied}).status is ProbeStatus.ACCESS_DENIED


def test_locally_exhausted_budget_makes_t0_incomplete(layout: PrivateLayout) -> None:
    run_id = store_run(
        layout, "account.usage", {}, lambda p, q: Reply(payload=usage_payload()), budget=0
    )
    result = analyze_run(usage.PROBE, ArtifactStore(layout), run_id)
    assert result.status is ProbeStatus.INCOMPLETE
    assert result.retrievals[0].failure == "budget_exhausted"


def _usage_handler(count: int) -> Handler:
    def handler(path: str, query: dict[str, str]) -> Reply:
        if path == "/account/current_usage":
            return Reply(payload=usage_payload(count=str(count), percentage_used=str(count / 10)))
        return Reply(
            payload={
                "id": "sec_SYN1",
                "stock_price_adjustments": [],
                "stock_prices": [],
                "next_page": None,
            }
        )

    return handler


def test_usage_comparison_separates_local_and_vendor_counts(
    layout: PrivateLayout, clock: FakeClock
) -> None:
    store = ArtifactStore(layout)
    before = store_run(layout, "account.usage", {}, _usage_handler(100), clock=clock)
    work = store_run(layout, "prices.daily", {"identifier": "SYN"}, _usage_handler(0), clock=clock)
    attempted = int(str(store.load_run(work)["requests_used"]))
    consistent = store_run(
        layout, "account.usage", {}, _usage_handler(100 + attempted + 1), clock=clock
    )
    result = compare_usage(store, before, consistent, [work])
    assert result.status is ProbeStatus.PASS
    details = "\n".join(result.checks[0].details)
    assert f"attempted locally between the usage calls: {attempted}" in details
    assert "successful responses stored" in details

    inconsistent = store_run(
        layout, "account.usage", {}, _usage_handler(100 + attempted + 50), clock=clock
    )
    assert compare_usage(store, before, inconsistent, [work]).status is ProbeStatus.INCONCLUSIVE
    with pytest.raises(ComparisonError, match="chronological"):
        compare_usage(store, consistent, before, [work])
    with pytest.raises(ComparisonError, match=r"expected 'account\.usage'"):
        compare_usage(store, work, consistent, [])


def test_usage_comparison_with_unknown_counts_or_denied_calls(
    layout: PrivateLayout, clock: FakeClock
) -> None:
    store = ArtifactStore(layout)
    unknown = store_run(
        layout, "account.usage", {}, lambda p, q: Reply(payload={"account": {}}), clock=clock
    )
    known = store_run(layout, "account.usage", {}, _usage_handler(5), clock=clock)
    assert compare_usage(store, unknown, known, []).status is ProbeStatus.INCONCLUSIVE
    denied = store_run(
        layout, "account.usage", {}, lambda p, q: Reply(status=403, payload={}), clock=clock
    )
    assert compare_usage(store, known, denied, []).status is ProbeStatus.INCOMPLETE


# --- I3: merger history splicing -------------------------------------------------------------

BOUNDARY = "2022-10-27"
MERGER = {"target": "sec_TGT1", "acquirer": "sec_ACQ2", "target_last_date": BOUNDARY}


def merger_data(
    target_rows: list[dict[str, object]],
    acquirer_rows: list[dict[str, object]],
    *,
    target: dict[str, object] | None = None,
    ticker_rows: list[dict[str, object]] | None = None,
    early_rows: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    data: dict[str, object] = {
        "target_lookup": saved_retrieval("security", target or security("sec_TGT1", "TGT")),
        "acquirer_lookup": saved_retrieval(
            "security", security("sec_ACQ2", "ACQ", company_id="com_ACQ")
        ),
        "target_prices": saved_retrieval("security_prices", prices_page(target_rows, None)),
        "acquirer_prices": saved_retrieval("security_prices", prices_page(acquirer_rows, None)),
    }
    if early_rows is not None:
        data["acquirer_early_prices"] = saved_retrieval(
            "security_prices", prices_page(early_rows, None)
        )
    if ticker_rows is not None:
        data["target_ticker_history"] = saved_retrieval(
            "security_history_by_ticker", {"securities": ticker_rows}
        )
    return data


TARGET_ROWS = [
    price_row("2022-10-25", 53),
    price_row("2022-10-26", 53.5),
    price_row("2022-10-27", 53.7),
]
ACQUIRER_ROWS = [
    price_row("2022-10-25", 120),
    price_row("2022-10-26", 121),
    price_row("2022-10-28", 119),
]


EARLY_ROWS = [price_row("2010-01-04", 30), price_row("2010-01-05", 30.5)]


def test_distinct_preserved_histories_pass() -> None:
    result = run_analysis(
        merger.PROBE,
        {**MERGER, "acquirer_first_date": "2010-01-04"},
        merger_data(TARGET_ROWS, ACQUIRER_ROWS, early_rows=EARLY_ROWS),
    )
    c = checks(result)
    for name in (
        "merger.distinct_identities",
        "merger.target_history",
        "merger.acquirer_contamination",
    ):
        assert c[name].outcome is Outcome.PASS, name
    assert c["merger.ticker_query"].outcome is Outcome.INCONCLUSIVE  # not requested


def test_predecessor_history_in_acquirer_is_a_contradiction() -> None:
    contaminated = [price_row("2009-12-15", 50), *EARLY_ROWS]
    c = checks(
        run_analysis(
            merger.PROBE,
            {**MERGER, "acquirer_first_date": "2010-01-04"},
            merger_data(TARGET_ROWS, ACQUIRER_ROWS, early_rows=contaminated),
        )
    )
    assert c["merger.acquirer_contamination"].outcome is Outcome.FAIL
    assert any(d.startswith("CONTRADICTION") for d in c["merger.acquirer_contamination"].details)


def test_supplied_first_date_without_its_window_is_inconclusive() -> None:
    params = {**MERGER, "acquirer_first_date": "2010-01-04"}
    assert [r.label for r in merger.PROBE.plan(params)][-1] == "acquirer_early_prices"
    c = checks(run_analysis(merger.PROBE, params, merger_data(TARGET_ROWS, ACQUIRER_ROWS)))
    assert c["merger.acquirer_contamination"].outcome is Outcome.INCONCLUSIVE


def test_overlap_alone_is_not_evidence_of_splicing() -> None:
    c = checks(run_analysis(merger.PROBE, MERGER, merger_data(TARGET_ROWS, ACQUIRER_ROWS)))
    assert c["merger.acquirer_contamination"].outcome is Outcome.INCONCLUSIVE
    assert "cannot be established" in c["merger.acquirer_contamination"].summary


def test_identical_rows_are_suspicious_not_contradictory() -> None:
    days = [f"2022-10-{d:02d}" for d in (17, 18, 19, 20, 21, 24, 25)]
    target = [price_row(d, 53) for d in days]
    c = checks(
        run_analysis(
            merger.PROBE,
            {**MERGER, "acquirer_first_date": "2010-01-04"},
            merger_data(target, [price_row(d, 53) for d in days], early_rows=EARLY_ROWS),
        )
    )
    assert c["merger.acquirer_contamination"].outcome is Outcome.INCONCLUSIVE
    assert any(d.startswith("SUSPICIOUS") for d in c["merger.acquirer_contamination"].details)


@pytest.mark.parametrize(
    ("target_rows", "target", "check"),
    [
        ([], None, "merger.target_history"),  # target resolves but its history is missing
        ([*TARGET_ROWS, price_row("2022-11-01", 54)], None, "merger.target_history"),
        (TARGET_ROWS, security("sec_ACQ2", "TGT"), "merger.distinct_identities"),
    ],
)
def test_established_contradictions_fail(
    target_rows: list[dict[str, object]], target: dict[str, object] | None, check: str
) -> None:
    c = checks(
        run_analysis(merger.PROBE, MERGER, merger_data(target_rows, ACQUIRER_ROWS, target=target))
    )
    assert c[check].outcome is Outcome.FAIL


def test_early_end_is_suspicious_within_reason() -> None:
    early = [price_row("2022-10-03", 53)]
    c = checks(run_analysis(merger.PROBE, MERGER, merger_data(early, ACQUIRER_ROWS)))
    assert c["merger.target_history"].outcome is Outcome.INCONCLUSIVE


def test_ticker_query_spanning_the_boundary_under_the_acquirer_is_suspicious() -> None:
    spanning = [history_row("sec_ACQ2", "TGT", "2013-11-07", "2026-12-04")]
    distinct = [
        history_row("sec_TGT1", "TGT", "2013-11-07", BOUNDARY),
        history_row("sec_ACQ2", "TGT", "2023-07-24", None),
    ]
    params = {**MERGER, "target_ticker": "TGT"}
    assert (
        checks(
            run_analysis(
                merger.PROBE, params, merger_data(TARGET_ROWS, ACQUIRER_ROWS, ticker_rows=spanning)
            )
        )["merger.ticker_query"].outcome
        is Outcome.INCONCLUSIVE
    )
    assert (
        checks(
            run_analysis(
                merger.PROBE, params, merger_data(TARGET_ROWS, ACQUIRER_ROWS, ticker_rows=distinct)
            )
        )["merger.ticker_query"].outcome
        is Outcome.PASS
    )


def test_insufficient_merger_evidence_is_inconclusive() -> None:
    result = run_analysis(merger.PROBE, MERGER, {})
    assert result.status is ProbeStatus.INCOMPLETE
    assert all(c.outcome is Outcome.INCONCLUSIVE for c in result.checks)


@pytest.mark.parametrize(
    "params",
    [
        {"target": "sec_T", "acquirer": "sec_A"},
        {**MERGER, "acquirer_first_date": "2023-01-01"},
        {**MERGER, "target_last_date": "October 27"},
    ],
)
def test_merger_boundaries_must_be_supplied_and_consistent(params: dict[str, str]) -> None:
    with pytest.raises(ProbeParameterError):
        merger.PROBE.plan(params)


# --- I8: exchange history ----------------------------------------------------------------------


def listing_result(
    periods: str | None, lookup: dict[str, object], rows: list[str]
) -> Mapping[str, CheckResult]:
    params = {"identifier": "sec_L001"} | ({"listing_periods": periods} if periods else {})
    data = {
        "lookup": saved_retrieval("security", lookup),
        "prices": saved_retrieval(
            "security_prices", prices_page([price_row(d, 6) for d in rows], None)
        ),
    }
    return checks(run_analysis(listing.PROBE, params, data))


def test_listed_security_with_earlier_otc_period() -> None:
    c = listing_result(
        "2005-01-03:2008-06-30:OTC;2008-07-01::XNAS",
        {"id": "sec_L001", "listing_exchange_mic": "XNAS", "delisted": False},
        ["2007-03-01", "2009-03-02"],
    )
    assert c["listing.historical_membership"].outcome is Outcome.UNSUPPORTED
    assert c["listing.current_vs_supplied"].outcome is Outcome.PASS
    otc = c["listing.otc_period_prices"]
    assert otc.outcome is Outcome.INCONCLUSIVE
    assert any("1 vendor price row(s), with no per-row venue marker" in d for d in otc.details)


def test_delisted_security_that_continued_otc() -> None:
    c = listing_result(
        "2000-01-03:2002-01-11:XNYS;2002-01-14:2004-11-17:OTC",
        {"id": "sec_L001", "listing_exchange_mic": "XNYS", "delisted": True},
        ["2001-06-01", "2003-06-02"],
    )
    assert c["listing.current_vs_supplied"].outcome is Outcome.PASS
    assert c["listing.supplied_periods"].outcome is Outcome.PASS


@pytest.mark.parametrize(
    ("periods", "lookup"),
    [
        (
            "2000-01-03:2017-12-19:XNYS;2017-12-20::XNAS",
            {"listing_exchange_mic": "XNYS", "delisted": False},
        ),
        ("2000-01-03::XNYS", {"listing_exchange_mic": "XNYS", "delisted": True}),
        ("2000-01-03:2004-11-17:XNYS", {"listing_exchange_mic": "XNYS", "delisted": False}),
    ],
)
def test_current_metadata_contradicting_supplied_history_fails(
    periods: str, lookup: dict[str, object]
) -> None:
    current = listing_result(periods, {"id": "sec_L001", **lookup}, [])[
        "listing.current_vs_supplied"
    ]
    assert current.outcome is Outcome.FAIL
    assert current.summary.startswith("CONTRADICTION")


def test_missing_history_dates_and_missing_history_stay_unresolved() -> None:
    c = listing_result(
        "2000-01-03::XNYS;2004-01-02::OTC", {"listing_exchange_mic": "XNAS", "delisted": False}, []
    )
    assert c["listing.supplied_periods"].outcome is Outcome.INCONCLUSIVE
    none = listing_result(None, {"listing_exchange_mic": "XNAS", "delisted": False}, ["2001-01-02"])
    assert none["listing.current_vs_supplied"].outcome is Outcome.INCONCLUSIVE
    assert "says nothing about the past" in none["listing.current_vs_supplied"].summary
    assert none["listing.historical_membership"].outcome is Outcome.UNSUPPORTED


def test_dated_vendor_venue_fields_need_verification_not_trust() -> None:
    c = listing_result(
        None, {"listing_exchange_mic": "XNAS", "exchange_mic_effective_date": "2008-07-01"}, []
    )
    assert c["listing.historical_membership"].outcome is Outcome.INCONCLUSIVE


@pytest.mark.parametrize(
    "periods",
    [
        "2000-01-03:XNYS",
        "2000-01-03:2001-01-02:nyse",
        "2002-01-01:2001-01-01:XNYS",
        "2000-13-01::XNYS",
    ],
)
def test_malformed_listing_periods_are_rejected(periods: str) -> None:
    with pytest.raises(ProbeParameterError):
        listing.PROBE.plan({"identifier": "sec_L001", "listing_periods": periods})


# --- I11: fundamentals across snapshots ---------------------------------------------------------


def fundamentals_handler(
    records: list[dict[str, object]],
    values: dict[str, object],
    *,
    updated: str = "2024-05-02T16:30:00-04:00",
    deny_all: bool = False,
) -> Handler:
    def handler(path: str, query: dict[str, str]) -> Reply:
        if path.endswith("/fundamentals"):
            if deny_all and "fundamental_type" not in query:
                return Reply(status=403, payload={})
            return Reply(payload={"fundamentals": records, "next_page": None})
        if path.endswith("/filings"):
            return Reply(payload={"filings": [], "next_page": None})
        if path.endswith("/reported_financials"):
            rows = [
                {"xbrl_tag": {"tag": tag}, "value": value, "dimensions": []}
                for tag, value in values.items()
            ]
            return Reply(payload={"reported_financials": rows, "next_page": None})
        if path.startswith("/fundamentals/"):
            return Reply(
                payload={"id": "fun_A001", "updated_date": updated, "reported_signature": "sig"}
            )
        return Reply(status=404, payload={})

    return handler


def fundamental_record(fid: str = "fun_A001", **overrides: object) -> dict[str, object]:
    record: dict[str, object] = {
        "id": fid, "statement_code": "income_statement", "fiscal_year": 2024, "fiscal_period": "Q1",
        "type": "QTR", "start_date": "2024-01-01", "end_date": "2024-03-31",
        "filing_date": "2024-05-02T16:05:00-04:00", "is_latest": True,
        "updated_date": "2024-05-02T16:30:00-04:00",
    }  # fmt: skip
    record.update(overrides)
    return record


FUND = {"company": "SYN", "fundamental_ids": "fun_A001"}


def two_snapshots(
    layout: PrivateLayout, first: Handler, second: Handler, params: dict[str, str] | None = None
) -> list[str]:
    clock = FakeClock()
    return [
        store_run(layout, "fundamentals.availability", FUND, first, clock=clock),
        store_run(layout, "fundamentals.availability", params or FUND, second, clock=clock),
    ]


def test_unchanged_snapshots_pass_but_prove_no_point_in_time_integrity(
    layout: PrivateLayout,
) -> None:
    handler = fundamentals_handler([fundamental_record()], {"Revenues": 1000})
    result = compare_fundamentals(ArtifactStore(layout), two_snapshots(layout, handler, handler))
    assert result.status is ProbeStatus.PASS
    assert SHORT_INTERVAL_NOTE in result.uncertainties


def test_revised_value_with_revision_metadata_keeps_both_values(layout: PrivateLayout) -> None:
    first = fundamentals_handler([fundamental_record()], {"Revenues": 1000})
    second = fundamentals_handler(
        [fundamental_record(updated_date="2025-02-20T09:00:00Z")],
        {"Revenues": 990},
        updated="2025-02-20T09:00:00Z",
    )
    c = checks(compare_fundamentals(ArtifactStore(layout), two_snapshots(layout, first, second)))
    assert c["revisions.values"].outcome is Outcome.INCONCLUSIVE
    assert any("original 1000 later 990" in d for d in c["revisions.values"].details)
    assert c["revisions.revision_metadata"].outcome is Outcome.INCONCLUSIVE


def test_changed_value_without_revision_timestamp_fails(layout: PrivateLayout) -> None:
    first = fundamentals_handler([fundamental_record()], {"Revenues": 1000})
    second = fundamentals_handler([fundamental_record()], {"Revenues": 990})
    c = checks(compare_fundamentals(ArtifactStore(layout), two_snapshots(layout, first, second)))
    assert c["revisions.values"].outcome is Outcome.FAIL
    assert "without any revision metadata change" in c["revisions.values"].summary


def test_removed_record_and_conflicting_identity(layout: PrivateLayout) -> None:
    first = fundamentals_handler(
        [fundamental_record(), fundamental_record("fun_B002", fiscal_period="Q2")], {"Revenues": 1}
    )
    second = fundamentals_handler([fundamental_record(fiscal_period="Q2")], {"Revenues": 1})
    c = checks(compare_fundamentals(ArtifactStore(layout), two_snapshots(layout, first, second)))
    assert any("fun_B002: removed" in d for d in c["revisions.records"].details)
    assert c["revisions.identity_consistency"].outcome is Outcome.FAIL


def test_mismatched_scope_incomplete_and_corrupted_snapshots(layout: PrivateLayout) -> None:
    store = ArtifactStore(layout)
    handler = fundamentals_handler([fundamental_record()], {"Revenues": 1})
    with pytest.raises(ComparisonError, match="differ"):
        compare_fundamentals(
            store,
            two_snapshots(
                layout, handler, handler, {"company": "OTHER", "fundamental_ids": "fun_A001"}
            ),
        )
    denied = fundamentals_handler([fundamental_record()], {"Revenues": 1}, deny_all=True)
    ids = two_snapshots(layout, handler, denied)
    assert compare_fundamentals(store, ids).status is ProbeStatus.INCOMPLETE
    page = next(
        (layout.path(Area.RAW_RESPONSES) / "intrinio").glob(
            f"{ids[0]}-fundamentals_all/page-0001.json"
        )
    )
    page.chmod(0o600)
    page.write_bytes(page.read_bytes().replace(b"Q1", b"Q3"))
    with pytest.raises(ArtifactError, match="hash"):
        compare_fundamentals(store, ids)


def test_comparisons_require_at_least_two_runs_of_the_right_probe(layout: PrivateLayout) -> None:
    store = ArtifactStore(layout)
    with pytest.raises(ComparisonError, match="two"):
        compare_fundamentals(store, ["only-one"])
    usage_run = store_run(layout, "account.usage", {}, lambda p, q: Reply(payload=usage_payload()))
    with pytest.raises(ComparisonError, match="expected"):
        compare_fundamentals(store, [usage_run, usage_run])


# --- I12: pagination determinism ---------------------------------------------------------------


def exchange_row(ticker: str, close: float = 10) -> dict[str, object]:
    return {**price_row("2024-06-03", close), "security": {"id": f"sec_{ticker}", "ticker": ticker}}


ROWS = [exchange_row(t) for t in ("AAA", "BBB", "CCC", "DDD")]


def paged_handler(rows: list[dict[str, object]]) -> Handler:
    def handler(path: str, query: dict[str, str]) -> Reply:
        size = int(query.get("page_size", "100"))
        start = int(query.get("next_page", "P0")[1:])
        chunk = rows[start : start + size]
        token = f"P{start + size}" if start + size < len(rows) else None
        return Reply(payload={"stock_prices": chunk, "stock_exchange": {}, "next_page": token})

    return handler


def pagination_runs(
    layout: PrivateLayout,
    first: list[dict[str, object]],
    second: list[dict[str, object]],
    sizes: tuple[str, str] = ("100", "100"),
    dates: tuple[str, str] = ("2024-06-03", "2024-06-03"),
) -> list[str]:
    return [
        store_run(
            layout,
            "pagination.exchange_prices",
            {"date": dates[0], "page_size": sizes[0]},
            paged_handler(first),
        ),
        store_run(
            layout,
            "pagination.exchange_prices",
            {"date": dates[1], "page_size": sizes[1]},
            paged_handler(second),
        ),
    ]


def test_identical_records_and_order_pass(layout: PrivateLayout) -> None:
    result = compare_pagination(
        ArtifactStore(layout), pagination_runs(layout, ROWS, ROWS), "exchange_prices"
    )
    assert result.status is ProbeStatus.PASS


def test_different_page_sizes_with_equivalent_records_pass(layout: PrivateLayout) -> None:
    ids = pagination_runs(layout, ROWS, ROWS, sizes=("1", "3"))
    result = compare_pagination(ArtifactStore(layout), ids, "exchange_prices")
    assert result.status is ProbeStatus.PASS
    assert any("4 page(s)" in d for d in result.checks[0].details)
    assert any("2 page(s)" in d for d in result.checks[0].details)


def test_same_records_in_different_order_differ_only_in_ordering(layout: PrivateLayout) -> None:
    c = checks(
        compare_pagination(
            ArtifactStore(layout), pagination_runs(layout, ROWS, ROWS[::-1]), "exchange_prices"
        )
    )
    assert c["pagination.record_multiset"].outcome is Outcome.PASS
    assert c["pagination.ordering"].outcome is Outcome.INCONCLUSIVE
    assert c["pagination.ordering"].summary == "order differs with identical content"


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        ([*ROWS, ROWS[1]], "with different multiplicity"),
        (ROWS[:3], "1 missing key(s)"),
        ([*ROWS[:3], exchange_row("DDD", 11)], "1 changed observation(s)"),
        ([*ROWS, exchange_row("EEE")], "1 additional"),
    ],
)
def test_record_set_differences_are_reported_not_judged(
    layout: PrivateLayout, second: list[dict[str, object]], expected: str
) -> None:
    result = compare_pagination(
        ArtifactStore(layout), pagination_runs(layout, ROWS, second), "exchange_prices"
    )
    multiset = checks(result)["pagination.record_multiset"]
    assert multiset.outcome is Outcome.INCONCLUSIVE  # never FAIL: revisions may explain it
    assert any(expected in d for d in multiset.details)
    assert result.status is not ProbeStatus.FAIL


def test_duplicates_are_preserved_and_reported(layout: PrivateLayout) -> None:
    dup = [*ROWS, ROWS[0]]
    c = checks(
        compare_pagination(
            ArtifactStore(layout), pagination_runs(layout, dup, dup), "exchange_prices"
        )
    )
    assert c["pagination.record_multiset"].outcome is Outcome.PASS
    assert c["pagination.duplicates"].outcome is Outcome.INCONCLUSIVE


def test_incompatible_incomplete_and_corrupted_pagination_runs(layout: PrivateLayout) -> None:
    store = ArtifactStore(layout)
    with pytest.raises(ComparisonError, match="filters"):
        compare_pagination(
            store,
            pagination_runs(layout, ROWS, ROWS, dates=("2024-06-03", "2024-06-04")),
            "exchange_prices",
        )
    cyclic = store_run(
        layout,
        "pagination.exchange_prices",
        {"date": "2024-06-03"},
        lambda p, q: Reply(
            payload={"stock_prices": ROWS, "stock_exchange": {}, "next_page": "SAME"}
        ),
    )
    good = store_run(
        layout, "pagination.exchange_prices", {"date": "2024-06-03"}, paged_handler(ROWS)
    )
    assert (
        compare_pagination(store, [good, cyclic], "exchange_prices").status
        is ProbeStatus.INCOMPLETE
    )
    manifest = layout.path(Area.MANIFESTS) / "intrinio" / "runs" / f"{good}.json"
    record = json.loads(manifest.read_text())
    record["parameters"]["date"] = "2024-06-05"
    manifest.chmod(0o600)
    manifest.write_text(json.dumps(record))
    with pytest.raises(ArtifactError, match="planned scope"):
        compare_pagination(store, [good, cyclic], "exchange_prices")


# --- acceptance criteria ------------------------------------------------------------------------


def synthetic_result(status: ProbeStatus, **outcomes: Outcome) -> ProbeResult:
    checks_ = tuple(CheckResult(k.replace("__", "."), v, "synthetic") for k, v in outcomes.items())
    return ProbeResult("synthetic", status, {}, checks_, (), ())


def by_id(results: Sequence[CriterionResult]) -> Mapping[str, CriterionStatus]:
    return {r.criterion.criterion_id: r.status for r in results}


def test_no_evidence_is_never_a_pass() -> None:
    evaluated = evaluate_criteria([])
    assert set(by_id(evaluated).values()) == {CriterionStatus.NOT_EVALUATED}
    assert candidate_outcome(evaluated)[0] is VendorOutcome.INCONCLUSIVE


def test_partially_observed_evidence_cannot_meet_a_criterion() -> None:
    only_schema = synthetic_result(ProbeStatus.PASS, prices__schema=Outcome.PASS)
    evaluated = by_id(evaluate_criteria([only_schema]))
    assert evaluated["AC-PX-1"] is CriterionStatus.INCONCLUSIVE  # three checks never observed


def test_a_successful_response_cannot_satisfy_a_criterion_by_itself() -> None:
    # A probe whose request succeeded but whose checks are inconclusive.
    result = synthetic_result(
        ProbeStatus.INCONCLUSIVE,
        prices__schema=Outcome.PASS,
        prices__frequency=Outcome.INCONCLUSIVE,
    )
    assert by_id(evaluate_criteria([result]))["AC-PX-1"] is CriterionStatus.INCONCLUSIVE


def test_partial_or_denied_evidence_cannot_pass() -> None:
    names = ("prices__schema", "prices__frequency", "prices__duplicates", "prices__ohlcv_validity")
    passing = dict.fromkeys(names, Outcome.PASS)
    assert (
        by_id(evaluate_criteria([synthetic_result(ProbeStatus.PASS, **passing)]))["AC-PX-1"]
        is CriterionStatus.MET
    )
    denied = synthetic_result(ProbeStatus.ACCESS_DENIED, **passing)
    assert by_id(evaluate_criteria([denied]))["AC-PX-1"] is CriterionStatus.INCONCLUSIVE
    one_failed_case = synthetic_result(ProbeStatus.FAIL, prices__ohlcv_validity=Outcome.FAIL)
    assert (
        by_id(evaluate_criteria([synthetic_result(ProbeStatus.PASS, **passing), one_failed_case]))[
            "AC-PX-1"
        ]
        is CriterionStatus.NOT_MET
    )


def test_unsupported_terminal_outcomes_require_a_supplemental_source() -> None:
    result = synthetic_result(
        ProbeStatus.UNSUPPORTED, corporate_actions__terminal_outcome=Outcome.UNSUPPORTED
    )
    evaluated = evaluate_criteria([result])
    assert by_id(evaluated)["AC-CA-4"] is CriterionStatus.NOT_MET
    assert candidate_outcome(evaluated)[0] is VendorOutcome.REQUIRES_SUPPLEMENTAL_SOURCE


def test_failed_non_substitutable_requirement_rejects() -> None:
    result = synthetic_result(ProbeStatus.FAIL, merger__acquirer_contamination=Outcome.FAIL)
    outcome, reasons = candidate_outcome(evaluate_criteria([result]))
    assert outcome is VendorOutcome.REJECTED
    assert "AC-ID-3: NOT_MET" in reasons


def test_manual_evidence_rules() -> None:
    gaps = synthetic_result(ProbeStatus.INCONCLUSIVE, prices__session_gaps=Outcome.INCONCLUSIVE)
    met = ManualEvidence(CriterionStatus.MET, "verified against an exchange calendar (private ref)")
    assert by_id(evaluate_criteria([gaps], {"AC-PX-3": met}))["AC-PX-3"] is CriterionStatus.MET
    assert (
        by_id(evaluate_criteria([], {"AC-PX-3": met}))["AC-PX-3"] is CriterionStatus.NOT_EVALUATED
    )
    failed = synthetic_result(ProbeStatus.FAIL, prices__session_gaps=Outcome.FAIL)
    assert (
        by_id(evaluate_criteria([failed], {"AC-PX-3": met}))["AC-PX-3"] is CriterionStatus.NOT_MET
    )
    downgrade = ManualEvidence(CriterionStatus.INCONCLUSIVE, "doubt recorded")
    names = ("prices__schema", "prices__frequency", "prices__duplicates", "prices__ohlcv_validity")
    passing = synthetic_result(ProbeStatus.PASS, **dict.fromkeys(names, Outcome.PASS))
    assert (
        by_id(evaluate_criteria([passing], {"AC-PX-1": downgrade}))["AC-PX-1"]
        is CriterionStatus.INCONCLUSIVE
    )
    assert by_id(evaluate_criteria([passing], {"AC-PX-1": met}))["AC-PX-1"] is CriterionStatus.MET
    with pytest.raises(ValueError, match="unknown"):
        evaluate_criteria([], {"AC-NOPE": met})
    with pytest.raises(ValueError, match="reference"):
        ManualEvidence(CriterionStatus.MET, " ")


def test_full_approval_needs_every_mandatory_criterion_and_is_never_limited_scope() -> None:
    everything = synthetic_result(
        ProbeStatus.PASS,
        **{c.replace(".", "__"): Outcome.PASS for crit in CRITERIA for c in crit.evidence},
    )
    manual = {
        c.criterion_id: ManualEvidence(CriterionStatus.MET, "synthetic reference")
        for c in CRITERIA
        if c.manual
    }
    evaluated = evaluate_criteria([everything], manual)
    assert candidate_outcome(evaluated)[0] is VendorOutcome.APPROVED_AS_PRIMARY
    unverified = by_id(evaluate_criteria([everything]))
    assert unverified["AC-PX-2"] is CriterionStatus.INCONCLUSIVE  # probes alone cannot verify
    without_licensing = {k: v for k, v in manual.items() if k != "AC-LIC-1"}
    assert (
        candidate_outcome(evaluate_criteria([everything], without_licensing))[0]
        is VendorOutcome.INCONCLUSIVE
    )
    outcomes = {
        candidate_outcome(evaluate_criteria([r]))[0]
        for r in (everything, synthetic_result(ProbeStatus.FAIL))
    }
    assert VendorOutcome.APPROVED_FOR_LIMITED_SCOPE not in outcomes


def test_criteria_reference_only_existing_checks() -> None:
    from equity_research.vendors.intrinio.probes.registry import PROBES

    known = {check_id for probe in PROBES.values() for check_id, _ in probe.checks}
    known |= {
        "pagination.record_multiset", "pagination.ordering", "pagination.duplicates",
        "revisions.identity_consistency", "revisions.values", "usage.consumption",
    }  # fmt: skip
    for criterion in CRITERIA:
        assert set(criterion.evidence) <= known, criterion.criterion_id


def test_new_probes_are_registered_and_plan_offline() -> None:
    for probe_id in (
        "account.usage",
        "identity.merger_splicing",
        "listing.exchange_history",
        "pagination.exchange_prices",
    ):
        probe = get_probe(probe_id)
        assert probe.probe_id == probe_id
        assert all(c[0] for c in probe.checks)
