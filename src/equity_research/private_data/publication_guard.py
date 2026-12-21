"""Pre-commit publication guard: inspect *staged* content before it can be committed.

The guard reads blobs from the Git index (never the working tree), so unstaged edits
neither trigger nor hide a finding. It blocks a commit when a staged file:

* is a private document path (``docs/vendor_*``, ``docs/*_probe_plan.md``), or matches
  any ignore rule (``.gitignore``, ``.git/info/exclude``, global excludes), which means
  it was force-added;
* looks like a credential file (``.env``, ``*.pem``, ``*.key``, SSH keys, ...);
* is a raw or private data artifact (a ``data/`` path component, or a columnar,
  database, pickle or archive extension);
* is larger than the size limit (default 1 MiB);
* contains a recognizable secret (private-key block, common cloud/API token formats,
  or a long quoted value assigned to a key/secret/token/password name).

Findings name the file, line and rule. A matched secret value is never printed.

Hooks and ignore rules guard against ordinary mistakes. They are not security
boundaries: ``git commit --no-verify`` skips the hook, and a hook is per-clone.

Usage::

    uv run python -m equity_research.private_data.publication_guard install
    uv run python -m equity_research.private_data.publication_guard status
    uv run python -m equity_research.private_data.publication_guard check-staged
    uv run python -m equity_research.private_data.publication_guard exclude PATH...
"""

from __future__ import annotations

import fnmatch
import os
import re
import shlex
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Final

DEFAULT_MAX_BYTES: Final = 1024 * 1024

HOOK_MARKER: Final = "# equity-research publication guard (managed hook)"

PRIVATE_PATH_PATTERNS: Final = ("docs/vendor_*", "docs/*_probe_plan.md")
"""Repository-relative glob patterns for private documents (``*`` also matches ``/``)."""

CREDENTIAL_NAME_PATTERNS: Final = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.keychain",
    "*.keychain-db",
    "id_rsa",
    "id_rsa.*",
    "id_dsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".netrc",
    "_netrc",
    ".pgpass",
    "credentials*",
)
CREDENTIAL_DIRECTORY_NAMES: Final = frozenset({"secrets"})

DATA_DIRECTORY_NAMES: Final = frozenset({"data", "raw_responses", "bulk_downloads"})
DATA_SUFFIXES: Final = frozenset(
    {
        ".parquet",
        ".feather",
        ".arrow",
        ".duckdb",
        ".sqlite",
        ".sqlite3",
        ".db",
        ".h5",
        ".hdf5",
        ".pkl",
        ".pickle",
        ".npy",
        ".npz",
        ".zip",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".zst",
        ".7z",
        ".tar",
        ".rar",
    }
)


class Rule(StrEnum):
    PRIVATE_PATH = "private-path"
    IGNORED_PATH = "ignored-path"
    CREDENTIAL_FILE = "credential-file"
    DATA_ARTIFACT = "data-artifact"
    LARGE_FILE = "large-file"
    SECRET = "secret-pattern"


@dataclass(frozen=True, slots=True)
class Finding:
    path: str
    rule: Rule
    detail: str
    line: int | None = None

    def render(self) -> str:
        location = self.path if self.line is None else f"{self.path}:{self.line}"
        return f"{location}: [{self.rule}] {self.detail}"


class GitError(RuntimeError):
    """A Git command failed. The guard fails closed on this."""


class HookInstallError(RuntimeError):
    """The hook cannot be installed without overwriting user configuration."""


# --- Secret detection -------------------------------------------------------------

_PLACEHOLDER_WORDS: Final = (
    "example",
    "placeholder",
    "your",
    "redacted",
    "changeme",
    "dummy",
    "xxxx",
    "<",
    "${",
    "{{",
)

