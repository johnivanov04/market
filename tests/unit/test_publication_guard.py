"""Publication guard: staged-content checks, hook installation and local exclusions.

Every test runs in a synthetic temporary Git repository with the user's global and
system Git configuration disabled. Secret-shaped strings are assembled at runtime, so
this file itself contains no literal that the guard would flag.
"""

import subprocess
import sys
from pathlib import Path

import pytest

from equity_research.private_data import publication_guard as guard
from equity_research.private_data.publication_guard import (
    HOOK_MARKER,
    Finding,
    HookInstallError,
    Rule,
    check_path,
    check_staged,
    ensure_local_excludes,
    hook_status,
    install_hook,
    scan_text,
)

PRIVATE_DOCS = (
    "docs/vendor_evaluation.md",
    "docs/vendor_evidence/a.md",
    "docs/vendor_probe_plan.md",
    "docs/vendor_decision_log.md",
    "docs/example_probe_plan.md",
)

# Synthetic secret-shaped values (never real credentials).
AWS_ID = "AK" + "IA" + "QX7Z" * 4
PEM_HEADER = "-----BEGIN " + "RSA PRIVATE" + " KEY-----"
GITHUB = "gh" + "p_" + "a1B2c3D4e5" * 4
TOKEN_VALUE = "k7Fq2Lm9" + "Xp3Rt8Vw4Yz1"
ALL_SYNTHETIC = (AWS_ID, PEM_HEADER, GITHUB, TOKEN_VALUE)


@pytest.fixture(autouse=True)
def isolated_git(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path_factory.mktemp("gitconfig") / "empty"
    empty.write_text("")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Synthetic Tester")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "synthetic@example.invalid")


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=False)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / "repo"
    path.mkdir()
    assert git(path, "init", "-q").returncode == 0
    return path


def write(repo: Path, relative: str, content: str | bytes) -> None:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)


def stage(repo: Path, *paths: str, force: bool = False) -> None:
    result = git(repo, "add", *(["-f"] if force else []), "--", *paths)
    assert result.returncode == 0, result.stderr


def rules(findings: list[Finding]) -> set[tuple[str, Rule]]:
    return {(f.path, f.rule) for f in findings}


# --- Path rules ---------------------------------------------------------------------


@pytest.mark.parametrize("path", PRIVATE_DOCS)
def test_private_document_paths_are_detected(path: str) -> None:
    assert Rule.PRIVATE_PATH in {f.rule for f in check_path(path)}


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        ".env.local",
        "config/.env.production",
        "keys/server.pem",
        "deploy.key",
        "home/.ssh/id_ed25519",
        "id_rsa.pub",
        ".netrc",
        "credentials.json",
        "secrets/anything.txt",
        "store.p12",
    ],
)
def test_credential_file_paths_are_detected(path: str) -> None:
    assert Rule.CREDENTIAL_FILE in {f.rule for f in check_path(path)}


@pytest.mark.parametrize(
    "path",
    [
        "data/prices.csv",
        "research/data/x.json",
        "raw_responses/a.json",
        "bulk_downloads/file.csv",
        "out/prices.parquet",
        "cache.sqlite3",
        "model.pkl",
        "export.ZIP",
        "archive.tar.gz",
    ],
)
def test_data_artifact_paths_are_detected(path: str) -> None:
    assert Rule.DATA_ARTIFACT in {f.rule for f in check_path(path)}


@pytest.mark.parametrize(
    "path",
    [
        "src/equity_research/private_data/runtime_secrets.py",
        "src/equity_research/private_data/storage.py",
        "src/equity_research/security/records.py",
        "tests/support/synthetic_calendars.py",
        "tests/fixtures/synthetic_prices.csv",
        "docs/private_data_management.md",
        "docs/data_contract.md",
        "docs/vendors.md",
        "configs/phase1/base.yaml",
        "README.md",
        "uv.lock",
    ],
)
def test_legitimate_project_paths_are_permitted(path: str) -> None:
    assert check_path(path) == []


