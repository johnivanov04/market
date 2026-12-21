"""Private storage and provenance: exact bytes, hashes, write-once paths, unsafe destinations.

Temporary private roots and synthetic payloads only.
"""

import hashlib
import json
import os
from pathlib import Path

import pytest

from equity_research.private_data.storage import Area, PrivateLayout
from equity_research.vendors.intrinio.artifacts import (
    AVAILABILITY_NOTE,
    ArtifactError,
    ArtifactStore,
)
from equity_research.vendors.intrinio.endpoints import endpoint
from equity_research.vendors.intrinio.pagination import Completion, Retrieval, retrieve
from support.synthetic_intrinio import (
    SYNTHETIC_KEY_VALUE,
    Reply,
    ScriptedTransport,
    make_client,
    price_row,
    prices_page,
    private_layout,
)

PRICES = endpoint("security_prices")
VERSION = "equity-research test"


@pytest.fixture
def layout(tmp_path: Path) -> PrivateLayout:
    return private_layout(tmp_path)


def _retrieval(replies: list[Reply]) -> Retrieval:
    return retrieve(
        make_client(ScriptedTransport(replies)), PRICES, "SYN", {"frequency": "daily"}, max_pages=5
    )


def _two_pages() -> list[Reply]:
    return [
        Reply(raw=b'{"stock_prices": [{"date": "2024-01-02", "close": 10.10}], "next_page": "T1"}'),
        Reply(payload=prices_page([price_row("2024-01-03", 11)], None)),
    ]


def test_exact_bytes_hashes_and_manifest_are_stored(layout: PrivateLayout) -> None:
    retrieval = _retrieval(_two_pages())
    store = ArtifactStore(layout)
    manifest_path = store.save_retrieval(retrieval, retrieval_id="r-0001", client_version=VERSION)
    manifest = json.loads(manifest_path.read_text())
    raw_dir = layout.path(Area.RAW_RESPONSES) / "intrinio" / "r-0001"
    for index, page in enumerate(retrieval.pages, start=1):
        stored = (raw_dir / f"page-{index:04d}.json").read_bytes()
        assert stored == page.body  # exact bytes, including "10.10"
        entry = manifest["pages"][index - 1]
        assert entry["sha256"] == hashlib.sha256(stored).hexdigest()
        assert entry["bytes"] == len(stored)
    assert manifest["completion"] == "complete"
    assert manifest["page_count"] == 2
    assert manifest["endpoint"] == "security_prices"
    assert manifest["identifier"] == "SYN"
    assert manifest["query"] == {"frequency": "daily"}
    assert manifest["client_version"] == VERSION
    assert manifest["note"] == AVAILABILITY_NOTE
    assert manifest["started_at"] < manifest["completed_at"]
    for path in (manifest_path, *raw_dir.iterdir()):
        assert os.stat(path).st_mode & 0o077 == 0


def test_manifest_contains_no_credential_material(layout: PrivateLayout) -> None:
    store = ArtifactStore(layout)
    path = store.save_retrieval(
        _retrieval(_two_pages()), retrieval_id="r-0002", client_version=VERSION
    )
    text = path.read_text()
    assert SYNTHETIC_KEY_VALUE not in text
    assert "Bearer" not in text
    assert "api_key" not in text
    for file in layout.root.rglob("*"):
        if file.is_file():
            assert SYNTHETIC_KEY_VALUE.encode() not in file.read_bytes()


def test_reload_verifies_hashes_and_decodes_exactly(layout: PrivateLayout) -> None:
    store = ArtifactStore(layout)
    store.save_retrieval(_retrieval(_two_pages()), retrieval_id="r-0003", client_version=VERSION)
    saved = store.load_retrieval("r-0003")
    assert saved.is_complete
    assert len(saved.payloads) == 2
    assert str(saved.records()[0]["close"]) == "10.10"  # type: ignore[index]

    page = layout.path(Area.RAW_RESPONSES) / "intrinio" / "r-0003" / "page-0001.json"
    page.chmod(0o600)
    page.write_bytes(page.read_bytes().replace(b"10.10", b"99.99"))
    with pytest.raises(ArtifactError, match="hash"):
        store.load_retrieval("r-0003")


