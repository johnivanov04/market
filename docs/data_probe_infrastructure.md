# Vendor probe infrastructure (Phase 1D.1B)

Tooling for the upcoming vendor trial: a small retrieval client for the Intrinio API v2
and deterministic validation probes. It is **not** production ingestion. Phase 1D.1B
tests everything with synthetic responses and mocked transports. No live request has
been made, and nothing here establishes that the vendor's data is suitable.

Package: `src/equity_research/vendors/intrinio/`.

| Module | Role |
|---|---|
| `endpoints` | Catalogue of the documented read-only endpoints used; strict URL construction |
| `transport` | Injectable transport protocol; standard-library HTTPS implementation |
| `client` | Authentication, retries, request budget, status classification, JSON decoding |
| `pagination` | `next_page` traversal with an explicit completion status |
| `artifacts` | Write-once private storage of response bytes, manifests and reports |
| `probes/` | Framework, four probe families, registry |
| `cli` | `list`, `describe`, `plan`, `analyze`, `run [--live]` |

Standard library only; no new dependency.

## 1. Request construction

- The origin is fixed (`https://api-v2.intrinio.com`). Callers name an endpoint from the
  catalogue; they never supply a URL, host, scheme or raw path.
- Identifiers must be one path segment of 1–64 characters from `[A-Za-z0-9._-]`, starting
  with a letter or digit. Anything else (separators, `..`, `?`, `#`, `%`, whitespace) is
  refused before any request exists.
- Only the query parameters documented for an endpoint are accepted. They are encoded
  in sorted order, so the same request always produces the same URL. `api_key` and
  `next_page` can never be set by callers.
- Every URL is re-checked: HTTPS, the exact host, no port, no user-info, no fragment.

## 2. Authentication and transport safety

- The key is read at runtime from `INTRINIO_API_KEY` through
  `runtime_secrets.load_secret`, which fails explicitly when it is missing or blank.
  It is never accepted as a command-line argument.
- It is sent only as an `Authorization: Bearer` header, added by the transport at send
  time. Request URLs, request objects, client `repr`, manifests and reports never
  contain it.
- The standard-library transport uses the default TLS context (certificate and host
  verification on; there is no switch to turn it off). It **refuses every redirect**:
  a 3xx response is a `redirect_refused` failure, so a credential can never follow a
  redirect to another origin.
- Environment proxy settings (`HTTPS_PROXY`, `ALL_PROXY` and similar) are ignored, so
  the authenticated request goes directly to the API host.
- Connection-level exceptions, including `http.client` protocol errors such as an
  interrupted body, become a sanitized `TransportError` with a fixed message, raised
  without exception chaining, so neither URLs nor library messages leak.
- **Credential echo.** A response whose body or headers contain the request credential
  (raw, URL-encoded, form-encoded or JSON-escaped) is rejected as `credential_echo`. Its
  bytes are discarded: never returned, stored or printed. The retrieval fails and can
  never complete; earlier credential-free pages are kept. This is a check for the known
  key only, not general data-loss prevention.
- A continuation token is validated (conservative character set, at most 1,024
  characters, nothing URL-shaped) and is only ever sent as an encoded query value on the
  fixed origin. A token cannot redirect the client anywhere.
- Constructing a transport or client performs no I/O. Nothing happens at import,
  during `--help`, during planning, or in tests. The test suite also blocks
  in-process sockets and DNS for every vendor test.

## 3. Failure categories, retries and limits

| Category | Typical cause | Retried |
|---|---|---|
| `authentication` | 401 | no |
| `authorization` | 403: a subscription or entitlement restriction, **not** missing data | no |
| `not_found` | 404: unknown endpoint or identifier, **not** an empty dataset | no |
| `invalid_request` | other 4xx, or a request refused before sending | no |
| `redirect_refused` | any 3xx | no |
| `rate_limited` | 429 | yes |
| `server_error` | 5xx (the vendor uses 503 for throttling and for requests over 25 s) | yes |
| `timeout`, `transport` | connection-level failures | yes |
| `malformed_response` | not UTF-8 JSON, duplicate keys, `NaN`/`Infinity` | no |
| `unsupported_structure` | valid JSON with an unexpected shape | no |
| `response_too_large` | declared or actual body over the configured limit | no |
| `credential_echo` | the response contained the request credential | no |
| `incomplete_pagination` | missing, malformed or repeated continuation | no |
| `budget_exhausted` | request, page or elapsed-time budget reached | no |

