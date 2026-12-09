# Private data management

Status: **Phase 1D.1A.** These are local safeguards and procedures for licensed market
data and credentials. **No vendor is integrated.** No credential exists in this
repository, no market data has been downloaded, and the project cannot ingest
historical market data yet.

This document is generic on purpose. Vendor-specific licence terms, correspondence,
commercial details and their interpretation are kept privately, outside version
control. Nothing here is legal advice or a certification of licence compliance.

**Implemented and tested** (`equity_research.private_data`):
- private-root validation and layout creation (`storage`);
- runtime credential loading and redaction (`runtime_secrets`);
- a staged-content pre-commit guard with non-destructive installation and local
  exclusion helpers (`publication_guard`);
- narrow `.gitignore` rules.

**Documented only** (no automation): the AI-use principles, the inventory scheme, and
the retention and termination procedure. Deletion is **never** automated.

## 1. Private storage root

Licensed data lives **outside the Git repository** under one configurable root:

| Setting | Value |
|---|---|
| Override | `EQUITY_RESEARCH_PRIVATE_ROOT=/absolute/path` |
| macOS default | `~/Library/Application Support/equity-research/private/` |
| Other default | `~/.local/share/equity-research/private/` |

The default is a proposal, not a requirement.

```
<private root>/          mode 0700
  raw_responses/         original vendor API responses (write-once)
  bulk_downloads/        vendor bulk files as downloaded
  normalized/            normalized datasets that contain licensed values
  reports/               private validation reports
  manifests/             retrieval manifests and the data inventory (no credentials)
  tmp/                   temporary processing files
  logs/                  private run logs (may contain licensed values)
  derived/               derived artifacts awaiting retention classification
  licensing/             licence terms accepted and vendor correspondence
```

**Validation.** `storage check` validates the resolved root, and `storage init` does
the same before creating anything. The root is rejected if it:
- is relative;
- is inside the repository, or equal to it;
- resolves into the repository through a symlink;
- is a symlink inside the repository pointing elsewhere;
- contains the repository;
- is the home directory itself;
- is under a well-known synchronized location: `~/Desktop`, `~/Documents`, iCloud Drive
  (`~/Library/Mobile Documents`), `~/Library/CloudStorage`, or Dropbox, OneDrive,
  Google Drive or Box folders in the home directory.

`--allow-synchronized` is an explicit opt-in for a deliberate choice.

**Permissions.**
- Directories are created with mode `0700`.
- Existing directories are never re-permissioned, moved or deleted.
- Every managed entry is checked, not only the root: the root and each area must be a
  real directory (not a symlink, not a regular file) with no group/other access. If
  any existing entry fails, `init` reports it and stops **before creating anything**.
  The owner fixes it by hand.
- Code that writes licensed payloads must call `check_layout` first and refuse to
  write when it reports any problem.

**Backup and synchronization.**
- Time Machine and other backups copy the private root unless it is excluded. Every
  backup copy counts as a copy of licensed data and falls under the termination
  procedure. Either exclude the root from backups (macOS:
  `tmutil addexclusion "<private root>"`, run by the owner), or record the backup
  destination in the inventory.
- Do not place the root in, or symlink it into, a cloud-synchronized folder.
- Do not copy its contents into the repository, into `data/`, or into other projects.

**What separation does and does not do.**
- It reduces accidental publication, uncontrolled copying and retention problems.
- It does **not** prevent an authorized tool, including an AI assistant with file
  access, from reading the directory. Where the licence permits AI-assisted analysis,
  that access is intended.

## 2. Credentials

**Policy:**
- Credentials are supplied **at runtime** through environment variables. The vendor
  probe client (Phase 1D.1B) reads `INTRINIO_API_KEY`, only for `run --live`.
- `runtime_secrets.load_secret(os.environ, NAME)` fails explicitly with
  `MissingCredentialError` when the variable is unset or blank. The message names the
  variable, never a value.
- Loaded credentials are `SecretValue` objects. `repr`, `str` and formatting show
  `<REDACTED>`; pickling is refused; `reveal()` is called only where the request is
  built.
- Recorded URLs pass through `redact_url`, which redacts `api_key`, `token` and similar
  query parameters and any user-info. Other recorded text that might echo a secret
  passes through `redact_text`, which removes the listed secrets' raw and URL-encoded
  forms. Redaction removes known values and known parameter names only; it is not
  general secret detection and is not infallible.
- **Requirement for any API client:** never record request headers, full request URLs,
  response bodies or transport exceptions (whose messages often quote the URL) without
  filtering them through `redact_url`/`redact_text` first, and keep debug-level HTTP
  logging of third-party libraries disabled. The Phase 1D.1B client meets this by
  sending the key only as a header, recording URLs that never contain it, and replacing
  transport exceptions with fixed messages
  ([`docs/data_probe_infrastructure.md`](data_probe_infrastructure.md)).
- **Never:**
  - hard-coded keys;
  - keys in tracked files, configuration, manifests, logs, exception messages or debug
    reports;
  - keys as command-line arguments;
  - keys pasted into prompts or AI conversations.
