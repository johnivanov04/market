"""CLI and end-to-end: offline by default, explicit live opt-in, synthetic transport only."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from equity_research.private_data.storage import PRIVATE_ROOT_ENV, Area
from equity_research.vendors.intrinio import cli
from equity_research.vendors.intrinio.client import ClientConfig
from support.synthetic_intrinio import (
    SYNTHETIC_KEY_VALUE,
    Reply,
    RoutingTransport,
    price_row,
    prices_page,
    private_layout,
)

PROBE_ARGS = ["prices.daily", "--param", "identifier=SYN", "--param", "start_date=2024-01-02"]


def _forbid_transport() -> object:
    raise AssertionError("a transport was created")


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """No transport, no key, and a private root that must never be created."""
    monkeypatch.setattr(cli, "make_transport", _forbid_transport)
    root = tmp_path / "never-created"
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(root))
    return root


@pytest.mark.parametrize(
    "argv",
    [
        ["list"],
        ["describe", "prices.daily"],
        ["plan", *PROBE_ARGS],
        ["run", *PROBE_ARGS],  # no --live: a dry run
    ],
)
def test_offline_commands_need_no_credentials_storage_or_network(
    argv: list[str], offline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert "INTRINIO_API_KEY" not in os.environ
    assert cli.main(argv) == 0
    output = capsys.readouterr().out
    assert not offline.exists()
    assert SYNTHETIC_KEY_VALUE not in output
    if argv[0] in ("plan", "run"):
        assert "nothing is sent" in output
        assert "https://api-v2.intrinio.com/securities/SYN/prices?" in output
    if argv[0] == "run":
        assert "not executed" in output


def test_help_has_no_side_effects(offline: Path, capsys: pytest.CaptureFixture[str]) -> None:
    for argv in (["--help"], ["run", "--help"]):
        with pytest.raises(SystemExit) as exit_info:
            cli.main(argv)
        assert exit_info.value.code == 0
    assert "--live" in capsys.readouterr().out
    assert not offline.exists()


def test_imports_and_help_perform_no_network_or_credential_access(tmp_path: Path) -> None:
    script = (
        "import sys\n"
        "def hook(event, args):\n"
        "    if event.startswith(('socket.', 'http.client.')):\n"
        "        raise RuntimeError('network event ' + event)\n"
        "sys.addaudithook(hook)\n"
        "import equity_research.vendors.intrinio as package\n"
        "from equity_research.vendors.intrinio import cli, client, transport, artifacts\n"
        "from equity_research.vendors.intrinio.probes import registry\n"
        "transport.UrllibTransport()\n"
        "assert cli.main(['list']) == 0\n"
        "assert cli.main(['plan', 'identity.reference', '--param', 'ticker=SYN']) == 0\n"
    )
    env = {k: v for k, v in os.environ.items() if k != "INTRINIO_API_KEY"}
    env[PRIVATE_ROOT_ENV] = str(tmp_path / "never-created")
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, env=env, check=False
    )
    assert result.returncode == 0, result.stderr
    assert not (tmp_path / "never-created").exists()


def test_live_requires_an_explicit_budget(
    offline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["run", *PROBE_ARGS, "--live"]) == 2
    assert cli.main(["run", *PROBE_ARGS, "--live", "--max-requests", "0"]) == 2
    assert cli.main(["run", *PROBE_ARGS, "--live", "--max-requests", "1000"]) == 2
    assert "--max-requests" in capsys.readouterr().err
    assert not offline.exists()


def test_credentials_cannot_be_passed_as_arguments(
    offline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = [
        "run",
        "prices.daily",
        "--param",
        "identifier=SYN",
        "--param",
        f"api_key={SYNTHETIC_KEY_VALUE}",
    ]
    assert cli.main(argv) == 2
    with pytest.raises(SystemExit):
        cli.main(["run", "prices.daily", "--api-key", SYNTHETIC_KEY_VALUE])
    captured = capsys.readouterr()
    assert SYNTHETIC_KEY_VALUE not in captured.out


def _git_repository(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


def test_live_with_unsafe_storage_fails_before_reading_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = _git_repository(tmp_path)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(cli, "make_transport", _forbid_transport)
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(repo / "private"))  # inside the repository
    monkeypatch.setenv("INTRINIO_API_KEY", SYNTHETIC_KEY_VALUE)
    assert cli.main(["run", *PROBE_ARGS, "--live", "--max-requests", "5"]) == 1
    assert "outside the Git repository" in capsys.readouterr().err
    assert not (repo / "private").exists()


def test_live_without_a_key_fails_without_creating_a_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = private_layout(tmp_path)
    monkeypatch.chdir(_git_repository(tmp_path))
    monkeypatch.setattr(cli, "make_transport", _forbid_transport)
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(layout.root))
    assert cli.main(["run", *PROBE_ARGS, "--live", "--max-requests", "5"]) == 1
    assert "INTRINIO_API_KEY" in capsys.readouterr().err
    assert list((layout.path(Area.RAW_RESPONSES)).iterdir()) == []


def _synthetic_vendor(path: str, query: dict[str, str]) -> Reply:
    if path == "/securities/SYN":
        return Reply(
            payload={"id": "sec_SYN1", "first_stock_price": "2024-01-02", "delisted": False}
        )
    if path == "/securities/SYN/prices":
        if "next_page" not in query:
            return Reply(
                payload=prices_page(
                    [price_row("2024-01-02", 101.25), price_row("2024-01-03", 102.5)], "T1"
                )
            )
        if query["next_page"] == "T1":
            return Reply(payload=prices_page([price_row("2024-01-04", 103.75)], None))
    if path == "/securities/SYN/prices/adjustments":
        return Reply(payload={"stock_price_adjustments": [], "next_page": None})
    return Reply(status=404, payload={})


def test_synthetic_live_run_stores_artifacts_and_reanalyses_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    layout = private_layout(tmp_path)
    monkeypatch.chdir(_git_repository(tmp_path))
    transport = RoutingTransport(_synthetic_vendor)
    monkeypatch.setattr(cli, "make_transport", lambda: transport)
    monkeypatch.setattr(cli, "ClientConfig", lambda: ClientConfig(min_interval_seconds=0))
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(layout.root))
    monkeypatch.setenv("INTRINIO_API_KEY", SYNTHETIC_KEY_VALUE)  # synthetic value only

    assert cli.main(["run", *PROBE_ARGS, "--live", "--max-requests", "10"]) == 0
    output = capsys.readouterr().out
    assert "probe prices.daily: INCONCLUSIVE" in output
    assert "retrieval prices: complete, pages=2" in output
    assert "requests used: 4 of 10" in output
    for vendor_value in ("101.25", "2024-01-03", "sec_SYN1"):
        assert vendor_value not in output  # terminal shows statuses and counts only
    assert all(r.credential is not None for r in transport.requests)
    assert [r.url.rsplit("/", 1)[-1] for r in transport.requests][1:3] == [
        "prices?frequency=daily&page_size=100&start_date=2024-01-02",
        "prices?frequency=daily&page_size=100&start_date=2024-01-02&next_page=T1",
    ]

    run_id = next(
        line.split(": ", 1)[1] for line in output.splitlines() if line.startswith("run id")
    )
    run = json.loads(
        (layout.path(Area.MANIFESTS) / "intrinio" / "runs" / f"{run_id}.json").read_text()
    )
    assert run["mode"] == "live"
    assert run["requests_used"] == 4
    prices_manifest = json.loads(
        (
            layout.path(Area.MANIFESTS)
            / "intrinio"
            / "retrievals"
            / f"{run['retrievals']['prices']}.json"
        ).read_text()
    )
    assert prices_manifest["completion"] == "complete"
    assert prices_manifest["page_count"] == 2
    report = json.loads((layout.path(Area.REPORTS) / "intrinio" / f"{run_id}.json").read_text())
    assert report["status"] == "INCONCLUSIVE"
    for file in layout.root.rglob("*"):
        if file.is_file():
            assert SYNTHETIC_KEY_VALUE.encode() not in file.read_bytes()

    sent = len(transport.requests)
    monkeypatch.delenv("INTRINIO_API_KEY")
    monkeypatch.setattr(cli, "make_transport", _forbid_transport)
    assert cli.main(["analyze", run_id]) == 0
    reanalysis = capsys.readouterr().out
    assert "probe prices.daily: INCONCLUSIVE" in reanalysis
    assert len(transport.requests) == sent  # offline analysis sent nothing
    reports = sorted((layout.path(Area.REPORTS) / "intrinio").iterdir())
    assert len(reports) == 2