- Retries are bounded (`max_attempts`, default 3) with deterministic exponential
  backoff capped at `backoff_max_seconds`. There is no jitter, so tests are reproducible.
- `Retry-After` is not documented by the vendor. If a 429/503 response carries a
  delta-seconds value, the client waits that long when it is within
  `max_retry_after_seconds`. A larger value fails the request instead of sleeping.
  HTTP-date values are ignored.
- Every attempt, retries included, consumes one unit of a `RequestBudget` that never
  resets. When it is exhausted, nothing further is sent.
- `min_interval_seconds` (default 1 s) spaces requests.
- **Elapsed-time budget** (`max_elapsed_seconds`, default 1 hour) covers every attempt,
  retry pause and page made through one client, which is one probe run. It is checked
  before each attempt and each pause: a pause that would cross it fails instead.
  Socket timeouts are shortened to the time remaining.
- **Response size** (`max_response_bytes`, default 64 MiB): a larger declared
  `Content-Length` is refused before reading, the limit is also enforced on bytes
  actually read, and a body whose length differs from its `Content-Length` is a
  transport failure. An oversized or truncated response can never be a successful
  page.
- **What the timeouts do not guarantee:** the socket timeout bounds each blocking
  connect or read, not a whole request. A server that keeps sending bytes slowly can
  hold one request open for longer than the timeout, and the elapsed-time budget is
  checked between operations, not during them. Neither guarantees interruption of every
  possible stall.
- Clock, monotonic clock and sleep are injectable.
- Failed responses that pass the credential check keep their exact bytes for private
  diagnosis; messages never include them.

## 4. Pagination and completeness

The documented convention is an opaque `next_page` token in the response body, where
`null` means the last page. A retrieval ends in exactly one state:

| Completion | Meaning |
|---|---|
| `complete` | `next_page` was `null` (or the endpoint is a single response) |
| `failed` | a classified failure; pages already received are kept |
| `incomplete_limit` | page limit or request budget reached |
| `incomplete_cycle` | a continuation token repeated |
| `incomplete_malformed` | `next_page` missing, empty, malformed or URL-shaped |

- `Retrieval.records()` refuses anything but a complete retrieval unless explicitly
  asked otherwise, so a truncated dataset is never presented as complete.
- Records are never deduplicated or reordered. Duplicates and conflicts are probe
  findings.
- An empty page with a token is kept and traversal continues; an empty last page is
  complete.
- Page ordering and stability are not documented by the vendor and remain empirical
  questions.

## 5. Private storage and provenance

Under the validated private root (`docs/private_data_management.md`):

```
raw_responses/intrinio/<retrieval_id>/page-0001.json    exact response bytes
raw_responses/intrinio/<retrieval_id>/failure-response.bin
manifests/intrinio/retrievals/<retrieval_id>.started.json   written before any request
manifests/intrinio/retrievals/<retrieval_id>.json           final manifest
manifests/intrinio/runs/<run_id>.json
reports/intrinio/<run_id>.json
```

- **Manifest contents:** retrieval id, endpoint, path template, identifier, sanitized
  query, page limit, start and completion times, completion status, failure category,
  and per page the request path, status, byte count, SHA-256, attempts and times. Also
  the client version (package version and Git revision). It never contains a
  credential, an authentication header or an authenticated URL.
- **Point-of-use checks:** the layout is re-checked before every read and write. Names
  are validated. Each directory must be a real, owner-only directory (no symlinks). The
  resolved target must stay inside its area.
- **Write-once:** files are created with `O_EXCL | O_NOFOLLOW`, mode 0600, under a
  temporary name, fsynced, and published with `link`. Publication fails instead of
  overwriting, and a reused retrieval id is refused.
- **Incremental persistence.** Each page is written as soon as it is received, so a
  failure or interruption on a later page keeps the earlier ones. A started marker
  without a final manifest identifies an unfinished retrieval
  (`ArtifactStore.unfinished_retrievals`). Such a retrieval cannot be loaded for
  analysis, and an interrupted run writes no run record.
- **Exact bytes** are preserved only for responses that passed the credential-echo check.
- **Incomplete retrievals** are stored with their status.
- **Loading** re-validates everything and raises an error instead of producing a
  result:
  - manifest structure, version and retrieval id;
  - contiguous page indexes and page count;
  - each page's size, SHA-256 and JSON;
  - the continuation chain: each page except the last carries the token the next
    request used, and a complete paginated retrieval ends with a null token;
  - that a stored page still holds its records list.