- Credentials are not licensed data. Permission to analyse licensed data with an AI
  tool does not imply permission, or any need, to expose authentication secrets.
- Do not create a `.env` file containing secrets. `.env` and `.env.*` are git-ignored
  and blocked by the guard anyway.

**Optional macOS Keychain workflow** (user-managed; placeholders only):

```sh
# Store once. The -w flag with no value prompts, so the key never enters shell history.
security add-generic-password -a "$USER" -s equity-research-INTRINIO_API_KEY -w
# Export for one shell session only, when needed:
export INTRINIO_API_KEY="$(security find-generic-password -a "$USER" -s equity-research-INTRINIO_API_KEY -w)"
```

Never print the variable, and never paste the output of those commands anywhere.

## 3. Repository safeguards

None of these is a security boundary. They catch ordinary mistakes, and they are
layered:
- `git add -f` overrides ignore rules (A and B), but **not** an installed guard (C):
  a force-added private or ignored path is still blocked at commit time.
- `git commit --no-verify` skips the guard.
- A hook exists only in the clone where it was installed, and runs only on
  `git commit`. Merges, cherry-picks, rebases and pushes are not inspected.

**A. Local exclusions** (`.git/info/exclude`, per clone, untracked). Private documents
are listed here, so `git add .` skips them. To add more:

```sh
uv run python -m equity_research.private_data.publication_guard exclude <path>...
```

The command is idempotent and never edits or removes existing lines. To verify:
`git check-ignore -v <path>` and `git add --dry-run .`, which stages nothing.

**B. `.gitignore`.** Narrow generic rules cover:
- credential files (`.env*`, `*.pem`, `*.key`, `*.p12`, `.netrc`, ...);
- data directories (`data/`, `raw_responses/`, `bulk_downloads/`, `private/`);
- columnar, database, pickle and archive formats;
- temporary files and caches.

No tracked file matches them (`git ls-files -ci --exclude-standard` is empty).

**C. Pre-commit publication guard.** It reads **staged blobs from the index**, never
the working tree, so unstaged edits neither trigger nor hide a finding. It blocks a
commit that stages:

| Rule | Detects |
|---|---|
| `private-path` | `docs/vendor_*` and `docs/*_probe_plan.md` |
| `ignored-path` | any path matched by an ignore rule, which means it was force-added |
| `credential-file` | `.env*`, `*.pem`, `*.key`, `*.p12`/`*.pfx`, SSH private keys, `.netrc`, `credentials*`, `secrets/` |
| `data-artifact` | a `data/`, `raw_responses/` or `bulk_downloads/` component, or a Parquet/Feather/Arrow, DuckDB/SQLite, HDF5, pickle, NumPy or archive extension |
| `large-file` | a blob over 1 MiB |
| `secret-pattern` | private-key blocks, common cloud, VCS and AI-provider token formats, credential query parameters in URLs, and long non-placeholder values assigned to key/secret/token/password names |

- Findings show the file, line and rule. **Secret values are never printed.**
- Renames and copies are checked at their new path. Symbolic links are checked by path
  (their target is not read). Binary blobs get the path and size rules only.
- `git commit -a` and `git commit <path>` are checked against the index Git is about
  to commit.
- Deletions are never blocked.
- If Git fails, the guard fails closed (exit 2).

**Activation** (by the repository owner, once per clone):

```sh
uv run python -m equity_research.private_data.publication_guard install
uv run python -m equity_research.private_data.publication_guard status
```

`install`:
- writes `.git/hooks/pre-commit`. The hook runs the project's virtual-environment
  Python, so re-run `install` if `.venv` is recreated elsewhere;
- is idempotent;
- **refuses** to overwrite a pre-commit hook it did not write;
- refuses to touch a configured `core.hooksPath`. It prints the one-line command to
  add to the existing hook instead.

`status` exits 0 only when Git will run this tool's current hook with the current
interpreter. Otherwise it exits 1 and names the problem: not installed, a different
hook, not executable, stale (written for another interpreter or an older hook
version; re-run `install`), or not managed because `core.hooksPath` is configured.

To check the current index without committing:

```sh
uv run python -m equity_research.private_data.publication_guard check-staged
```

## 4. AI-assisted data use (principles)

Use licensed data with AI tools only as the **applicable licence** permits. The current
vendor terms and their interpretation are recorded privately. Where the licence permits
it, private AI-assisted work is acceptable:
- examining real API responses;
- schema discovery;
- debugging retrieval;
- data-quality investigation;
- analysing sanitized reports and aggregate statistics;
- MCP-based investigation through supported AI applications.

**Required safeguards:**
- Before sharing licensed data with an AI provider, **manually verify** the account's
  model-training settings, and enable opt-outs where offered. These are account-level
  settings that only the account owner can check. Disabling training is **not** zero
  data retention.
- Never send credentials.
- Share the smallest sample that answers the question, not full datasets.
- No public conversation-share links, public issues, gists or public repositories
  containing licensed responses.
- Do not use external tools whose data-use terms are incompatible with the licence.
- Record material copies of licensed data outside the private root in the inventory:
  AI conversations, MCP sessions, exported files and backups.
