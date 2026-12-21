"""Private storage root: location validation, layout creation and permissions.

Temporary directories only. Nothing here touches the real default root.
"""

import os
import stat
import subprocess
from pathlib import Path

import pytest

from equity_research.private_data import storage
from equity_research.private_data.publication_guard import scan_text
from equity_research.private_data.storage import (
    PRIVATE_ROOT_ENV,
    Area,
    PrivateLayout,
    PrivateStorageError,
    check_layout,
    default_private_root,
    ensure_layout,
    resolve_private_root,
    validate_private_root,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "work" / "repo"
    path.mkdir(parents=True)
    return path


def _validate(root: Path, repo: Path, home: Path, **kwargs: bool) -> PrivateLayout:
    return validate_private_root(root, repository_root=repo, home=home, **kwargs)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_default_root_is_per_user_application_data(home: Path) -> None:
    assert default_private_root(home, "darwin") == (
        home / "Library" / "Application Support" / "equity-research" / "private"
    )
    assert default_private_root(home, "linux") == (
        home / ".local" / "share" / "equity-research" / "private"
    )


def test_default_root_is_accepted(repo: Path, home: Path) -> None:
    layout = resolve_private_root({}, repository_root=repo, home=home, platform="darwin")
    assert layout.root == default_private_root(home, "darwin").resolve()


def test_environment_override_is_used(tmp_path: Path, repo: Path, home: Path) -> None:
    chosen = tmp_path / "elsewhere" / "private"
    layout = resolve_private_root(
        {PRIVATE_ROOT_ENV: f"  {chosen}  "}, repository_root=repo, home=home
    )
    assert layout.root == chosen.resolve()


def test_blank_override_falls_back_to_default(repo: Path, home: Path) -> None:
    layout = resolve_private_root(
        {PRIVATE_ROOT_ENV: "   "}, repository_root=repo, home=home, platform="linux"
    )
    assert layout.root == default_private_root(home, "linux").resolve()


def test_root_outside_repository_is_accepted(tmp_path: Path, repo: Path, home: Path) -> None:
    root = tmp_path / "private-root"
    assert _validate(root, repo, home).root == root.resolve()


@pytest.mark.parametrize("relative", [".", "private", "docs/private", "a/b/../c"])
def test_root_inside_repository_is_rejected(repo: Path, home: Path, relative: str) -> None:
    with pytest.raises(PrivateStorageError, match="outside the Git repository"):
        _validate(repo / relative, repo, home)


def test_root_resolving_into_repository_through_symlink_is_rejected(
    tmp_path: Path, repo: Path, home: Path
) -> None:
    (repo / "inner").mkdir()
    link = tmp_path / "innocent-looking-link"
    link.symlink_to(repo / "inner", target_is_directory=True)
    with pytest.raises(PrivateStorageError, match="outside the Git repository"):
        _validate(link / "private", repo, home)


def test_repository_reached_through_symlink_is_rejected(
    tmp_path: Path, repo: Path, home: Path
) -> None:
    repo_link = tmp_path / "repo-link"
    repo_link.symlink_to(repo, target_is_directory=True)
    with pytest.raises(PrivateStorageError, match="outside the Git repository"):
        _validate(repo / "private", repo_link, home)


def test_symlink_inside_repository_pointing_outside_is_rejected(
    tmp_path: Path, repo: Path, home: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / "private").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PrivateStorageError, match="outside the Git repository"):
        _validate(repo / "private", repo, home)


def test_root_containing_repository_is_rejected(tmp_path: Path, repo: Path, home: Path) -> None:
    with pytest.raises(PrivateStorageError, match="must not contain the Git repository"):
        _validate(tmp_path / "work", repo, home)


def test_relative_root_is_rejected(repo: Path, home: Path) -> None:
    with pytest.raises(PrivateStorageError, match="absolute"):
        _validate(Path("relative/private"), repo, home)


def test_home_itself_is_rejected(repo: Path, home: Path) -> None:
    with pytest.raises(PrivateStorageError, match="dedicated directory"):
        _validate(home, repo, home)