- **Offline analysis** also checks that every stored retrieval matches the planned
  endpoint, identifier and query of its label. A corrupted, mismatched or incomplete
  artifact set never yields an apparently successful result.
- **Limits of provenance:** retrieval time is not availability time. A response
  downloaded today does not show when its historical facts were known. A hash proves
  byte identity, not economic accuracy or completeness. It detects accidental
  corruption, not deliberate modification of both a page and its manifest. Manifests
  and reports are themselves private.
- No database or dataset registry exists.

## 6. Probes

Each probe has four separate stages:
- **plan:** no credential, storage or network;
- **retrieve and store;**
- **analyse:** always from stored bytes, so live and offline analysis are identical;
- **report:** a private detailed report, plus a terminal summary of statuses and counts.

| Probe | Investigates |
|---|---|
| `identity.reference` | security vs issuer ids; missing, duplicate and conflicting ids; ticker reuse vs concurrent securities; delisted discovery; whether classifications have historical evidence |
| `prices.daily` | schema, nulls, intraperiod rows, duplicates and conflicts, ordering, OHLCV validity, decimal precision, extent vs documented first price, candidate weekday gaps, raw/adjusted ratio breaks vs adjustment records, fields needed for universe and execution rules |
| `corporate_actions.coverage` | split and dividend evidence; acquisition, spinoff, successor and terminal-outcome capabilities (reported unsupported when no documented field exists) |
| `fundamentals.availability` | timestamp form (date only, naive, with offset); filings before period end; period-end leakage against supplied decision times; restatement retention; values updated after filing; optional as-reported values per fundamental id |
| `account.usage` | the documented usage endpoint: per access code count, limit, reset seconds and percentage (all reported as strings); conflicting or missing quota information stays unknown |
| `identity.merger_splicing` | target and acquirer against **supplied** boundaries (target last trading date, optional acquirer first trading date): distinct ids, target history retained, predecessor rows in the acquirer, ticker-based history. Contradictions fail; overlaps and identical rows are only suspicious |
| `listing.exchange_history` | vendor listing evidence against **supplied** listing periods (`START:END:VENUE;...`, venue a MIC or `OTC`): dated membership (unsupported when absent), current metadata vs supplied history, unmarked OTC-period rows |
| `pagination.exchange_prices` | one per-date exchange price retrieval at a chosen page size, for cross-run comparison |

### Offline comparisons

Comparisons reload runs with full integrity checks and send nothing:

| Command | Compares |
|---|---|
| `compare pagination` | two or more runs of an equivalent scope (page size may differ): record multisets with duplicates preserved, ordering, missing, additional and changed observations, page structure. Differences are never reported as pagination failures by themselves |
| `compare fundamentals` | two or more snapshots with identical scope: identity changes under one id (fail), new, removed and re-dated records, revision metadata, and as-reported value changes with original and later values side by side (a change without any revision metadata fails) |
| `compare usage` | vendor-counted usage before and after a set of runs, against locally attempted requests and stored successful responses; all four quantities are kept apart |

Incompatible scopes are refused; incomplete inputs give `INCOMPLETE` and nothing is
compared. Retrieval times are observation times, never availability times, and no
observed change over a short interval proves historical point-in-time integrity.

### Acceptance evaluation

`equity_research.vendors.intrinio.acceptance` maps pre-registered criteria to probe
checks and derives an **advisory** candidate outcome:
- no evidence is `NOT_EVALUATED`;
- any `FAIL` or `UNSUPPORTED` evidence is `NOT_MET`;
- `MET` needs every listed check observed and passing, from results that were neither
  denied nor incomplete;
- manual criteria need recorded manual evidence, which can never override a `NOT_MET`.

The candidate outcome is one of approved as primary, requires a supplemental source,
rejected or inconclusive. Limited-scope approval is a human judgment from the per-area
rollup, and the candidate never changes the recorded decision. The detailed criteria,
cases and schedule are private.

### Result categories

| Status | Meaning |
|---|---|
| `PASS` | every check passed |
| `FAIL` | a check found invalid or conflicting data |
| `INCONCLUSIVE` | evidence insufficient, or verification against external references still needed |
| `ACCESS_DENIED` | a required request returned 401/403 |
| `UNSUPPORTED` | a needed capability or field does not exist, or the response structure is unexpected |
| `INCOMPLETE` | a required retrieval failed, was truncated, or was not run |

- **Precedence.** A failed required retrieval sets the status (`ACCESS_DENIED` >
  `UNSUPPORTED` > `INCOMPLETE` > `INCONCLUSIVE`), and the individual check results
  stay visible in the report and summary. Otherwise the worst check outcome wins.