_SECRET_PATTERNS: Final[tuple[tuple[str, re.Pattern[str], bool], ...]] = (
    # (description, pattern, whether group 1 must look like a real secret)
    (
        "private key block",
        re.compile(r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY(?: BLOCK)?-----"),
        False,
    ),
    ("AWS access key id", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), False),
    (
        "GitHub token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})"),
        False,
    ),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}"), False),
    ("OpenAI-style API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_\-]{32,}"), False),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), False),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), False),
    (
        "credential in URL query",
        re.compile(
            r"[?&](?:api[_-]?key|apikey|access_token|token|secret)=([^&\s\"'#<>]{16,})",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        "quoted value assigned to a credential name",
        re.compile(
            r"(?:api[_-]?key|apikey|secret|token|passw(?:or)?d|access[_-]?key)[A-Za-z0-9_]*"
            r"[\"']?\s*[:=]\s*[\"']([^\"'\s]{20,})[\"']",
            re.IGNORECASE,
        ),
        True,
    ),
    (
        "unquoted environment assignment to a credential name",
        re.compile(
            r"^\s*(?:export\s+)?[A-Z0-9_]*(?:API_KEY|APIKEY|SECRET|TOKEN|PASSWORD)[A-Z0-9_]*"
            r"\s*=\s*([^\s\"'#]{20,})\s*$",
            re.MULTILINE,
        ),
        True,
    ),
)


def _looks_like_secret(value: str) -> bool:
    lowered = value.casefold()
    if any(word in lowered for word in _PLACEHOLDER_WORDS):
        return False
    if len(set(value)) < 6:
        return False
    return any(c.isdigit() for c in value) and any(c.isalpha() for c in value)


def scan_text(path: str, text: str) -> list[Finding]:
    """Secret-pattern findings for one file. Values are never included."""
    findings: list[Finding] = []
    for description, pattern, check_value in _SECRET_PATTERNS:
        for match in pattern.finditer(text):
            if check_value and not _looks_like_secret(match.group(1)):
                continue
            line = text.count("\n", 0, match.start()) + 1
            findings.append(Finding(path, Rule.SECRET, f"possible {description}", line))
    return sorted(findings, key=lambda f: (f.line or 0, f.detail))


# --- Path rules -------------------------------------------------------------------


def check_path(path: str) -> list[Finding]:
    """Findings that depend only on the repository-relative path."""
    findings: list[Finding] = []
    pure = PurePosixPath(path)
    if any(fnmatch.fnmatchcase(path, pattern) for pattern in PRIVATE_PATH_PATTERNS):
        findings.append(Finding(path, Rule.PRIVATE_PATH, "private document path"))
    if any(fnmatch.fnmatchcase(pure.name, p) for p in CREDENTIAL_NAME_PATTERNS) or (
        CREDENTIAL_DIRECTORY_NAMES & set(pure.parts[:-1])
    ):
        findings.append(Finding(path, Rule.CREDENTIAL_FILE, "credential file path"))
    if DATA_DIRECTORY_NAMES & set(pure.parts[:-1]) or pure.suffix.casefold() in DATA_SUFFIXES:
        findings.append(Finding(path, Rule.DATA_ARTIFACT, "raw/private data artifact path"))
    return findings


# --- Git plumbing -----------------------------------------------------------------


def _git(repo: Path, *args: str, stdin: bytes | None = None, ok: Iterable[int] = (0,)) -> bytes:
    result = subprocess.run(["git", *args], cwd=repo, input=stdin, capture_output=True, check=False)
    if result.returncode not in set(ok):
        message = result.stderr.decode(errors="replace").strip()
        raise GitError(f"git {args[0]} failed ({result.returncode}): {message}")
    return result.stdout


@dataclass(frozen=True, slots=True)
class StagedFile:
    path: str
    mode: str
    blob: str


def staged_files(repo: Path) -> list[StagedFile]:
    """Added, copied, modified or type-changed paths in the index (deletions excluded)."""
    raw = _git(
        repo,
        "diff",
        "--cached",
        "--raw",
        "-z",
        "--no-renames",
        "--no-abbrev",
        "--diff-filter=ACMT",
    )
    fields = raw.decode("utf-8", errors="surrogateescape").split("\0")
    staged: list[StagedFile] = []
    for header, path in zip(fields[0::2], fields[1::2], strict=False):
        if not header.startswith(":"):
            continue
        _, new_mode, _, new_blob, _ = header[1:].split(" ")
        staged.append(StagedFile(path=path, mode=new_mode, blob=new_blob))
    return staged


