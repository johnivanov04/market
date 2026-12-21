"""Offline end-to-end trial rehearsal: plan, synthetic retrieval, storage, comparison,
acceptance evaluation and a sample-limited summary. No network, no real credentials."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from equity_research.private_data.storage import PRIVATE_ROOT_ENV, Area
from equity_research.vendors.intrinio import cli
from equity_research.vendors.intrinio.probes.registry import PROBES
from support.synthetic_intrinio import (
    SYNTHETIC_KEY_VALUE,
    FakeClock,
    Reply,
    price_row,
    prices_page,
    private_layout,
    security,
    store_run,
)

PLANS = {
    "account.usage": [],
    "identity.reference": ["ticker=SYN"],
    "identity.merger_splicing": [
        "target=sec_TGT1",
        "acquirer=sec_ACQ2",
        "target_last_date=2022-10-27",
    ],
    "listing.exchange_history": [
        "identifier=sec_L001",
        "listing_periods=2000-01-03:2002-01-11:XNYS",
    ],
    "prices.daily": ["identifier=SYN"],
    "corporate_actions.coverage": ["identifier=SYN"],
    "fundamentals.availability": ["company=SYN", "fundamental_ids=fun_A001"],
    "pagination.exchange_prices": ["date=2024-06-03", "tickers=AAA,BBB"],
}


def _forbid_transport() -> object:
    raise AssertionError("a transport was created")


def test_every_probe_plans_offline_without_credentials_or_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert set(PLANS) == set(PROBES)
    monkeypatch.setattr(cli, "make_transport", _forbid_transport)
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(tmp_path / "never-created"))
    assert "INTRINIO_API_KEY" not in os.environ
    for probe_id, params in PLANS.items():
        argv = ["plan", probe_id, *[x for p in params for x in ("--param", p)]]
        assert cli.main(argv) == 0, probe_id
        assert cli.main(["describe", probe_id]) == 0
    output = capsys.readouterr().out
    assert output.count("nothing is sent") == len(PLANS)
    assert "https://api-v2.intrinio.com/account/current_usage" in output
    assert not (tmp_path / "never-created").exists()


def _vendor(state: dict[str, object]):
    def handler(path: str, query: dict[str, str]) -> Reply:
        if path == "/account/current_usage":
            return Reply(payload={"usage": [{"access_code": "feed", "count": str(state["count"]),
                                             "limit": "500", "seconds_until_reset": "1000",
                                             "percentage_used": "1"}]})  # fmt: skip
        if path == "/securities/SYN":
            record = security("sec_SYN1", "SYN", delisted=True, last_stock_price="2023-05-02")
            return Reply(payload={**record, "first_stock_price": "2023-04-27"})
        if path == "/securities/SYN/prices":
            return Reply(
                payload=prices_page(
                    [price_row("2023-04-27", 9), price_row("2023-04-28", 8.5)], None
                )
            )
        if path == "/securities/SYN/prices/adjustments":
            return Reply(status=403, payload={"message": "synthetic: not in plan"})
        if path == "/securities/SYN/dividends/latest":
            return Reply(status=404, payload={})
        if path == "/companies/SYN/fundamentals":
            record = {"id": "fun_A001", "statement_code": "income_statement", "fiscal_year": 2024,
                      "fiscal_period": "Q1", "type": "QTR", "end_date": "2024-03-31",
                      "filing_date": "2024-05-02T16:05:00-04:00", "is_latest": True,
                      "updated_date": "2024-05-02T16:30:00-04:00"}  # fmt: skip
            return Reply(payload={"fundamentals": [record], "next_page": None})
        if path == "/companies/SYN/filings":
            return Reply(payload={"filings": [], "next_page": None})
        if path == "/fundamentals/fun_A001":
            return Reply(payload={"id": "fun_A001", "updated_date": "2024-05-02T16:30:00-04:00"})
        if path == "/fundamentals/fun_A001/reported_financials":
            rows = [{"xbrl_tag": {"tag": "Revenues"}, "value": state["revenue"], "dimensions": []}]
            return Reply(payload={"reported_financials": rows, "next_page": None})
        if path == "/stock_exchanges/USCOMP/prices":
            rows: list[dict[str, object]] = [
                {**price_row("2024-06-03", 10), "security": {"id": f"sec_{t}"}} for t in "ABCD"
            ]
            offset = query.get("next_page", "P0")[1:]
            size, start = int(query["page_size"]), int(offset) if offset.isdigit() else 0
            token = (
                f"P{start + size}" if start + size < len(rows) and not state.get("cycle") else None
            )
            if state.get("cycle"):
                token = "LOOP"
            return Reply(payload={"stock_prices": rows[start : start + size], "next_page": token})
        return Reply(status=404, payload={})

    return handler


def test_synthetic_trial_rehearsal_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = private_layout(tmp_path)
    clock = FakeClock()
    state: dict[str, object] = {"count": 10, "revenue": 1000}
    vendor = _vendor(state)

    def run(probe_id: str, params: dict[str, str]) -> str:
        return store_run(layout, probe_id, params, vendor, clock=clock)

    usage_before = run("account.usage", {})
    prices_run = run("prices.daily", {"identifier": "SYN"})
    corporate = run("corporate_actions.coverage", {"identifier": "SYN"})
    snapshot_1 = run("fundamentals.availability", {"company": "SYN", "fundamental_ids": "fun_A001"})
    pages_small = run("pagination.exchange_prices", {"date": "2024-06-03", "page_size": "3"})
    pages_large = run("pagination.exchange_prices", {"date": "2024-06-03", "page_size": "100"})
    state["cycle"] = True
    pages_cyclic = run("pagination.exchange_prices", {"date": "2024-06-03", "page_size": "1"})
    state["revenue"] = 990  # silently revised value, no revision metadata change
    snapshot_2 = run("fundamentals.availability", {"company": "SYN", "fundamental_ids": "fun_A001"})
    state["count"] = 999
    usage_after = run("account.usage", {})

    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(layout.root))
    monkeypatch.setattr(cli, "make_transport", _forbid_transport)
    capsys.readouterr()

    assert cli.main(["compare", "pagination", pages_small, pages_large]) == 0
    assert "probe compare.pagination: PASS" in capsys.readouterr().out
    assert cli.main(["compare", "pagination", pages_small, pages_cyclic]) == 0
    assert "probe compare.pagination: INCOMPLETE" in capsys.readouterr().out
    assert cli.main(["compare", "fundamentals", snapshot_1, snapshot_2]) == 0
    assert "check revisions.values: FAIL" in capsys.readouterr().out
    middle = [prices_run, corporate, snapshot_1, pages_small, pages_large, pages_cyclic, snapshot_2]
    assert cli.main(["compare", "usage", usage_before, usage_after, "--between", *middle]) == 0
    assert "check usage.consumption: INCONCLUSIVE" in capsys.readouterr().out

    manual = tmp_path / "manual.json"
    manual.write_text(
        json.dumps({"AC-LIC-1": {"status": "MET", "evidence": "synthetic registration record"}})
    )
    argv = [
        "evaluate",
        *[x for r in (usage_before, prices_run, corporate, snapshot_1) for x in ("--run", r)],
        "--compare-pagination", f"exchange_prices:{pages_small},{pages_large}",
        "--compare-fundamentals", f"{snapshot_1},{snapshot_2}",
        "--compare-usage", f"{usage_before},{','.join(middle)},{usage_after}",
        "--manual", str(manual),
    ]  # fmt: skip
    assert cli.main(argv) == 0
    output = capsys.readouterr().out
    assert (
        "AC-CA-4 (mandatory): NOT_MET" in output
    )  # unsupported terminal outcome stays unsupported
    assert "AC-CA-3 (mandatory): NOT_MET" in output
    assert "AC-PX-2 (mandatory): INCONCLUSIVE" in output  # no manual raw-price verification
    assert "AC-OPS-2 (mandatory): MET" in output
    assert "AC-FD-2 (optional): NOT_MET" in output  # silent revision
    assert "AC-LIC-1 (mandatory): MET" in output
    assert "candidate outcome (advisory): INTRINIO_REQUIRES_SUPPLEMENTAL_SOURCE" in output
    assert "APPROVED" not in output
    for secret_or_value in (
        SYNTHETIC_KEY_VALUE,
        "990",
        "1000",
        "sec_SYN1",
        "synthetic: not in plan",
    ):
        assert secret_or_value not in output

    worksheet_path = Path(output.strip().splitlines()[-1].split(": ", 1)[1])
    worksheet = json.loads(worksheet_path.read_text())
    statuses = {r["probe_id"]: r["status"] for r in worksheet["results"]}
    assert statuses["prices.daily"] != "PASS"  # failures and denials remain visible
    assert statuses["corporate_actions.coverage"] == "ACCESS_DENIED"  # required 403 stays visible
    assert worksheet["note"].startswith("Advisory only")
    assert worksheet_path.is_relative_to(layout.path(Area.REPORTS))
    for file in layout.root.rglob("*"):
        if file.is_file():
            assert SYNTHETIC_KEY_VALUE.encode() not in file.read_bytes()


def test_evaluate_rejects_bad_manual_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = private_layout(tmp_path)
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(layout.root))
    bad = tmp_path / "manual.json"
    bad.write_text(json.dumps({"AC-LIC-1": {"status": "MET", "evidence": ""}}))
    assert cli.main(["evaluate", "--manual", str(bad)]) == 2
    bad.write_text("{not json")
    assert cli.main(["evaluate", "--manual", str(bad)]) == 2
    assert "invalid manual evidence" in capsys.readouterr().err
