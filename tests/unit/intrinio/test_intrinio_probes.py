"""Validation probes: economic and temporal semantics on synthetic responses."""

from collections.abc import Mapping
from decimal import Decimal

import pytest

from equity_research.vendors.intrinio.artifacts import SavedRetrieval
from equity_research.vendors.intrinio.client import decode_json_object
from equity_research.vendors.intrinio.endpoints import endpoint
from equity_research.vendors.intrinio.errors import FailureCategory
from equity_research.vendors.intrinio.pagination import Completion
from equity_research.vendors.intrinio.probes import (
    corporate_actions,
    fundamentals,
    identity,
    prices,
)
from equity_research.vendors.intrinio.probes.corporate_actions import (
    EventEvidence,
    EventKind,
    assess,
)
from equity_research.vendors.intrinio.probes.framework import (
    SAMPLE_LIMITATION,
    CheckResult,
    Outcome,
    Probe,
    ProbeParameterError,
    ProbeStatus,
    evaluate,
)
from equity_research.vendors.intrinio.probes.registry import PROBES
from equity_research.vendors.intrinio.probes.values import TimestampKind, classify_timestamp
from support.synthetic_intrinio import (
    body,
    fundamental,
    history_row,
    price_row,
    prices_page,
    security,
)


def saved(
    key: str,
    *payloads: object,
    completion: Completion = Completion.COMPLETE,
    failure: FailureCategory | None = None,
) -> SavedRetrieval:
    return SavedRetrieval(
        retrieval_id=f"syn-{key}",
        endpoint=endpoint(key),
        identifier="SYN",
        query={},
        completion=completion,
        failure=failure,
        detail="synthetic",
        payloads=tuple(decode_json_object(body(p)) for p in payloads),
        started_at="2026-12-07T00:00:00+00:00",
        completed_at="2026-12-07T00:00:01+00:00",
    )


def checks(results: list[CheckResult]) -> Mapping[str, CheckResult]:
    return {c.check_id: c for c in results}


def run_probe(probe: Probe, params: dict[str, str], data: dict[str, SavedRetrieval]):
    resolved = probe.resolve_parameters(params)
    return evaluate(probe, resolved, probe.plan(resolved), data)


# --- framework status rules ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("failure", "completion", "status"),
    [
        (FailureCategory.AUTHORIZATION, Completion.FAILED, ProbeStatus.ACCESS_DENIED),
        (FailureCategory.AUTHENTICATION, Completion.FAILED, ProbeStatus.ACCESS_DENIED),
        (FailureCategory.UNSUPPORTED_STRUCTURE, Completion.FAILED, ProbeStatus.UNSUPPORTED),
        (FailureCategory.NOT_FOUND, Completion.FAILED, ProbeStatus.INCONCLUSIVE),
        (FailureCategory.SERVER_ERROR, Completion.FAILED, ProbeStatus.INCOMPLETE),
        (
            FailureCategory.INCOMPLETE_PAGINATION,
            Completion.INCOMPLETE_CYCLE,
            ProbeStatus.INCOMPLETE,
        ),
        (FailureCategory.BUDGET_EXHAUSTED, Completion.INCOMPLETE_LIMIT, ProbeStatus.INCOMPLETE),
    ],
)
def test_required_retrieval_failures_set_the_probe_status(
    failure: FailureCategory, completion: Completion, status: ProbeStatus
) -> None:
    data = {
        "prices": saved(
            "security_prices",
            prices_page([price_row("2024-01-02", 10)], "T1"),
            completion=completion,
            failure=failure,
        )
    }
    result = run_probe(prices.PROBE, {"identifier": "SYN"}, data)
    assert result.status is status
    assert result.status is not ProbeStatus.PASS


def test_missing_required_retrieval_is_incomplete_and_optional_is_an_uncertainty() -> None:
    result = run_probe(prices.PROBE, {"identifier": "SYN"}, {})
    assert result.status is ProbeStatus.INCOMPLETE
    denied_optional = {
        "prices": saved("security_prices", prices_page([price_row("2024-01-02", 10)], None)),
        "lookup": saved(
            "security", {}, completion=Completion.FAILED, failure=FailureCategory.AUTHORIZATION
        ),
    }
    result = run_probe(prices.PROBE, {"identifier": "SYN"}, denied_optional)
    assert result.status is not ProbeStatus.ACCESS_DENIED
    assert any("lookup" in u for u in result.uncertainties)