def _ignored(repo: Path, paths: Sequence[str]) -> set[str]:
    if not paths:
        return set()
    stdin = "\0".join(paths).encode("utf-8", errors="surrogateescape") + b"\0"
    out = _git(repo, "check-ignore", "--no-index", "-z", "--stdin", stdin=stdin, ok=(0, 1))
    return {p for p in out.decode("utf-8", errors="surrogateescape").split("\0") if p}


def _read_blobs(repo: Path, blobs: Sequence[str]) -> dict[str, bytes]:
    if not blobs:
        return {}
    out = _git(repo, "cat-file", "--batch", stdin=("\n".join(blobs) + "\n").encode())
    contents: dict[str, bytes] = {}
    position = 0
    for blob in blobs:
        header_end = out.index(b"\n", position)
        sha, kind, size_text = out[position:header_end].decode().split(" ")
        if sha != blob or kind != "blob":
            raise GitError(f"unexpected object in index: {sha} {kind}")
        start = header_end + 1
        contents[blob] = out[start : start + int(size_text)]
        position = start + int(size_text) + 1
    return contents


def check_staged(repo: Path, *, max_bytes: int = DEFAULT_MAX_BYTES) -> list[Finding]:
    """All findings for the content currently staged in ``repo``'s index."""
    staged = staged_files(repo)
    findings: list[Finding] = []
    ignored = _ignored(repo, [entry.path for entry in staged])
    regular = [entry for entry in staged if entry.mode.startswith("100")]
    contents = _read_blobs(repo, sorted({entry.blob for entry in regular}))
    for entry in staged:
        findings.extend(check_path(entry.path))
        if entry.path in ignored:
            findings.append(
                Finding(entry.path, Rule.IGNORED_PATH, "matches an ignore rule (force-added?)")
            )
    for entry in regular:
        data = contents[entry.blob]
        if len(data) > max_bytes:
            findings.append(
                Finding(entry.path, Rule.LARGE_FILE, f"{len(data)} bytes > limit {max_bytes}")
            )
        if b"\0" in data[:8192]:
            continue  # binary: path and size rules only
        findings.extend(scan_text(entry.path, data.decode("utf-8", errors="replace")))
    return findings


# --- Installation -----------------------------------------------------------------


def _git_path(repo: Path, name: str) -> Path:
    path = Path(_git(repo, "rev-parse", "--git-path", name).decode().strip())
    return path if path.is_absolute() else repo / path


def hook_script(python: str) -> str:
    return (
        "#!/bin/sh\n"
        f"{HOOK_MARKER}\n"
        "# Installed by: python -m equity_research.private_data.publication_guard install\n"
        "# Blocks commits that stage private paths, credentials, data artifacts or secrets.\n"
        "# Re-run the install command if the project virtual environment moves.\n"
        f"exec {shlex.quote(python)} -m equity_research.private_data.publication_guard"
        " check-staged\n"
    )


def install_hook(repo: Path, python: str = sys.executable) -> str:
    """Install the pre-commit hook. Returns ``installed``, ``updated`` or ``unchanged``.

    Never overwrites a hook it did not write, and refuses when ``core.hooksPath`` is
    configured (custom hook management) rather than changing that configuration.
    """
    hooks_path = _git(repo, "config", "--get", "core.hooksPath", ok=(0, 1)).decode().strip()
    command = (
        f"{shlex.quote(python)} -m equity_research.private_data.publication_guard check-staged"
    )
    if hooks_path:
        raise HookInstallError(
            f"core.hooksPath is configured ({hooks_path}); not changing custom hook setup. "
            f"Add this line to your pre-commit hook instead:\n  {command}"
        )
    hook = _git_path(repo, "hooks/pre-commit")
    script = hook_script(python)
    if hook.is_symlink() or (hook.exists() and HOOK_MARKER not in hook.read_text(errors="replace")):
        raise HookInstallError(
            f"an existing pre-commit hook was not written by this tool: {hook}. "
            f"It was left unchanged. Add this line to it instead:\n  {command}"
        )
    if hook.exists() and hook.read_text() == script and os.access(hook, os.X_OK):
        return "unchanged"
    status = "updated" if hook.exists() else "installed"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(script)
    hook.chmod(0o755)
    return status


