"""Private storage root for licensed data, outside the Git repository.

The root is configurable (``EQUITY_RESEARCH_PRIVATE_ROOT``) and defaults to a
per-user application-data directory that is not a cloud-synchronized folder. Validation
rejects roots that are relative, inside the repository (textually or after resolving
symlinks), that contain the repository, or that lie under well-known synchronized
locations (Desktop, Documents, iCloud Drive, ``~/Library/CloudStorage`` and common
sync-client folders) unless the caller explicitly opts in.

Keeping licensed data outside the repository reduces accidental publication,
uncontrolled copying and retention problems. It does not stop an authorized tool,
including an AI assistant with file access, from reading the directory.

Usage::

    uv run python -m equity_research.private_data.storage check
    uv run python -m equity_research.private_data.storage init
"""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

PRIVATE_ROOT_ENV = "EQUITY_RESEARCH_PRIVATE_ROOT"
"""Environment variable that overrides the default private root."""

APP_DIR_NAME = "equity-research"


class PrivateStorageError(ValueError):
    """The private storage root or its layout is unsafe or invalid."""


class Area(StrEnum):
    """Purpose-specific subdirectories of the private root.

    Each value is the subdirectory name. Separating purposes makes it possible to apply
    different retention rules (see ``docs/private_data_management.md``).
    """

    RAW_RESPONSES = "raw_responses"  # original vendor API responses, write-once
    BULK_DOWNLOADS = "bulk_downloads"  # vendor bulk files as downloaded
    NORMALIZED = "normalized"  # normalized datasets that contain licensed values
    REPORTS = "reports"  # private validation reports
    MANIFESTS = "manifests"  # retrieval manifests (no credentials)
    TMP = "tmp"  # temporary processing files
    LOGS = "logs"  # private run logs (may contain licensed values)
    DERIVED = "derived"  # derived artifacts awaiting retention classification
    LICENSING = "licensing"  # vendor licensing evidence and correspondence


_SYNCHRONIZED_HOME_DIRS: tuple[tuple[str, ...], ...] = (
    ("Desktop",),  # may be synchronized by iCloud "Desktop & Documents"
    ("Documents",),
    ("Library", "Mobile Documents"),  # iCloud Drive
    ("Library", "CloudStorage"),  # File Provider sync clients (Dropbox, OneDrive, ...)
)
# Top-level home folders created by sync clients, e.g. "Dropbox (Personal)", "OneDrive - Org".
_SYNC_CLIENT_PREFIXES: tuple[str, ...] = (
    "iCloud Drive",
    "Dropbox",
    "Google Drive",
    "OneDrive",
    "Box",
)


@dataclass(frozen=True, slots=True)
class PrivateLayout:
    """A validated private root and its purpose-specific subdirectories."""

    root: Path

    def path(self, area: Area) -> Path:
        return self.root / area.value

    def all_paths(self) -> tuple[Path, ...]:
        return tuple(self.path(area) for area in Area)


def default_private_root(home: Path, platform: str = sys.platform) -> Path:
    """The proposed default root. A default only, never a requirement."""
    if platform == "darwin":
        return home / "Library" / "Application Support" / APP_DIR_NAME / "private"
    return home / ".local" / "share" / APP_DIR_NAME / "private"


def find_repository_root(start: Path) -> Path:
    """The top level of the Git work tree containing ``start``."""
    result = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=start,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise PrivateStorageError(f"not inside a Git work tree: {start}")
    return Path(result.stdout.strip())


def _is_within(path: Path, ancestor: Path) -> bool:
    return path == ancestor or ancestor in path.parents


def _synchronized_location(candidates: Sequence[Path], home: Path) -> Path | None:
    for candidate in candidates:
        for home_variant in {Path(os.path.abspath(home)), home.resolve()}:
            if not _is_within(candidate, home_variant) or candidate == home_variant:
                continue
            # macOS volumes are usually case-insensitive, so compare case-folded names.
            parts = tuple(part.casefold() for part in candidate.relative_to(home_variant).parts)
            for synced in _SYNCHRONIZED_HOME_DIRS:
                if parts[: len(synced)] == tuple(part.casefold() for part in synced):
                    return home_variant.joinpath(*synced)
            if parts[0].startswith(tuple(p.casefold() for p in _SYNC_CLIENT_PREFIXES)):
                return home_variant / parts[0]
    return None