def test_every_result_is_sample_limited_and_summary_has_no_vendor_values() -> None:
    data = {
        "prices": saved("security_prices", prices_page([price_row("2024-01-02", 123.45)], None))
    }
    result = run_probe(prices.PROBE, {"identifier": "SYN"}, data)
    assert result.uncertainties[0] == SAMPLE_LIMITATION
    summary = "\n".join(result.summary_lines())
    assert "123.45" not in summary
    assert "2024-01-02" not in summary
    assert "2024-01-02" in str(result.report())  # vendor values go to the private report


def test_probe_parameters_are_validated_before_planning() -> None:
    with pytest.raises(ProbeParameterError, match="missing"):
        prices.PROBE.plan({})
    with pytest.raises(ProbeParameterError, match="unknown"):
        prices.PROBE.plan({"identifier": "SYN", "api_key": "x"})
    with pytest.raises(ProbeParameterError):
        prices.PROBE.plan({"identifier": "../x"})
    with pytest.raises(ProbeParameterError, match="between"):
        prices.PROBE.plan({"identifier": "SYN", "max_pages": "1000"})
    with pytest.raises(ProbeParameterError, match="after"):
        prices.PROBE.plan(
            {"identifier": "SYN", "start_date": "2024-02-01", "end_date": "2024-01-01"}
        )


def test_registry_probes_plan_within_their_caps() -> None:
    params = {
        "identity.reference": {"ticker": "SYN", "identifiers": "sec_A,sec_B"},
        "prices.daily": {"identifier": "SYN"},
        "corporate_actions.coverage": {"identifier": "SYN"},
        "fundamentals.availability": {"company": "SYN", "fundamental_ids": "fun_A"},
        "account.usage": {},
        "identity.merger_splicing": {
            "target": "sec_T",
            "acquirer": "sec_A",
            "target_last_date": "2022-10-27",
            "target_ticker": "SYN",
        },
        "listing.exchange_history": {
            "identifier": "sec_L",
            "listing_periods": "2000-01-03:2002-01-11:XNYS;2002-01-14:2004-11-17:OTC",
        },
        "pagination.exchange_prices": {"date": "2024-06-03", "tickers": "AAA,BBB"},
    }
    for probe_id, probe in PROBES.items():
        planned = probe.plan(params[probe_id])
        assert sum(p.max_pages for p in planned) <= probe.max_requests
        assert all(p.url().startswith("https://api-v2.intrinio.com/") for p in planned)


# --- identity -------------------------------------------------------------------------------


def _identity(
    history: list[dict[str, object]],
    listed: list[dict[str, object]],
    delisted: list[dict[str, object]],
):
    data = {
        "history_by_ticker": saved("security_history_by_ticker", {"securities": history}),
        "securities_by_ticker": saved("securities", {"securities": listed, "next_page": None}),
        "delisted_by_ticker": saved("securities", {"securities": delisted, "next_page": None}),
    }
    return run_probe(identity.PROBE, {"ticker": "SYN"}, data)


def test_ticker_reuse_by_distinct_securities_is_recognized_not_merged() -> None:
    result = _identity(
        [
            history_row("sec_OLD1", "SYN", "1995-01-03", "2001-06-29"),
            history_row("sec_NEW2", "SYN", "2010-03-01", "2026-12-04"),
        ],
        [security("sec_NEW2", "SYN")],
        [security("sec_OLD1", "SYN", company_id="com_OLD")],
    )
    c = checks(list(result.checks))
    assert c["identity.ticker_ambiguity"].outcome is Outcome.PASS
    assert any("reuse candidate" in d for d in c["identity.ticker_ambiguity"].details)
    assert c["identity.delisted_discovery"].outcome is Outcome.PASS
    assert c["identity.historical_classification"].outcome is Outcome.UNSUPPORTED
    assert result.status is ProbeStatus.UNSUPPORTED  # present-day classifications only