# --- Secret patterns -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "description"),
    [
        (f"key_id = {AWS_ID}\n", "AWS access key id"),
        (f"{PEM_HEADER}\nMIIB\n", "private key block"),
        (f"token: {GITHUB}\n", "GitHub token"),
        (f"GET https://api.example.invalid/v2/x?ticker=A&api_key={TOKEN_VALUE}\n", "URL query"),
        (f'client = Client(api_key="{TOKEN_VALUE}")\n', "quoted value"),
        (f"export SYNTHETIC_API_KEY={TOKEN_VALUE}\n", "environment assignment"),
        ("anthropic = '" + "sk-" + "ant-" + "a1b2c3d4e5f6g7h8i9j0k1" + "'\n", "Anthropic"),
    ],
)
def test_secret_patterns_are_detected_without_revealing_values(text: str, description: str) -> None:
    findings = scan_text("f.py", "first line\n" + text)
    assert findings
    assert all(f.rule is Rule.SECRET and f.line == 2 for f in findings)
    assert any(description in f.detail for f in findings)
    for finding in findings:
        for secret in ALL_SYNTHETIC:
            assert secret not in finding.render()


@pytest.mark.parametrize(
    "text",
    [
        "SYNTHETIC_PROVIDER_API_KEY=<your-api-key>\n",
        'api_key = "YOUR_API_KEY_PLACEHOLDER_VALUE"\n',
        "API_KEY_ENV = 'SYNTHETIC_PROVIDER_API_KEY'\n",
        "api_key = load_secret(os.environ, NAME)\n",
        "token = ${SYNTHETIC_TOKEN_FROM_ENVIRONMENT_1234}\n",
        "https://api.example.invalid/v2/x?api_key=REDACTED&page=2\n",
        "password_hash = 'aaaaaaaaaaaaaaaaaaaaaaaa1'\n",
        "known_at = '2026-12-04T16:00:00-05:00'\n",
    ],
)
def test_placeholders_and_ordinary_code_are_permitted(text: str) -> None:
    assert scan_text("f.py", text) == []


# --- Staged content ------------------------------------------------------------------


def test_clean_staged_source_passes_on_initial_commit(repo: Path) -> None:
    write(repo, "src/pkg/module.py", "VALUE = 1\n")
    write(repo, "tests/fixtures/synthetic_prices.csv", "date,close\n2026-01-02,10\n")
    stage(repo, ".")
    assert check_staged(repo) == []


def test_ignored_private_paths_stay_untracked_and_force_add_is_blocked(repo: Path) -> None:
    for path in PRIVATE_DOCS:
        write(repo, path, "# private synthetic notes\n")
    write(repo, "README.md", "public\n")
    added = ensure_local_excludes(
        repo,
        [
            "docs/vendor_evaluation.md",
            "docs/vendor_evidence/",
            "docs/*_probe_plan.md",
            "docs/vendor_probe_plan.md",
            "docs/vendor_decision_log.md",
        ],
    )
    assert len(added) == 5

    stage(repo, ".")  # an ordinary `git add .` in the synthetic repository
    assert git(repo, "diff", "--cached", "--name-only").stdout.split() == ["README.md"]
    ignored = git(repo, "check-ignore", *PRIVATE_DOCS).stdout.split()
    assert sorted(ignored) == sorted(PRIVATE_DOCS)
    assert check_staged(repo) == []

    stage(repo, "docs/vendor_evaluation.md", force=True)
    found = rules(check_staged(repo))
    assert ("docs/vendor_evaluation.md", Rule.PRIVATE_PATH) in found
    assert ("docs/vendor_evaluation.md", Rule.IGNORED_PATH) in found


def test_private_paths_are_blocked_even_without_exclusion_rules(repo: Path) -> None:
    for path in PRIVATE_DOCS:
        write(repo, path, "# private synthetic notes\n")
    stage(repo, "docs")
    blocked = {f.path for f in check_staged(repo) if f.rule is Rule.PRIVATE_PATH}
    assert blocked == set(PRIVATE_DOCS)


def test_staged_content_not_working_tree_is_inspected(repo: Path) -> None:
    write(repo, "settings.py", f'api_key = "{TOKEN_VALUE}"\n')
    stage(repo, "settings.py")
    write(repo, "settings.py", "api_key = None\n")  # cleaned only in the working tree
    findings = check_staged(repo)
    assert [(f.path, f.rule, f.line) for f in findings] == [("settings.py", Rule.SECRET, 1)]

    stage(repo, "settings.py")
    assert check_staged(repo) == []
    write(repo, "settings.py", f'api_key = "{TOKEN_VALUE}"\n')  # unstaged secret
    write(repo, "notes.txt", f"{AWS_ID}\n")  # untracked, never staged
    assert check_staged(repo) == []


def test_credential_and_data_files_are_blocked(repo: Path) -> None:
    write(repo, "config/.env.local", "SYNTHETIC=1\n")
    write(repo, "research/data/sample.json", "{}\n")
    write(repo, "out/prices.parquet", b"PAR1\x00\x01")
    stage(repo, ".", force=True)
    found = rules(check_staged(repo))
    assert ("config/.env.local", Rule.CREDENTIAL_FILE) in found
    assert ("research/data/sample.json", Rule.DATA_ARTIFACT) in found
    assert ("out/prices.parquet", Rule.DATA_ARTIFACT) in found