- AI conversation history, tool logs and MCP-related copies belong in retention
  planning. Deletion at a third-party provider may be neither immediate, complete nor
  independently verifiable. Where retention behaviour is uncertain, share sanitized
  samples until it is understood.

## 5. Data inventory and retention classes

Keep one append-only JSON-lines file, `<private root>/manifests/inventory.jsonl`. Add
a record whenever a material artifact or external copy is created. Fields:
- `id`;
- `created_at` (UTC);
- `class` (below);
- `location`: a path, or a description such as "AI conversation, <provider>, <date>";
- `source`: vendor, product or endpoint, and snapshot ID;
- `sha256` where applicable;
- `reconstructible` (yes / no / unknown);
- `retention`: delete at termination / retain-if-qualified / retain;
- `notes`.

Never record credentials or data values in the inventory.

| Class | Examples | Default at termination |
|---|---|---|
| `original_vendor_data` | raw API responses, bulk files | **Delete** |
| `normalized_licensed` | normalized datasets containing licensed values | **Delete** |
| `reconstructible_derived` | caches, intermediate files, logs or reports containing values, features from which values can be recovered | **Delete** |
| `aggregate_statistic` | pass/fail counts, error rates, coverage summaries | Retain **only if** demonstrably non-reconstructible and the applicable terms allow it. Otherwise delete |
| `trained_model` | fitted model artifacts | Retain **only if** classified as non-reconstructible and permitted. Unknown means delete |
| `research_code` | independently written source, tests, synthetic fixtures | Retain (contains no licensed data) |
| `credential` | API keys in a keychain or the environment | Revoke and remove; never in the inventory |
| `licensing_correspondence` | accepted terms, vendor emails | Retain privately as evidence |

Retention is never automatic. An aggregate report or trained model qualifies only after
checking that the underlying licensed values cannot be reconstructed **and** that the
applicable terms permit keeping it. Record the reasoning in `notes`.

## 6. Termination and trial-cancellation procedure

Run this when a subscription or trial ends without conversion. Verify the actual
deletion period and any certification requirement in the **accepted** terms before
acquiring data. The deletion period is counted from termination, and this procedure is
**manual**.

1. **Record** the termination date and the deletion deadline in
   `licensing/termination.md`.
2. **Identify locations**:
   - every `inventory.jsonl` record;
   - each area of the private root;
   - backup destinations (Time Machine, external disks);
   - any synchronized copies;
   - exported reports;
   - shell history and terminal logs that may hold values;
   - AI conversations, MCP sessions and other third-party copies under the owner's
     control.
3. **Classify** each artifact with the table in §5:
   - `original_vendor_data`, `normalized_licensed` and `reconstructible_derived` are
     deleted;
   - aggregate statistics and models are retained only with written reasoning that
     they qualify;
   - anything unresolved is deleted.
4. **Delete**:
   - private-root areas: `raw_responses`, `bulk_downloads`, `normalized`, `tmp`, `logs`,
     plus any reports or derived artifacts not retained;
   - backups;
   - exported copies;
   - third-party copies, using each provider's own deletion controls.
5. **Log** each action in `licensing/deletion_log.md`: date, location, artifact class,
   method, and who performed it. Record what could not be verified.
6. **Revoke** the credential at the vendor, remove it from the keychain, and unset the
   environment variable.
7. **Certify** in writing if the terms require it, based on the log.

**Limitations requiring manual verification:**
- Deletion from third-party infrastructure (AI providers, cloud backups) cannot be
  guaranteed or independently verified by this procedure. The log records the request
  and the provider's stated behaviour.
- Snapshots on backup media may persist until they rotate out.
- The procedure cannot find copies made outside the inventory.

## 7. Setup and verification

```sh
uv run python -m equity_research.private_data.storage check   # validate the location
uv run python -m equity_research.private_data.storage init    # create 0700 layout
uv run python -m equity_research.private_data.publication_guard install
uv run python -m equity_research.private_data.publication_guard status
git check-ignore -v <private path>   # confirm local exclusions
git add --dry-run .                  # preview only; stages nothing
```

## 8. Known limitations

- Ignore rules and hooks are per-clone guards against mistakes. They are not access
  controls, and `--no-verify` or `git add -f` plus a disabled hook defeat them.
- Secret detection is pattern-based. It can miss unfamiliar formats, and it ignores
  short or placeholder-like values to avoid false positives.
- The synchronized-folder check knows only common locations. A root elsewhere that a
  sync client watches is not detected.
- Permission checks rely on POSIX mode bits. ACLs, FileVault state and other
  platform-specific protections are not inspected; on non-POSIX systems the
  permission check is skipped.
- Storage checks are point-in-time. A directory replaced by a symlink after the check
  and before a write (a race) is not detected; the checks guard against
  misconfiguration, not against another process acting under the same account.
  Entries below the areas (for example a symlink inside `raw_responses/`) are not
  checked.
- Text that is binary-looking (contains NUL bytes, such as UTF-16) is not scanned
  for secrets.
- Finding messages print file names as stored; names with control characters are
  shown raw.
- The inventory, retention classification and termination procedure are manual
  disciplines with no automation.