def test_one_instrument_under_two_ids_is_a_conflicting_mapping() -> None:
    result = _identity(
        [
            history_row("sec_AAA1", "SYN", "2000-01-03", "2020-01-02"),
            {
                **history_row("sec_BBB2", "SYN", "2010-01-04", "2026-12-04"),
                "composite_figi": "FIGIAAA1",
            },
        ],
        [],
        [],
    )
    c = checks(list(result.checks))
    assert c["identity.ticker_ambiguity"].outcome is Outcome.FAIL
    assert result.status is ProbeStatus.FAIL


def test_concurrent_ids_on_one_ticker_are_inconclusive_multiple_securities() -> None:
    result = _identity(
        [
            history_row("sec_CLA1", "SYN", "2000-01-03", None),
            history_row("sec_CLB2", "SYN", "2000-01-03", "2026-12-04"),
        ],
        [security("sec_CLA1", "SYN"), security("sec_CLB2", "SYN")],
        [],
    )
    c = checks(list(result.checks))
    assert c["identity.ticker_ambiguity"].outcome is Outcome.INCONCLUSIVE
    assert c["identity.history_dates"].outcome is Outcome.INCONCLUSIVE
    assert c["identity.issuer_vs_security"].outcome is Outcome.PASS
    assert any("2 securities" in d for d in c["identity.issuer_vs_security"].details)
    assert c["identity.delisted_discovery"].outcome is Outcome.INCONCLUSIVE


def test_missing_and_duplicate_and_conflicting_vendor_ids() -> None:
    result = _identity(
        [],
        [security("sec_DUP1", "SYN"), security("sec_DUP1", "SYN"), {"ticker": "SYN"}],
        [security("sec_DUP1", "SYN", company_id="com_OTHER")],
    )
    c = checks(list(result.checks))
    assert c["identity.ids_present"].outcome is Outcome.FAIL
    assert c["identity.ids_consistent"].outcome is Outcome.FAIL
    assert any("conflicting company_id" in d for d in c["identity.ids_consistent"].details)
    assert any("duplicate" in d for d in c["identity.ids_consistent"].details)


def test_inverted_history_dates_fail() -> None:
    result = _identity([history_row("sec_X001", "SYN", "2020-01-02", "2019-01-02")], [], [])
    assert checks(list(result.checks))["identity.history_dates"].outcome is Outcome.FAIL


# --- prices ---------------------------------------------------------------------------------


def _prices(
    rows: list[dict[str, object]],
    *,
    adjustments: list[dict[str, object]] | None = None,
    lookup: dict[str, object] | None = None,
    params: dict[str, str] | None = None,
):
    data = {"prices": saved("security_prices", prices_page(rows, None))}
    if adjustments is not None:
        data["adjustments"] = saved(
            "security_adjustments", {"stock_price_adjustments": adjustments, "next_page": None}
        )
    if lookup is not None:
        data["lookup"] = saved("security", lookup)
    result = run_probe(prices.PROBE, {"identifier": "SYN", **(params or {})}, data)
    return result, checks(list(result.checks))


def test_clean_prices_still_need_raw_and_session_verification() -> None:
    rows = [price_row("2024-01-02", 10), price_row("2024-01-03", 11), price_row("2024-01-04", 12)]
    result, c = _prices(rows, adjustments=[], lookup={"first_stock_price": "2024-01-02"})
    for name in (
        "prices.schema",
        "prices.duplicates",
        "prices.ordering",
        "prices.ohlcv_validity",
        "prices.extent",
    ):
        assert c[name].outcome is Outcome.PASS, name
    assert c["prices.session_gaps"].outcome is Outcome.INCONCLUSIVE
    assert c["prices.universe_support"].outcome is Outcome.INCONCLUSIVE
    assert result.status is ProbeStatus.INCONCLUSIVE  # a clean response is not a full pass


def test_missing_observations_are_candidates_never_filled() -> None:
    rows = [price_row("2024-01-02", 10), price_row("2024-01-05", 11)]  # Wed, Thu missing
    _, c = _prices(rows)
    gaps = c["prices.session_gaps"]
    assert gaps.outcome is Outcome.INCONCLUSIVE
    assert "not verified missing exchange sessions" in gaps.summary
    assert sum("weekday without a row" in d for d in gaps.details) == 2