def test_large_staged_files_are_blocked(repo: Path) -> None:
    write(repo, "big.csv", "x" * 2048)
    write(repo, "small.csv", "x" * 10)
    stage(repo, ".")
    found = check_staged(repo, max_bytes=1024)
    assert [(f.path, f.rule) for f in found] == [("big.csv", Rule.LARGE_FILE)]


def test_binary_files_skip_text_scanning(repo: Path) -> None:
    write(repo, "image.png", b"\x89PNG\x00" + AWS_ID.encode())
    stage(repo, "image.png")
    assert check_staged(repo) == []


def test_deleting_a_previously_committed_file_is_not_blocked(repo: Path) -> None:
    write(repo, "old.key", "synthetic\n")
    stage(repo, "old.key", force=True)
    assert git(repo, "commit", "-q", "--no-verify", "-m", "synthetic").returncode == 0
    assert git(repo, "rm", "-q", "--cached", "old.key").returncode == 0
    assert check_staged(repo) == []


def test_command_line_reports_without_secret_values(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, "a.py", f"{PEM_HEADER}\n{GITHUB}\n")
    stage(repo, "a.py")
    monkeypatch.chdir(repo)
    assert guard.main(["check-staged"]) == 1
    captured = capsys.readouterr()
    assert "a.py:1" in captured.err
    assert "a.py:2" in captured.err
    for secret in ALL_SYNTHETIC:
        assert secret not in captured.out + captured.err


def test_guard_fails_closed_outside_a_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside = tmp_path / "not-a-repo"
    outside.mkdir()
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.chdir(outside)
    assert guard.main(["check-staged"]) == 2


# --- Hook installation ----------------------------------------------------------------


def hook_file(repo: Path) -> Path:
    return repo / ".git" / "hooks" / "pre-commit"


def test_install_is_idempotent_and_updates_only_its_own_hook(repo: Path) -> None:
    assert hook_status(repo) == "not installed"
    assert install_hook(repo, "/synthetic/python") == "installed"
    assert install_hook(repo, "/synthetic/python") == "unchanged"
    assert hook_status(repo, "/synthetic/python") == "installed"
    assert install_hook(repo, "/moved/python") == "updated"
    content = hook_file(repo).read_text()
    assert HOOK_MARKER in content
    assert "/moved/python" in content


def test_existing_foreign_hook_is_never_overwritten(repo: Path) -> None:
    hook = hook_file(repo)
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho custom\n")
    with pytest.raises(HookInstallError, match="not written by this tool"):
        install_hook(repo)
    assert hook.read_text() == "#!/bin/sh\necho custom\n"
    assert "different pre-commit hook" in hook_status(repo)


def test_custom_hooks_path_configuration_is_not_replaced(repo: Path) -> None:
    assert git(repo, "config", "core.hooksPath", ".custom-hooks").returncode == 0
    with pytest.raises(HookInstallError, match=r"core\.hooksPath"):
        install_hook(repo)
    assert git(repo, "config", "--get", "core.hooksPath").stdout.strip() == ".custom-hooks"
    assert not (repo / ".custom-hooks").exists()
    assert not hook_file(repo).exists()


def test_installed_hook_blocks_and_allows_real_commits(repo: Path) -> None:
    assert install_hook(repo, sys.executable) == "installed"

    write(repo, "ok.py", "VALUE = 1\n")
    stage(repo, "ok.py")
    allowed = git(repo, "commit", "-q", "-m", "synthetic clean commit")
    assert allowed.returncode == 0, allowed.stderr

    write(repo, "leak.py", f"{AWS_ID}\n")
    stage(repo, "leak.py")
    blocked = git(repo, "commit", "-q", "-m", "synthetic leak")
    assert blocked.returncode != 0
    assert "leak.py:1" in blocked.stderr
    assert AWS_ID not in blocked.stderr + blocked.stdout
    assert git(repo, "rev-list", "--count", "HEAD").stdout.strip() == "1"


# --- Local exclusions ----------------------------------------------------------------