@pytest.mark.parametrize(
    "parts",
    [
        ("Desktop", "private"),
        ("Documents", "equity-research"),
        ("documents", "case-folded"),
        ("Library", "Mobile Documents", "com~apple~CloudDocs", "private"),
        ("Library", "CloudStorage", "Dropbox", "private"),
        ("Dropbox", "private"),
        ("Dropbox (Personal)", "private"),
        ("OneDrive - Example Org", "private"),
        ("Google Drive", "private"),
    ],
)
def test_synchronized_locations_are_rejected_by_default(
    repo: Path, home: Path, parts: tuple[str, ...]
) -> None:
    root = home.joinpath(*parts)
    with pytest.raises(PrivateStorageError, match="synchronized"):
        _validate(root, repo, home)
    assert _validate(root, repo, home, allow_synchronized=True).root == root.resolve()


def test_symlink_into_synchronized_location_is_rejected(
    tmp_path: Path, repo: Path, home: Path
) -> None:
    documents = home / "Documents"
    documents.mkdir()
    link = tmp_path / "looks-local"
    link.symlink_to(documents, target_is_directory=True)
    with pytest.raises(PrivateStorageError, match="synchronized"):
        _validate(link / "private", repo, home)


def test_similar_but_unsynchronized_names_are_accepted(repo: Path, home: Path) -> None:
    for parts in [("DocumentsArchive", "p"), ("Library", "Application Support", "x", "p")]:
        root = home.joinpath(*parts)
        assert _validate(root, repo, home).root == root.resolve()


def test_ensure_layout_creates_owner_only_directories(tmp_path: Path, repo: Path) -> None:
    layout = _validate(tmp_path / "a" / "b" / "private", repo, tmp_path / "home")
    created = ensure_layout(layout)
    assert set(layout.all_paths()) <= set(created)
    assert {layout.path(area).name for area in Area} == {area.value for area in Area}
    for directory in (tmp_path / "a", tmp_path / "a" / "b", layout.root, *layout.all_paths()):
        assert directory.is_dir()
        assert _mode(directory) == 0o700
    assert check_layout(layout) == []


def test_ensure_layout_is_idempotent_and_preserves_contents(tmp_path: Path, repo: Path) -> None:
    layout = _validate(tmp_path / "private", repo, tmp_path / "home")
    ensure_layout(layout)
    marker = layout.path(Area.MANIFESTS) / "synthetic.txt"
    marker.write_text("synthetic")
    assert ensure_layout(layout) == []
    assert marker.read_text() == "synthetic"


def test_existing_permissive_directory_is_reported_not_changed(tmp_path: Path, repo: Path) -> None:
    layout = _validate(tmp_path / "private", repo, tmp_path / "home")
    ensure_layout(layout)
    reports = layout.path(Area.REPORTS)
    os.chmod(reports, 0o755)
    assert any("permissions" in problem for problem in check_layout(layout))
    with pytest.raises(PrivateStorageError, match="permissions"):
        ensure_layout(layout)
    assert _mode(reports) == 0o755


def test_symlinked_area_is_refused(tmp_path: Path, repo: Path) -> None:
    layout = _validate(tmp_path / "private", repo, tmp_path / "home")
    layout.root.mkdir(mode=0o700)
    os.chmod(layout.root, 0o700)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    layout.path(Area.RAW_RESPONSES).symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(PrivateStorageError, match="symlink"):
        ensure_layout(layout)


def test_missing_layout_is_reported(tmp_path: Path, repo: Path) -> None:
    layout = _validate(tmp_path / "private", repo, tmp_path / "home")
    assert len(check_layout(layout)) == 1 + len(Area)


def test_configuration_defaults_contain_no_credentials() -> None:
    assert scan_text("base.yaml", (REPO_ROOT / "configs/phase1/base.yaml").read_text()) == []
    assert "KEY" not in PRIVATE_ROOT_ENV
    assert "TOKEN" not in PRIVATE_ROOT_ENV


def test_command_line_check_and_init(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    root = tmp_path / "private"
    monkeypatch.chdir(repo)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(root))

    assert storage.main(["check"]) == 1
    assert storage.main(["init"]) == 0
    assert storage.main(["check"]) == 0
    output = capsys.readouterr().out
    assert f"private root: {root.resolve()}" in output
    assert "ok: private storage layout is valid" in output

    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(repo / "private"))
    assert storage.main(["check"]) == 1
    assert "outside the Git repository" in capsys.readouterr().err
    assert not (repo / "private").exists()