@pytest.mark.parametrize(
    "bad",
    [
        {"close": 0},
        {"low": -1},
        {"volume": -5},
        {"high": 9},  # high below close
        {"low": 10.5, "open": 10},  # low above open
        {"adj_close": -1},
    ],
)
def test_invalid_ohlcv_fails(bad: dict[str, object]) -> None:
    row = price_row("2024-01-02", 10)
    row.update(bad)
    _, c = _prices([row, price_row("2024-01-03", 10)])
    assert c["prices.ohlcv_validity"].outcome is Outcome.FAIL


def test_duplicate_and_conflicting_sessions() -> None:
    _, c = _prices([price_row("2024-01-02", 10), price_row("2024-01-02", 10)])
    assert c["prices.duplicates"].outcome is Outcome.INCONCLUSIVE
    _, c = _prices([price_row("2024-01-02", 10), price_row("2024-01-02", 10.5)])
    assert c["prices.duplicates"].outcome is Outcome.FAIL


def test_schema_nulls_intraperiod_and_ordering() -> None:
    rows = [
        price_row("2024-01-03", 10, volume=None),
        price_row("2024-01-02", 10, intraperiod=True),
        price_row("2024-01-04", 10),
    ]
    _, c = _prices(rows)
    assert c["prices.missing_values"].outcome is Outcome.INCONCLUSIVE
    assert c["prices.frequency"].outcome is Outcome.INCONCLUSIVE
    assert c["prices.ordering"].outcome is Outcome.INCONCLUSIVE
    row = price_row("2024-01-02", 10)
    del row["close"]
    _, c = _prices([row, price_row("2024-01-03", 10, open="10")])
    assert c["prices.schema"].outcome is Outcome.FAIL
    assert any("close absent" in d for d in c["prices.schema"].details)
    assert any("open has a non-numeric" in d for d in c["prices.schema"].details)


def test_precision_is_exact_decimal() -> None:
    _, c = _prices([price_row("2024-01-02", 10.1234), price_row("2024-01-03", 10.1)])
    assert "close: up to 4 decimal place(s)" in c["prices.precision"].details


def test_adjusted_versus_unadjusted_ratio_changes_need_adjustment_records() -> None:
    rows = [
        price_row("2024-01-02", 100, adj_open=50, adj_high=50.5, adj_low=49.5, adj_close=50),
        price_row("2024-01-03", 50),  # split took effect: ratio 0.5 -> 1.0
    ]
    _, c = _prices(rows, adjustments=[])
    assert c["prices.adjustment_consistency"].outcome is Outcome.INCONCLUSIVE
    assert any("unexplained" in d for d in c["prices.adjustment_consistency"].details)
    _, c = _prices(
        rows, adjustments=[{"date": "2024-01-03", "factor": 0.5, "split_ratio": 2, "dividend": 0}]
    )
    assert c["prices.adjustment_consistency"].outcome is Outcome.PASS


def test_identical_raw_and_adjusted_are_flagged_as_indistinguishable() -> None:
    _, c = _prices([price_row("2024-01-02", 10), price_row("2024-01-03", 11)], adjustments=[])
    assert any("indistinguishable" in d for d in c["prices.adjustment_consistency"].details)


def test_history_truncated_before_documented_first_price_fails() -> None:
    _, c = _prices(
        [price_row("2024-06-03", 10), price_row("2024-06-04", 10)],
        lookup={"first_stock_price": "1990-01-02"},
    )
    assert c["prices.extent"].outcome is Outcome.FAIL
    _, c = _prices([price_row("2024-01-02", 10)], params={"start_date": "2024-02-01"})
    assert c["prices.extent"].outcome is Outcome.FAIL  # rows outside the requested range


# --- corporate actions: vendor-neutral assessment of synthetic cases ------------------------