def test_artifacts_are_never_overwritten(layout: PrivateLayout) -> None:
    store = ArtifactStore(layout)
    store.save_retrieval(_retrieval(_two_pages()), retrieval_id="r-0004", client_version=VERSION)
    before = sorted(p.read_bytes() for p in layout.root.rglob("*") if p.is_file())
    with pytest.raises(ArtifactError, match="already used"):
        store.save_retrieval(
            _retrieval(_two_pages()), retrieval_id="r-0004", client_version=VERSION
        )
    after = sorted(p.read_bytes() for p in layout.root.rglob("*") if p.is_file())
    assert before == after


def test_atomic_publication_refuses_existing_target_and_leaves_no_temporary(
    layout: PrivateLayout,
) -> None:
    store = ArtifactStore(layout)
    directory = store._directory(Area.REPORTS, create=True)  # pyright: ignore[reportPrivateUsage]
    store._write_new(directory, "x.json", b"first")  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ArtifactError, match="overwrite"):
        store._write_new(directory, "x.json", b"second")  # pyright: ignore[reportPrivateUsage]
    assert (directory / "x.json").read_bytes() == b"first"
    assert [p.name for p in directory.iterdir()] == ["x.json"]


def test_unique_ids_differ(layout: PrivateLayout) -> None:
    from datetime import UTC, datetime

    moment = datetime(2026, 12, 7, tzinfo=UTC)
    ids = {ArtifactStore.new_id("prices-daily", moment) for _ in range(50)}
    assert len(ids) == 50


@pytest.mark.parametrize("name", ["../escape", "a/b", "..", ".hidden", "", "x" * 200, "a b"])
def test_unsafe_names_are_rejected(layout: PrivateLayout, name: str) -> None:
    with pytest.raises(ArtifactError, match="unsafe"):
        ArtifactStore(layout).save_retrieval(
            _retrieval(_two_pages()), retrieval_id=name, client_version=VERSION
        )


def test_symlinked_vendor_directory_into_repository_is_refused(
    layout: PrivateLayout, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    (layout.path(Area.RAW_RESPONSES) / "intrinio").symlink_to(repo, target_is_directory=True)
    with pytest.raises(ArtifactError, match="not a real directory"):
        ArtifactStore(layout).save_retrieval(
            _retrieval(_two_pages()), retrieval_id="r-0005", client_version=VERSION
        )
    assert list(repo.iterdir()) == []


def test_layout_is_revalidated_at_point_of_use(layout: PrivateLayout) -> None:
    store = ArtifactStore(layout)
    os.chmod(layout.path(Area.MANIFESTS), 0o755)  # becomes unsafe after setup
    with pytest.raises(ArtifactError, match="not safe"):
        store.save_retrieval(
            _retrieval(_two_pages()), retrieval_id="r-0006", client_version=VERSION
        )
    assert not (layout.path(Area.RAW_RESPONSES) / "intrinio" / "r-0006").exists()


def test_incomplete_retrieval_manifest_keeps_status_and_failure_bytes(
    layout: PrivateLayout,
) -> None:
    retrieval = _retrieval(
        [
            Reply(payload=prices_page([price_row("2024-01-02", 10)], "T1")),
            Reply(status=403, raw=b'{"message": "synthetic denial"}'),
        ]
    )
    assert retrieval.completion is Completion.FAILED
    store = ArtifactStore(layout)
    manifest = json.loads(
        store.save_retrieval(retrieval, retrieval_id="r-0007", client_version=VERSION).read_text()
    )
    assert manifest["completion"] == "failed"
    assert manifest["failure"] == "authorization"
    assert manifest["page_count"] == 1
    failure = manifest["failure_response"]
    assert failure["status"] == 403
    stored = (
        layout.path(Area.RAW_RESPONSES) / "intrinio" / "r-0007" / "failure-response.bin"
    ).read_bytes()
    assert stored == b'{"message": "synthetic denial"}'
    assert failure["sha256"] == hashlib.sha256(stored).hexdigest()
    saved = store.load_retrieval("r-0007")
    assert not saved.is_complete
    with pytest.raises(Exception, match="failed"):
        saved.records()


def test_missing_or_symlinked_page_is_refused_on_load(
    layout: PrivateLayout, tmp_path: Path
) -> None:
    store = ArtifactStore(layout)
    store.save_retrieval(_retrieval(_two_pages()), retrieval_id="r-0008", client_version=VERSION)
    page = layout.path(Area.RAW_RESPONSES) / "intrinio" / "r-0008" / "page-0002.json"
    page.unlink()
    outside = tmp_path / "outside.json"
    outside.write_bytes(b"{}")
    page.symlink_to(outside)
    with pytest.raises(ArtifactError):
        store.load_retrieval("r-0008")