# --- Final 1D.1A verification: every managed entry, not only the root ----------------


def _prepared_root(tmp_path: Path, repo: Path, mode: int = 0o700) -> PrivateLayout:
    layout = _validate(tmp_path / "private", repo, tmp_path / "home")
    layout.root.mkdir()
    os.chmod(layout.root, mode)
    return layout


def _children(path: Path) -> list[str]:
    return sorted(child.name for child in path.iterdir())


def test_area_symlinked_into_repository_is_refused_before_anything_is_written(
    tmp_path: Path, repo: Path
) -> None:
    layout = _prepared_root(tmp_path, repo)
    layout.path(Area.RAW_RESPONSES).symlink_to(repo, target_is_directory=True)
    with pytest.raises(PrivateStorageError, match="symlink"):
        ensure_layout(layout)
    assert list(repo.iterdir()) == []
    assert _children(layout.root) == ["raw_responses"]
    assert any("symlink" in problem for problem in check_layout(layout))


def test_area_symlinked_into_synchronized_location_is_refused(
    tmp_path: Path, repo: Path, home: Path
) -> None:
    synced = home / "Documents" / "synthetic"
    synced.mkdir(parents=True)
    layout = _prepared_root(tmp_path, repo)
    layout.path(Area.LOGS).symlink_to(synced, target_is_directory=True)
    with pytest.raises(PrivateStorageError, match="symlink"):
        ensure_layout(layout)
    assert list(synced.iterdir()) == []
    assert _children(layout.root) == ["logs"]


def test_existing_insecure_area_fails_before_other_areas_are_created(
    tmp_path: Path, repo: Path
) -> None:
    layout = _prepared_root(tmp_path, repo)
    reports = layout.path(Area.REPORTS)
    reports.mkdir()
    os.chmod(reports, 0o755)
    with pytest.raises(PrivateStorageError, match="nothing was created"):
        ensure_layout(layout)
    assert _mode(reports) == 0o755
    assert _children(layout.root) == ["reports"]


def test_area_replaced_by_regular_file_is_refused_and_preserved(tmp_path: Path, repo: Path) -> None:
    layout = _prepared_root(tmp_path, repo)
    blocker = layout.path(Area.LICENSING)
    blocker.write_text("synthetic user file\n")
    with pytest.raises(PrivateStorageError, match="not a directory"):
        ensure_layout(layout)
    assert blocker.read_text() == "synthetic user file\n"
    assert _children(layout.root) == ["licensing"]


def test_permissive_existing_root_is_refused_without_creating_areas(
    tmp_path: Path, repo: Path
) -> None:
    layout = _prepared_root(tmp_path, repo, mode=0o755)
    with pytest.raises(PrivateStorageError, match="permissions"):
        ensure_layout(layout)
    assert _mode(layout.root) == 0o755
    assert _children(layout.root) == []


def test_repeated_command_line_init_is_idempotent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(tmp_path / "private"))
    assert storage.main(["init"]) == 0
    marker = tmp_path / "private" / Area.MANIFESTS.value / "synthetic.jsonl"
    marker.write_text("{}\n")
    capsys.readouterr()
    assert storage.main(["init"]) == 0
    output = capsys.readouterr().out
    assert "created:" not in output
    assert "ok: private storage layout is valid" in output
    assert marker.read_text() == "{}\n"


def test_command_line_init_reports_unsafe_area_and_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    root = tmp_path / "private"
    root.mkdir()
    os.chmod(root, 0o700)
    (root / Area.RAW_RESPONSES.value).symlink_to(repo, target_is_directory=True)
    monkeypatch.chdir(repo)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv(PRIVATE_ROOT_ENV, str(root))
    assert storage.main(["init"]) == 1
    assert "symlink" in capsys.readouterr().err
    assert _children(root) == ["raw_responses"]
    assert sorted(path.name for path in repo.iterdir()) == [".git"]