D = Decimal
CASES: dict[str, tuple[EventEvidence, Outcome]] = {
    "conventional split": (
        EventEvidence(
            EventKind.SPLIT,
            {"ratio": D(2), "ratio_convention": "new_per_old", "effective_session": "2024-06-10"},
            "synthetic",
        ),
        Outcome.PASS,
    ),
    "reverse split": (
        EventEvidence(
            EventKind.SPLIT,
            {
                "ratio": D("0.125"),
                "ratio_convention": "new_per_old",
                "effective_session": "2024-08-02",
            },
            "synthetic",
        ),
        Outcome.PASS,
    ),
    "cash dividend": (
        EventEvidence(
            EventKind.CASH_DIVIDEND,
            {
                "amount": D("0.25"),
                "currency": "USD",
                "ex_date": "2024-02-09",
                "pay_date": "2024-02-15",
                "amount_basis": "raw",
            },
            "synthetic",
        ),
        Outcome.PASS,
    ),
    "cash acquisition": (
        EventEvidence(
            EventKind.CASH_ACQUISITION,
            {
                "cash_per_share": D("54.20"),
                "currency": "USD",
                "completion_evidence": "filing",
                "payment_evidence": "filing",
            },
            "synthetic",
        ),
        Outcome.PASS,
    ),
    "stock acquisition": (
        EventEvidence(
            EventKind.STOCK_ACQUISITION,
            {
                "successor_security": "sec_SUCC",
                "exchange_ratio": D("0.5"),
                "completion_evidence": "filing",
                "delivery_evidence": "filing",
            },
            "synthetic",
        ),
        Outcome.PASS,
    ),
    "mixed acquisition": (
        EventEvidence(
            EventKind.MIXED_ACQUISITION,
            {
                "cash_per_share": D(50),
                "currency": "USD",
                "successor_security": "sec_SUCC",
                "exchange_ratio": D(1),
                "completion_evidence": "filing",
                "payment_evidence": "filing",
                "delivery_evidence": "filing",
            },
            "synthetic",
        ),
        Outcome.PASS,
    ),
    "spinoff": (
        EventEvidence(
            EventKind.SPINOFF,
            {
                "child_security": "sec_CHLD",
                "distribution_ratio": D("0.333"),
                "ex_date": "2014-10-01",
                "distribution_evidence": "filing",
            },
            "synthetic",
        ),
        Outcome.PASS,
    ),
    "delisting with unknown proceeds": (
        EventEvidence(
            EventKind.DELISTING,
            {"last_trading_session": "2023-05-02", "terminal_proceeds": None},
            "synthetic",
        ),
        Outcome.UNSUPPORTED,
    ),
    "confirmed zero recovery": (
        EventEvidence(
            EventKind.ZERO_RECOVERY,
            {"cancellation_without_consideration": "plan of reorganization"},
            "synthetic",
        ),
        Outcome.PASS,
    ),
    "partially known consideration": (
        EventEvidence(
            EventKind.MIXED_ACQUISITION,
            {
                "cash_per_share": D(30),
                "currency": "USD",
                "successor_security": "sec_SUCC",
                "exchange_ratio": D(1),
                "completion_evidence": "filing",
                "payment_evidence": "filing",
                "delivery_evidence": "filing",
                "unsupported_components": "contingent value right",
            },
            "synthetic",
        ),
        Outcome.UNSUPPORTED,
    ),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_synthetic_corporate_action_cases(case: str) -> None:
    evidence, expected = CASES[case]
    assert assess(evidence).outcome is expected


def test_missing_proceeds_are_never_zero_and_bankruptcy_is_not_worthlessness() -> None:
    delisting = assess(
        EventEvidence(EventKind.DELISTING, {"last_trading_session": "2023-05-02"}, "synthetic")
    )
    assert delisting.outcome is Outcome.UNSUPPORTED
    assert "terminal_proceeds" in delisting.missing
    assert any("never inferred as zero" in n for n in delisting.notes)
    zero = assess(
        EventEvidence(
            EventKind.ZERO_RECOVERY,
            {"bankruptcy_filed": "2023-04-23", "delisted": True},
            "synthetic",
        )
    )
    assert zero.outcome is Outcome.UNSUPPORTED
    assert any("does not establish zero" in n for n in zero.notes)
    explicit_zero = assess(
        EventEvidence(
            EventKind.DELISTING,
            {"last_trading_session": "2023-05-02", "terminal_proceeds": D(0)},
            "synthetic",
        )
    )
    assert explicit_zero.outcome is Outcome.PASS  # an explicit, evidenced zero is data


def test_announcement_schedule_and_terms_are_not_completion_payment_or_delivery() -> None:
    cash = assess(
        EventEvidence(
            EventKind.CASH_ACQUISITION,
            {
                "cash_per_share": D(10),
                "currency": "USD",
                "announcement_date": "2024-01-02",
                "scheduled_payment_date": "2024-03-01",
            },
            "synthetic",
        )
    )
    assert cash.outcome is Outcome.INCONCLUSIVE
    assert {"completion_evidence", "payment_evidence"} <= set(cash.missing)
    assert any("announcement is not evidence of completion" in n for n in cash.notes)
    assert any("not evidence that cash was paid" in n for n in cash.notes)
    stock = assess(
        EventEvidence(
            EventKind.STOCK_ACQUISITION,
            {"successor_security": "sec_S", "exchange_ratio": D(1), "announced_terms": "1 for 1"},
            "synthetic",
        )
    )
    assert any("not evidence that shares were delivered" in n for n in stock.notes)


def test_nonpositive_ratios_fail() -> None:
    assert (
        assess(
            EventEvidence(
                EventKind.SPLIT,
                {"ratio": D(0), "ratio_convention": "x", "effective_session": "d"},
                "s",
            )
        ).outcome
        is Outcome.FAIL
    )
    assert (
        assess(EventEvidence(EventKind.CASH_DIVIDEND, {"amount": D(-1)}, "s")).outcome
        is Outcome.FAIL
    )


def test_intrinio_fields_support_no_acquisition_spinoff_or_terminal_outcome() -> None:
    data = {
        "lookup": saved(
            "security", security("sec_GONE", "SYN", delisted=True, last_stock_price="2023-05-02")
        ),
        "adjustments": saved(
            "security_adjustments",
            {
                "stock_price_adjustments": [
                    {
                        "date": "2023-01-10",
                        "factor": 0.25,
                        "split_ratio": 4,
                        "dividend": 0,
                        "dividend_currency": None,
                    },
                    {
                        "date": "2022-11-07",
                        "factor": 0.99,
                        "split_ratio": 1,
                        "dividend": 0.23,
                        "dividend_currency": "USD",
                    },
                ],
                "next_page": None,
            },
        ),
    }
    result = run_probe(corporate_actions.PROBE, {"identifier": "SYN"}, data)
    c = checks(list(result.checks))
    assert c["corporate_actions.schema"].outcome is Outcome.PASS
    assert c["corporate_actions.splits"].outcome is Outcome.INCONCLUSIVE  # convention undocumented
    assert c["corporate_actions.dividends"].outcome is Outcome.INCONCLUSIVE  # no ex/pay dates
    for name in ("acquisitions", "spinoffs", "successor_ids", "terminal_outcome"):
        assert c[f"corporate_actions.{name}"].outcome is Outcome.UNSUPPORTED, name
    assert any(
        "never inferred as zero" in d for d in c["corporate_actions.terminal_outcome"].details
    )
    assert result.status is ProbeStatus.UNSUPPORTED


def test_invalid_adjustment_rows_fail_schema() -> None:
    data = {
        "lookup": saved("security", security("sec_A001", "SYN")),
        "adjustments": saved(
            "security_adjustments",
            {
                "stock_price_adjustments": [
                    {"date": "bad", "factor": 0},
                    {"date": "2024-01-02", "factor": 1, "dividend": -1},
                ],
                "next_page": None,
            },
        ),
    }
    c = checks(list(run_probe(corporate_actions.PROBE, {"identifier": "SYN"}, data).checks))
    assert c["corporate_actions.schema"].outcome is Outcome.FAIL
    assert len(c["corporate_actions.schema"].details) == 3


# --- fundamentals ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        (None, TimestampKind.MISSING),
        ("2024-05-02", TimestampKind.DATE_ONLY),
        ("2024-05-02T16:05:00", TimestampKind.DATETIME_NAIVE),
        ("2024-05-02T20:05:00Z", TimestampKind.DATETIME_WITH_OFFSET),
        ("2024-05-02T16:05:00-04:00", TimestampKind.DATETIME_WITH_OFFSET),
        ("May 2 2024", TimestampKind.UNPARSEABLE),
        (20240502, TimestampKind.UNPARSEABLE),
    ],
)
def test_timestamps_are_classified_by_form_without_assuming_a_timezone(
    value: object, kind: TimestampKind
) -> None:
    assert classify_timestamp(value)[0] is kind


