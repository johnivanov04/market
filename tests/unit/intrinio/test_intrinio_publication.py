"""The Phase 1D.1B public files pass the publication guard's path and secret rules."""

from pathlib import Path

import pytest

from equity_research.private_data.publication_guard import check_path, scan_text

ROOT = Path(__file__).resolve().parents[3]
PUBLIC_FILES = sorted(
    [
        *(ROOT / "src/equity_research/vendors").rglob("*.py"),
        *(ROOT / "tests/unit/intrinio").glob("*.py"),
        ROOT / "tests/support/synthetic_intrinio.py",
        ROOT / "docs/data_probe_infrastructure.md",
    ]
)


@pytest.mark.parametrize("path", PUBLIC_FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_public_file_passes_path_and_secret_rules(path: Path) -> None:
    relative = path.relative_to(ROOT).as_posix()
    assert check_path(relative) == []
    assert scan_text(relative, path.read_text()) == []