HOOK_INSTALLED: Final = "installed"


def hook_status(repo: Path, python: str = sys.executable) -> str:
    """``HOOK_INSTALLED`` only when Git will run this tool's current hook with ``python``.

    Every other result names the problem: missing, a foreign hook, not executable,
    stale (written for another interpreter or an older hook version) or bypassed by a
    custom ``core.hooksPath``.
    """
    hooks_path = _git(repo, "config", "--get", "core.hooksPath", ok=(0, 1)).decode().strip()
    if hooks_path:
        return (
            f"not managed: core.hooksPath is configured ({hooks_path}); "
            "this tool cannot confirm the guard runs"
        )
    hook = _git_path(repo, "hooks/pre-commit")
    if not hook.exists() and not hook.is_symlink():
        return "not installed"
    if hook.is_symlink() or HOOK_MARKER not in hook.read_text(errors="replace"):
        return "a different pre-commit hook is installed (guard not managed here)"
    if not os.access(hook, os.X_OK):
        return "installed but not executable; re-run install"
    if hook.read_text() != hook_script(python):
        return "stale (written for another interpreter or hook version); re-run install"
    return HOOK_INSTALLED


def ensure_local_excludes(repo: Path, patterns: Sequence[str]) -> list[str]:
    """Append missing patterns to the clone's ``info/exclude``. Idempotent.

    Existing lines are never modified or removed. Returns the patterns added.
    """
    exclude = _git_path(repo, "info/exclude")
    existing = exclude.read_text().splitlines() if exclude.exists() else []
    present = {line.strip() for line in existing}
    missing = [p for p in dict.fromkeys(patterns) if p.strip() and p.strip() not in present]
    if missing:
        exclude.parent.mkdir(parents=True, exist_ok=True)
        lines = list(existing)
        header = "# Private, never-published paths (equity-research publication guard)"
        if header not in present:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(header)
        lines.extend(missing)
        exclude.write_text("\n".join(lines) + "\n")
    return missing


# --- Command line -----------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m equity_research.private_data.publication_guard"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check-staged", help="inspect staged content (used by the hook)")
    check.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    sub.add_parser("install", help="install the pre-commit hook (never overwrites others)")
    sub.add_parser("status", help="report whether the hook is installed")
    exclude = sub.add_parser("exclude", help="add paths to this clone's .git/info/exclude")
    exclude.add_argument("patterns", nargs="+")
    args = parser.parse_args(argv)
    repo = Path.cwd()

    try:
        if args.command == "check-staged":
            findings = check_staged(repo, max_bytes=int(args.max_bytes))
            if findings:
                print("publication guard: commit blocked.", file=sys.stderr)
                for finding in findings:
                    print(f"  {finding.render()}", file=sys.stderr)
                print(
                    "Unstage these paths (git restore --staged <path>) or remove the secret. "
                    "Secret values are not shown.",
                    file=sys.stderr,
                )
                return 1
            return 0
        if args.command == "install":
            print(f"pre-commit hook: {install_hook(repo)}")
            return 0
        if args.command == "status":
            status = hook_status(repo)
            print(f"pre-commit hook: {status}")
            return 0 if status == HOOK_INSTALLED else 1
        added = ensure_local_excludes(repo, list(args.patterns))
        print(f"added to info/exclude: {len(added)}" + "".join(f"\n  {p}" for p in added))
        return 0
    except (GitError, HookInstallError, OSError) as error:
        print(f"publication guard error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