def _fundamentals(
    reported: list[dict[str, object]],
    restated: list[dict[str, object]] | None = None,
    params: dict[str, str] | None = None,
):
    data = {
        "fundamentals_reported": saved(
            "company_fundamentals", {"fundamentals": reported, "next_page": None}
        ),
        "fundamentals_restated": saved(
            "company_fundamentals", {"fundamentals": restated or [], "next_page": None}
        ),
        "fundamentals_all": saved(
            "company_fundamentals", {"fundamentals": reported + (restated or []), "next_page": None}
        ),
    }
    result = run_probe(fundamentals.PROBE, {"company": "SYN", **(params or {})}, data)
    return result, checks(list(result.checks))


def test_offset_timestamps_are_only_candidates_never_actual() -> None:
    result, c = _fundamentals([fundamental("fun_A")])
    timing = c["fundamentals.timestamp_semantics"]
    assert timing.outcome is Outcome.INCONCLUSIVE
    assert "never ACTUAL" in timing.summary
    assert result.status is not ProbeStatus.PASS
    assert "actual" not in str(result.report()).replace("ACTUAL", "")


def test_unavailable_publication_time_is_unsupported() -> None:
    _, c = _fundamentals([fundamental("fun_A", filing_date=None, updated_date=None)])
    assert c["fundamentals.timestamp_semantics"].outcome is Outcome.UNSUPPORTED
    assert "only the fiscal period end" in c["fundamentals.timestamp_semantics"].summary