def test_local_excludes_are_idempotent_and_preserve_existing_lines(repo: Path) -> None:
    exclude = repo / ".git" / "info" / "exclude"
    original = exclude.read_text()
    patterns = ["docs/vendor_evaluation.md", "docs/vendor_evidence/"]
    assert ensure_local_excludes(repo, patterns) == patterns
    after_first = exclude.read_text()
    assert after_first.startswith(original)
    assert ensure_local_excludes(repo, [*patterns, patterns[0]]) == []
    assert exclude.read_text() == after_first
    assert ensure_local_excludes(repo, ["docs/extra.md"]) == ["docs/extra.md"]
    final = exclude.read_text()
    assert final.count("publication guard") == 1
    assert final.endswith("\ndocs/vendor_evaluation.md\ndocs/vendor_evidence/\ndocs/extra.md\n")
    assert git(repo, "check-ignore", "-q", "docs/vendor_evidence/x.md").returncode == 0


# --- Final 1D.1A verification ---------------------------------------------------------

PROPOSED_PUBLIC_FILES = (
    ".gitignore",
    "README.md",
    "docs/private_data_management.md",
    "src/equity_research/private_data/__init__.py",
    "src/equity_research/private_data/publication_guard.py",
    "src/equity_research/private_data/runtime_secrets.py",
    "src/equity_research/private_data/storage.py",
    "tests/unit/test_private_storage.py",
    "tests/unit/test_publication_guard.py",
    "tests/unit/test_runtime_secrets.py",
)
REAL_REPO = Path(__file__).resolve().parents[2]


def commit(repo: Path, message: str, *args: str) -> subprocess.CompletedProcess[str]:
    return git(repo, "commit", "-q", "-m", message, *args)


def commit_count(repo: Path) -> int:
    result = git(repo, "rev-list", "--count", "HEAD")
    return int(result.stdout.strip()) if result.returncode == 0 else 0


def test_renamed_or_copied_files_entering_private_paths_are_blocked(repo: Path) -> None:
    write(repo, "notes/plan.md", "# public synthetic notes\n")
    stage(repo, "notes/plan.md")
    assert commit(repo, "synthetic base", "--no-verify").returncode == 0

    (repo / "docs").mkdir()
    assert git(repo, "mv", "notes/plan.md", "docs/vendor_moved.md").returncode == 0
    found = rules(check_staged(repo))
    assert found == {("docs/vendor_moved.md", Rule.PRIVATE_PATH)}  # the deletion is fine
    assert git(repo, "reset", "-q", "--hard").returncode == 0

    write(repo, "docs/copied_probe_plan.md", (repo / "notes/plan.md").read_text())
    stage(repo, "docs/copied_probe_plan.md")
    assert rules(check_staged(repo)) == {("docs/copied_probe_plan.md", Rule.PRIVATE_PATH)}


def test_staged_symbolic_links_are_checked_by_path(repo: Path) -> None:
    write(repo, "module.py", "VALUE = 1\n")
    (repo / "docs").mkdir()
    (repo / "docs/vendor_link.md").symlink_to("../module.py")
    (repo / ".env").symlink_to("module.py")
    (repo / "alias.py").symlink_to("module.py")
    stage(repo, ".")
    modes = git(repo, "ls-files", "-s", "--", "alias.py").stdout.split()[0]
    assert modes == "120000"
    assert rules(check_staged(repo)) == {
        ("docs/vendor_link.md", Rule.PRIVATE_PATH),
        (".env", Rule.CREDENTIAL_FILE),
    }


def test_oversized_binary_file_is_blocked_by_size(repo: Path) -> None:
    write(repo, "model.bin", b"\x00\x01" * 1024)
    stage(repo, "model.bin")
    assert rules(check_staged(repo, max_bytes=1024)) == {("model.bin", Rule.LARGE_FILE)}


def test_staged_credential_file_stays_blocked_after_clean_unstaged_edit(repo: Path) -> None:
    write(repo, "config/.env", f"SYNTHETIC_API_KEY={TOKEN_VALUE}\n")
    stage(repo, "config/.env", force=True)
    write(repo, "config/.env", "\n")  # cleaned only in the working tree
    found = check_staged(repo)
    assert {(f.path, f.rule) for f in found} == {
        ("config/.env", Rule.CREDENTIAL_FILE),
        ("config/.env", Rule.SECRET),
    }
    assert all(TOKEN_VALUE not in f.render() for f in found)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("docs/vendor_notes (copy).md", Rule.PRIVATE_PATH),
        ("src/ünïcode dir/settings file.py", Rule.SECRET),
        ("keys/line\nbreak.pem", Rule.CREDENTIAL_FILE),
        ("odd/tab\there #1.parquet", Rule.DATA_ARTIFACT),
    ],
)
def test_unusual_file_names_are_handled(repo: Path, path: str, expected: Rule) -> None:
    write(repo, path, f'api_key = "{TOKEN_VALUE}"\n' if expected is Rule.SECRET else "x\n")
    write(repo, "clean name with spaces.py", "VALUE = 1\n")
    stage(repo, ".", force=True)
    assert rules(check_staged(repo)) == {(path, expected)}