def validate_private_root(
    root: Path,
    *,
    repository_root: Path,
    home: Path,
    allow_synchronized: bool = False,
) -> PrivateLayout:
    """Validate a proposed private root without creating anything.

    Both the textual (absolute, normalized) path and the symlink-resolved path are
    checked, so a path that resolves into the repository through a symlink is rejected,
    and so is a symlink inside the repository that points elsewhere.
    """
    if not root.is_absolute():
        raise PrivateStorageError(f"private root must be an absolute path: {root}")
    textual = Path(os.path.abspath(root))
    resolved = root.resolve()
    repo_textual = Path(os.path.abspath(repository_root))
    repo_resolved = repository_root.resolve()

    for candidate in (textual, resolved):
        for repo in (repo_textual, repo_resolved):
            if _is_within(candidate, repo):
                raise PrivateStorageError(
                    f"private root must be outside the Git repository ({repo}): {root}"
                )
            if _is_within(repo, candidate):
                raise PrivateStorageError(
                    f"private root must not contain the Git repository ({repo}): {root}"
                )
    for candidate in (textual, resolved):
        if candidate in {Path(os.path.abspath(home)), home.resolve(), Path(candidate.anchor)}:
            raise PrivateStorageError(f"private root must be a dedicated directory: {root}")

    if not allow_synchronized:
        synced = _synchronized_location((textual, resolved), home)
        if synced is not None:
            raise PrivateStorageError(
                f"private root is inside a synchronized or cloud-backed location ({synced}). "
                "Choose another root, or opt in explicitly if this is intended."
            )
    return PrivateLayout(root=resolved)


def resolve_private_root(
    env: Mapping[str, str],
    *,
    repository_root: Path,
    home: Path,
    platform: str = sys.platform,
    allow_synchronized: bool = False,
) -> PrivateLayout:
    """The configured root (environment override, else the default), validated."""
    configured = env.get(PRIVATE_ROOT_ENV, "").strip()
    root = Path(configured).expanduser() if configured else default_private_root(home, platform)
    return validate_private_root(
        root,
        repository_root=repository_root,
        home=home,
        allow_synchronized=allow_synchronized,
    )


def _owner_only(path: Path) -> bool:
    if os.name != "posix":
        return True  # POSIX permission bits are not meaningful here
    return stat.S_IMODE(path.stat().st_mode) & 0o077 == 0


def _directory_problem(directory: Path) -> str | None:
    if directory.is_symlink():
        return f"is a symlink (not allowed): {directory}"
    if not directory.exists():
        return f"missing: {directory}"
    if not directory.is_dir():
        return f"not a directory: {directory}"
    if not _owner_only(directory):
        return f"group/other permissions present (expected 0700): {directory}"
    return None


def check_layout(layout: PrivateLayout) -> list[str]:
    """Problems with an existing layout. An empty list means it is usable as-is."""
    directories = (layout.root, *layout.all_paths())
    return [problem for d in directories if (problem := _directory_problem(d)) is not None]


def ensure_layout(layout: PrivateLayout) -> list[Path]:
    """Create missing directories with mode 0700. Idempotent.

    Existing directories are never re-permissioned or deleted. If any existing managed
    entry is unsafe (a symlink, not a directory, or group/other-accessible), this
    raises before creating anything, instead of fixing it silently. Returns the
    directories it created.
    """
    unsafe = [
        problem
        for directory in (layout.root, *layout.all_paths())
        if (directory.exists() or directory.is_symlink())
        and (problem := _directory_problem(directory)) is not None
    ]
    if unsafe:
        raise PrivateStorageError(
            "unsafe private storage layout; nothing was created:\n  " + "\n  ".join(unsafe)
        )
    created: list[Path] = []
    missing_ancestors: list[Path] = []
    for ancestor in layout.root.parents:
        if ancestor.exists():
            break
        missing_ancestors.append(ancestor)
    for directory in (*reversed(missing_ancestors), layout.root, *layout.all_paths()):
        if directory.is_symlink():
            raise PrivateStorageError(f"refusing to use a symlinked directory: {directory}")
        if not directory.exists():
            directory.mkdir(mode=0o700)
            os.chmod(directory, 0o700)  # mkdir's mode is filtered by the umask
            created.append(directory)
    problems = check_layout(layout)
    if problems:
        raise PrivateStorageError("unsafe private storage layout:\n  " + "\n  ".join(problems))
    return created


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m equity_research.private_data.storage",
        description="Validate or create the private storage root (prints paths only).",
    )
    parser.add_argument("command", choices=("check", "init"))
    parser.add_argument(
        "--allow-synchronized",
        action="store_true",
        help="permit a root inside a synchronized or cloud-backed location",
    )
    args = parser.parse_args(argv)
    try:
        layout = resolve_private_root(
            os.environ,
            repository_root=find_repository_root(Path.cwd()),
            home=Path.home(),
            allow_synchronized=bool(args.allow_synchronized),
        )
        print(f"private root: {layout.root}")
        if args.command == "init":
            for path in ensure_layout(layout):
                print(f"created: {path}")
        problems = check_layout(layout)
    except PrivateStorageError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for problem in problems:
        print(f"problem: {problem}")
    if not problems:
        print("ok: private storage layout is valid")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