def test_filing_before_period_end_is_impossible() -> None:
    _, c = _fundamentals([fundamental("fun_A", filing_date="2024-03-01T10:00:00Z")])
    assert c["fundamentals.timestamp_semantics"].outcome is Outcome.FAIL


def test_filing_published_after_decision_is_detected_as_period_end_leakage() -> None:
    _, c = _fundamentals(
        [fundamental("fun_A")],
        params={"decision_times": "2024-04-30T20:00:00+00:00"},
    )
    leak = c["fundamentals.period_end_leakage"]
    assert leak.outcome is Outcome.PASS
    assert any("filed after it" in d for d in leak.details)


def test_date_only_filing_near_decision_cannot_be_ordered() -> None:
    _, c = _fundamentals(
        [fundamental("fun_A", filing_date="2024-05-02")],
        params={"decision_times": "2024-05-02T21:00:00+00:00"},
    )
    assert c["fundamentals.period_end_leakage"].outcome is Outcome.INCONCLUSIVE


def test_late_revision_with_original_retained_passes_revision_check() -> None:
    original = fundamental("fun_ORIG", is_latest=False)
    restated = fundamental("fun_REST", filing_date="2025-02-20T16:00:00-05:00", is_latest=True)
    _, c = _fundamentals([original], [restated])
    assert c["fundamentals.revisions"].outcome is Outcome.PASS


def test_restatement_without_original_or_conflicting_revisions() -> None:
    restated = fundamental("fun_REST", filing_date="2025-02-20T16:00:00-05:00")
    _, c = _fundamentals([], [restated])
    assert c["fundamentals.revisions"].outcome is Outcome.INCONCLUSIVE
    _, c = _fundamentals(
        [fundamental("fun_A")], [fundamental("fun_B", filing_date="2025-02-20T16:00:00-05:00")]
    )
    assert c["fundamentals.revisions"].outcome is Outcome.FAIL  # two records both is_latest


def test_values_updated_after_filing_are_flagged_as_current_not_historical() -> None:
    _, c = _fundamentals([fundamental("fun_A", updated_date="2025-08-01T00:00:00Z")])
    current = c["fundamentals.current_values"]
    assert current.outcome is Outcome.INCONCLUSIVE
    assert len(current.details) == 1


def test_no_restatement_in_sample_is_inconclusive() -> None:
    _, c = _fundamentals([fundamental("fun_A")])
    assert c["fundamentals.revisions"].outcome is Outcome.INCONCLUSIVE


def test_decision_times_require_offsets() -> None:
    with pytest.raises(ProbeParameterError, match="offset"):
        fundamentals.PROBE.plan({"company": "SYN", "decision_times": "2024-05-02T21:00:00"})