def test_git_subprocess_failures_fail_closed(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, "a.py", "VALUE = 1\n")
    stage(repo, "a.py")
    monkeypatch.chdir(repo)
    real_run = subprocess.run

    def failing_cat_file(args: list[str], **kwargs: object) -> object:
        if args[:2] == ["git", "cat-file"]:
            return subprocess.CompletedProcess(args, 128, b"", b"fatal: synthetic failure")
        return real_run(args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", failing_cat_file)
    with pytest.raises(guard.GitError, match="cat-file"):
        check_staged(repo)
    assert guard.main(["check-staged"]) == 2
    assert "publication guard error" in capsys.readouterr().err

    monkeypatch.setattr(subprocess, "run", real_run)
    monkeypatch.setenv("PATH", "")  # git itself cannot be found
    assert guard.main(["check-staged"]) == 2


def test_force_add_bypasses_exclusion_but_not_the_installed_guard(repo: Path) -> None:
    write(repo, "docs/vendor_evaluation.md", "# private synthetic notes\n")
    ensure_local_excludes(repo, ["docs/vendor_evaluation.md"])
    assert install_hook(repo, sys.executable) == "installed"

    stage(repo, ".")
    assert git(repo, "diff", "--cached", "--name-only").stdout == ""  # exclusion works

    stage(repo, "docs/vendor_evaluation.md", force=True)  # exclusion bypassed
    blocked = commit(repo, "synthetic private commit")
    assert blocked.returncode != 0
    assert "docs/vendor_evaluation.md: [private-path]" in blocked.stderr
    assert "[ignored-path]" in blocked.stderr
    assert commit_count(repo) == 0


def test_commit_all_and_partial_commits_inspect_the_commit_index(repo: Path) -> None:
    assert install_hook(repo, sys.executable) == "installed"
    write(repo, "a.py", "VALUE = 1\n")
    stage(repo, "a.py")
    assert commit(repo, "synthetic base").returncode == 0

    write(repo, "a.py", f"VALUE = 1\n{AWS_ID}\n")  # secret only in the working tree
    for extra in (["-a"], ["--", "a.py"]):
        blocked = commit(repo, "synthetic leak", *extra)
        assert blocked.returncode != 0
        assert "a.py:2" in blocked.stderr
        assert AWS_ID not in blocked.stderr + blocked.stdout
    assert commit_count(repo) == 1


def test_guard_permits_its_own_proposed_implementation_files(repo: Path) -> None:
    for relative in PROPOSED_PUBLIC_FILES:
        write(repo, relative, (REAL_REPO / relative).read_bytes())
    assert install_hook(repo, sys.executable) == "installed"
    stage(repo, *PROPOSED_PUBLIC_FILES)
    assert check_staged(repo) == []
    allowed = commit(repo, "synthetic copy of the guard implementation")
    assert allowed.returncode == 0, allowed.stderr
    assert commit_count(repo) == 1


def test_status_distinguishes_working_missing_stale_and_misconfigured_hooks(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(repo)
    hook = hook_file(repo)
    assert hook_status(repo) == "not installed"
    assert guard.main(["status"]) == 1

    assert install_hook(repo) == "installed"
    assert hook_status(repo) == guard.HOOK_INSTALLED
    assert guard.main(["status"]) == 0

    assert install_hook(repo, "/moved/python") == "updated"  # interpreter moved
    assert hook_status(repo).startswith("stale")
    assert guard.main(["status"]) == 1

    assert install_hook(repo) == "updated"
    hook.chmod(0o644)
    assert "not executable" in hook_status(repo)
    hook.chmod(0o755)

    assert git(repo, "config", "core.hooksPath", ".custom-hooks").returncode == 0
    assert hook_status(repo).startswith("not managed: core.hooksPath")
    assert guard.main(["status"]) == 1
    assert git(repo, "config", "--unset", "core.hooksPath").returncode == 0

    hook.unlink()
    hook.symlink_to(repo / "elsewhere-hook")
    assert "different pre-commit hook" in hook_status(repo)
    hook.unlink()
    hook.write_text("#!/bin/sh\nexit 0\n")
    assert "different pre-commit hook" in hook_status(repo)
    assert guard.main(["status"]) == 1
    capsys.readouterr()