- **Optional retrievals:** failed or skipped ones are recorded as uncertainties and
  never mask a `FAIL` established from other evidence.
- **Empty data:** a check that sees no records is `INCONCLUSIVE`, never `PASS`; an empty
  response establishes neither coverage nor quality.

- **Rules the probes always follow:**
  - every report states that it is sample-limited;
  - a successful response is not a data-quality pass;
  - nothing is filled, forward-filled or interpolated;
  - a weekday without a row is only a *candidate* gap, not a missing exchange session;
  - a ticker is never treated as an identity;
  - present-day classifications are never treated as history;
  - vendor ids are never mapped to internal `SecurityId` values.
- **Corporate actions:** the vendor-neutral `assess` never infers worthlessness from
  bankruptcy or delisting, zero proceeds from a missing field, completion from an
  announcement, payment from a scheduled date, or delivery from announced terms.
  Unsupported outcomes stay unsupported, consistent with the fail-closed accounting.
- **Timestamps:** no probe creates `KnownAt` values or labels a timestamp `ACTUAL`. A
  timestamp with an explicit offset is at most a candidate for a conservative bound,
  pending empirical verification. A fiscal period end is never an availability time.

## 7. Command line

```sh
uv run python -m equity_research.vendors.intrinio.cli list
uv run python -m equity_research.vendors.intrinio.cli describe prices.daily
uv run python -m equity_research.vendors.intrinio.cli plan prices.daily --param identifier=XYZ
uv run python -m equity_research.vendors.intrinio.cli run prices.daily --param identifier=XYZ   # still a dry run
uv run python -m equity_research.vendors.intrinio.cli analyze <run_id>                         # stored data only
uv run python -m equity_research.vendors.intrinio.cli compare pagination <run> <run> [--label L]
uv run python -m equity_research.vendors.intrinio.cli compare fundamentals <run> <run>
uv run python -m equity_research.vendors.intrinio.cli compare usage <before> <after> --between <run>...
uv run python -m equity_research.vendors.intrinio.cli evaluate --run <run> ... \
    [--compare-pagination L:<run>,<run>] [--compare-fundamentals <run>,<run>] \
    [--compare-usage <before>,<run>...,<after>] [--manual <private evidence.json>]
```

`compare` and `evaluate` write private reports and worksheets and print statuses only.

**Live execution** happens only with `run <probe> --live --max-requests N`. It also
requires:
- `N` between 1 and the probe's request cap;
- a valid, initialized private root, checked before the credential is read;
- `INTRINIO_API_KEY` in the environment.

Terminal output never prints vendor values. **Live mode has not been run.**

## 8. Future live-execution requirements

Before any live run (Phase 1D.2):
- the trial-readiness gates must be complete, including the Phase 1D.1C acceptance
  criteria and the trial plan;
- the activation decision is the owner's;
- the budget must be sized against the account's quota;
- the applicable Terms must be confirmed at registration.

## 9. Limitations and open vendor questions

- **Untested against the real API:** all behaviour is checked against synthetic
  responses. Real error bodies, timestamp formats, ordering and paging limits may
  differ.
- **Undocumented conventions:** split-ratio direction, adjustment-date convention,
  cumulative factor, dividend amount basis, datetime formats and timezones, restatement
  retention, ticker-change identity, and whether a 404 means an unknown identifier or
  an unknown endpoint.
- **Entitlement:** a documented endpoint does not establish that a subscription may
  call it. A 403 is an entitlement result.
- **No documented field** for acquisition consideration, spinoffs, successor
  identifiers or terminal proceeds; these remain unsupported.
- **Supplied evidence:** merger boundaries and listing periods are inputs from
  independent sources; their accuracy bounds the conclusions. No boundary, venue or
  consideration is inferred from prices.
- **Usage accounting:** what the vendor counts per request, the unit of its limit and its
  reset window are undocumented; the usage comparison reports local and vendor counts
  separately rather than reconciling them.
- **Transport limits:** the socket timeout and elapsed-time budget do not interrupt a
  single read that keeps receiving data slowly (see section 3). Credential-echo
  detection covers the known key's raw, URL-encoded and JSON-escaped forms only.
- **Integrity limits:** hashes and manifest checks detect accidental corruption and
  inconsistent artifacts, not coordinated modification of data and manifest.
- **Storage checks** are point-in-time (see `docs/private_data_management.md`).
