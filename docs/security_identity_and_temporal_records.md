# Security identity and point-in-time reference records (Phase 1C.2)

Status: **implemented and tested on synthetic records only.** Package:
`equity_research.security`. There is no vendor data, no database, no cross-vendor
matching and no universe construction.

> **This infrastructure does not show that any vendor supplies enough history to populate
> it correctly.** Every guarantee below is about how records are *interpreted*. Whether
> real sources provide dated tickers, venues, classifications and knowledge times is an
> empirical vendor question (see `docs/vendor_evaluation.md`, which was assessed against
> `INITIAL_UNIVERSE_V1` and must be reassessed against V2).

## Identity model

| Concept | Type | Meaning |
|---|---|---|
| Security | `SecurityId` | This project's permanent ID of **one individual economic security or instrument**: a common or preferred share class, a depositary receipt, a warrant, a right, a unit or a fund share. Not only common stock. Supplied explicitly; never derived from a ticker, name or vendor ID; never reused |
| Issuer | `IssuerId` | An economic issuer. Several securities (share classes, warrants, units) can share one, through dated `IssuerFact` assertions |
| Ticker | `str` in a `SymbolNamespace` | A symbol that is unique only within its namespace at a point in time. **Not identity** |
| Vendor identifier | `VendorSecurityId(namespace, value)` | Evidence linking source records to a `SecurityId`. Scoped to its `VendorNamespace`; the same string in another namespace is unrelated. Not assumed to be permanent or correct |
| Venue | `VenueId` | A listing venue code (e.g. an ISO 10383 MIC), used as supplied |
| Source | `SourceId` | Vendor plus product/table. Part of every record's provenance |

Consequences:
- An unchanged ticker does not prove continuity of identity.
- A ticker change is a new dated `TickerFact` for the *same* `SecurityId`.
- A merger or acquisition never fuses two `SecurityId`s. The target gets a
  `NOT_TRADING` listing status; its history remains queryable.
- No entity resolution exists. A link between a vendor identifier and a `SecurityId`
  exists only if some source asserts it.

## Effective time vs. knowledge time

Every `Assertion` has:

| Field | Meaning | Representation |
|---|---|---|
| `effective: EffectiveInterval` | When the fact applies | **Exchange-local (America/New_York) calendar dates**, half-open `[start, end)` |
| `known_at: KnownAt` | When the assertion became available to the intended data consumer | Aware timestamp plus availability basis (calendar layer) |
| `provenance: Provenance` | `source`, `source_record_id`, `snapshot_id` | All three required |

- Effective dates are compared only with effective dates, and knowledge timestamps only
  with decision timestamps. A date is never converted to "midnight UTC".
- `end = None` is an **open-ended assertion**: the source asserted no end. It does not
  prove the fact holds forever. Empty and inverted intervals are rejected.
- Knowledge time is independent of effective time. A ticker change announced on
  2026-03-02 and effective on 2026-06-01 is known before it is effective. Nothing
  requires `effective.start <= known_at`.
- `KnownAt.observed_at` can hold the announcement's own time. That is distinct from the
  knowledge time (the consumer received it) and from the effective date (when the change
  applies).
- **Effective dates are date-granular.** They cannot establish validity within a day: a
  change "effective 2026-06-09" is taken to hold for the whole of that exchange-local
  date. Future ingestion of changes whose intraday timing is ambiguous, for example a
  mid-session symbol change, must fail closed or use a separately justified
  normalization policy. Intraday effective time is not supported.
- Eligibility reuses `equity_research.calendar.is_available` unchanged:
  - `ACTUAL`: eligible iff `known_at <= decision`;
  - `CONSERVATIVE_BOUND`: eligible iff `known_at < decision`;
  - `ESTIMATED` and missing: never eligible.

## Revision and supersession policy

Records are never edited or overwritten. A store holds:
- `Assertion(record_id, fact, effective, known_at, provenance, supersedes=())`;
- `Retraction(record_id, retracts, known_at, provenance)`.

**Resolution of a query `(on, decision)`, in this order:**
1. **Knowledge filter first.** Keep only records eligible at `decision`.
2. **Withdrawals.** Remove assertions superseded or retracted by an **eligible** record. A
   revision that is not eligible at `decision` has no effect: not a later publication, not
   a `CONSERVATIVE_BOUND` equal to `decision`, and never an `ESTIMATED` record.
3. **Effective filter.** Keep assertions whose interval contains `on`.
4. **Agreement.** Group the remaining assertions by asserted value.

The newest row is never assumed correct, and insertion order is irrelevant.

### Supersession is full withdrawal

Superseding or retracting an assertion withdraws **all** of it, from the revision's
availability onwards. Nothing truncates an interval, keeps fragments of a withdrawn
assertion, or infers that it remains partly true. Three different situations use this one
mechanism differently:

| Situation | Representation | Example |
|---|---|---|
| **A. Full-record withdrawal**: the assertion was wrong in its entirety | `Retraction` naming it, or a superseding assertion with the corrected content | An instrument type that was never true |
| **B. Economic transition**: the old value really held until some date, and a new value holds after it | **Close-and-replace**: (1) a closing replacement that supersedes the open-ended record with the **same value** and a closed interval `[start, change)`; (2) a separate new assertion `[change, …)` that supersedes **nothing** | SPAC → operating company on 2026-03-02; ticker OLD → NEW |
| **C. Retroactive correction of an interval**: the recorded dates were wrong | A superseding assertion with the corrected interval | The assignment really began on Feb 1, not Jan 1 |

**Interval-preservation convention.** A transition must not be encoded as "the new value
supersedes the old open-ended record". That withdraws the old record entirely, so dates
before the change lose their history at later decisions. The result is
`NoEligibleInformation`: fail-closed, never false, but lossy. A test records this
behaviour. Ingestion must emit close-and-replace pairs for transitions.

**Coordinated availability.** The two records of a transition should carry the same
`known_at`. If only part of a pair is eligible, results fail closed and never silently
mislead:
- only the new value eligible: old and new overlap, so the result is a `Conflict`;
- only the closing replacement eligible: `NoEligibleInformation` after the change date.

### Revision scopes

A superseding assertion must come from the **same source** as its targets, be the **same
kind of fact**, and share a **revision scope** with each target (`revision_scopes`,
`in_revision_scope`):

| Fact | Revision scope (shared with the target) | Allows | Forbids |
|---|---|---|---|
| `TickerFact` | same namespace **and** (same security **or** same symbol) | correcting a security's symbol; re-mapping a symbol to another security | other namespaces; changing security and symbol at once |
| `VendorIdFact` | same vendor identifier (including namespace), **or** same security within the same vendor namespace | re-mapping an identifier to another security; correcting a security's identifier value | other vendor namespaces; changing both identifier and security |
| `IssuerFact`, `ListingStatusFact`, `ListingVenueFact`, `InstrumentTypeFact`, `VehicleTypeFact` | same security | correcting the value | revising another security's record |

A `Retraction` names its targets explicitly and requires only the same source. Cross-source
revisions are rejected, because no vendor-priority policy exists.

### Availability ordering of revisions

A revision is rejected only if it is **provably** available before its target
(`provably_available_before`). That requires the revision's timestamp to be an upper
bound (`ACTUAL` or `CONSERVATIVE_BOUND`) and the target's to be exact (`ACTUAL`), with the
revision earlier. A bound or estimate on the target, or an estimate on the revision, proves
nothing about order and is not compared as if it were an actual time. Causal correctness
does not depend on this check, because the knowledge filter governs every query. It is a
data-quality guard.

**Chains with mixed bases.** Withdrawal is **not transitive** through records that are not
eligible. Take A ← B ← C, with B a `CONSERVATIVE_BOUND` at `T` and C `ACTUAL` at `T`. At
`T`, C withdraws only B, which was not visible anyway, so A remains, and A and C yield an
explicit `Conflict`. Inferring that C also withdraws A would assume knowledge of B that is
not established at `T`. Ingestion should therefore make a correction **name every
assertion it replaces**. Then the chain resolves cleanly at `T`, and a test shows both
behaviours.

### Other structural rules

Violations raise `InvalidReferenceDataError`:
- record IDs are unique;
- revision targets exist and are assertions;
- revision links are acyclic.

**`RecordId` vs. `source_record_id`.** `RecordId` is this store's internal, unique identity
of one assertion or retraction. `Provenance.source_record_id` is the source's own key. It
may legitimately repeat across sources, across snapshots, and across several facts
derived from one source row, so it is not required to be unique.

## Results: resolved, missing, conflicting, ambiguous identity

Every directional query returns one of three results. `require_resolved()` turns them into
a value or a typed error. Identity resolution adds a fourth result, `AmbiguousIdentity`
(see below).

| Result | When | `require_resolved` |
|---|---|---|
| `Resolved(value, support)` | All current assertions covering `on` agree. `support` keeps every one, with provenance | the value |
| `NoEligibleInformation()` | Nothing current covers `on` | `NoEligibleInformationError` |
| `Conflict(candidates)` | Current assertions disagree. Every candidate and its support is kept; nothing is chosen | `UnresolvedIdentityError` for competing `SecurityId`s, otherwise `ConflictingAssertionsError` |

- **Equivalence.** Assertions are equivalent at a query when they are the same kind of
  fact with an **equal asserted value**, and both are current and cover `on`. Source,
  snapshot and interval may differ. They then resolve together, and all their provenance
  is kept.
- **Unknown values.** `InstrumentType.UNKNOWN` and `VehicleType.UNKNOWN` are values. An
  `UNKNOWN` assertion next to a known one is a conflict. Unknown is never "common equity"
  or "operating company".
- **Missing information is never evidence.** It never means delisted, ineligible, or of
  any type. A classification asserted only from 2026 says nothing about 2019.
- **Integrity audit.** `ReferenceStore.conflicts(decision)` reports, using only
  assertions current at `decision`, every pair that gives different values to the same
  key on overlapping dates:
  - a ticker in a namespace held by several securities;
  - a security with several tickers in one namespace;
  - a vendor ID mapped to several securities;
  - a security with several IDs in one vendor namespace;
  - issuer, listing status, venue, instrument type or vehicle type conflicts.

  These are *unresolved history*, not structural errors. A conflict that appears only in
  later data cannot change an earlier audit or query.

### Identity mapping vs. directional attribute lookup

The directional lookups answer **one-way attribute questions**:
- `security_for_ticker`: which securities does this symbol point to?
- `ticker_of`: which symbols does this security have?
- `security_for_vendor_id` and `vendor_id_of`, likewise for vendor identifiers.

Each is correct as a one-way assertion, but **not** a verified identity mapping. For
example, `ticker_of(S1)` is `Resolved("ABC")` even while `ABC` also points to `S2`.

To map an identifier to a security, which is what market-data ingestion needs, use
`resolve_ticker_identity(namespace, symbol, …)` / `resolve_vendor_identity(vendor_id, …)`
with `require_identity(...)`. These resolve **only if both directions agree**: the
identifier maps to exactly one security, and that security has exactly that one
identifier in the namespace on that date. Otherwise they return `AmbiguousIdentity`, with
the forward result and every candidate's reverse result attached, and
`require_identity` raises `UnresolvedIdentityError`.

This agrees exactly with the audit: an identity is ambiguous on date `d` at decision `D`
iff `conflicts(D)` contains a "ticker assigned to several securities" or "security has
several tickers in one namespace" finding (or the vendor-ID equivalents) whose overlap
contains `d`. A property test checks this for tickers. Vendor identifiers use the same
code path and are covered by example tests. Uniqueness is required only **within** a
namespace; the same string in different namespaces is never ambiguous.

## Classification: instrument vs. vehicle

Two independent dated dimensions, because the categories are not mutually exclusive:

- **`InstrumentType`**: what the instrument is. `COMMON_EQUITY`, `PREFERRED_EQUITY`,
  `DEPOSITARY_RECEIPT`, `FUND_SHARE`, `EXCHANGE_TRADED_NOTE`, `WARRANT`, `RIGHT`, `UNIT`,
  `UNKNOWN`.
- **`VehicleType`**: what issued it. `OPERATING_COMPANY`,
  `SPECIAL_PURPOSE_ACQUISITION_COMPANY`, `EXCHANGE_TRADED_PRODUCT`, `CLOSED_END_FUND`,
  `UNKNOWN`.

Examples: a SPAC's shares are `(COMMON_EQUITY, SPAC)`, its warrants `(WARRANT, SPAC)`
and its units `(UNIT, SPAC)`. An ETF is `(FUND_SHARE, EXCHANGE_TRADED_PRODUCT)`; an ETN is
`(EXCHANGE_TRADED_NOTE, EXCHANGE_TRADED_PRODUCT)`. A de-SPAC changes only the vehicle
type, on its effective date.

Listing status (`EXCHANGE_LISTED`, `OTC_ONLY`, `NOT_TRADING`) and primary listing venue
are separate facts.

**Intended mapping to `INITIAL_UNIVERSE_V2` exclusions** (*not implemented*; the universe
is Phase-1 work still to come):

| Exclusion | Source in this model |
|---|---|
| ADR | instrument `DEPOSITARY_RECEIPT` |
| preferred, warrant, right, unit | the corresponding instrument types |
| ETF/ETP | vehicle `EXCHANGE_TRADED_PRODUCT` |
| closed-end fund | vehicle `CLOSED_END_FUND` |
| SPAC | vehicle `SPECIAL_PURPOSE_ACQUISITION_COMPANY` |
| OTC-only | listing status `OTC_ONLY` |
| major U.S. exchange | listing venue (venue list still open) |

## Worked examples (synthetic; all in tests)

1. **Ticker reuse.**
   - `ABC` → `S1` on `[2020-01-01, 2022-03-01)`; `ABC` → `S2` from 2023-05-01.
   - Lookups return `S1` in 2021, `S2` in 2024, and `NoEligibleInformation` in the 2022
     gap.
   - There are no conflicts, and `S1 != S2`.
2. **Ticker change.**
   - `S1` is `OLD` on `[2019-01-01, 2022-06-09)` and `NEW` from 2022-06-09.
   - Both symbols resolve to `S1` on their own dates. `OLD` on 2022-06-09 has no
     information.
3. **Delayed classification correction.**
   - `S1` is asserted as a SPAC vehicle, open-ended, from 2025.
   - The business combination closes on 2026-03-02, but the source publishes the
     reclassification only on 2026-03-10.
   - A query for 2026-03-05 with a 2026-03-05 decision sees SPAC. With a 2026-03-11
     decision it sees `OPERATING_COMPANY`. The instrument type stays `COMMON_EQUITY`
     throughout.
4. **Later correction of an open-ended interval** (the leakage regression).
   - 2026-01-01: `ABC` → `S1`, open-ended.
   - 2026-06-04: a correction supersedes it with `[2026-01-01, 2026-06-01)`.
   - A query for 2026-06-02 with a 2026-06-02 decision resolves to `S1`, supported by
     the original. The future correction is invisible.
   - The same query with a 2026-06-05 decision returns `NoEligibleInformation`.
   - Both records are retained.

## Guarantees enforced by code

- Typed, validated, immutable identities, facts, intervals, provenance, records and
  stores. The store owns a copy of its input.
- Half-open, date-granular effective intervals. Empty, inverted and timestamp-typed bounds
  are rejected.
- Knowledge eligibility uses the calendar layer's rules, applied **before** any
  supersession or retraction. Records that are not eligible, `ESTIMATED` ones included,
  withdraw nothing.
- Revisions are confined to the same source, the same fact kind and a shared revision
  scope. The availability-ordering check never treats bounds or estimates as actual times.
- No winner is ever picked by insertion order, recency or source.
- Conflicts, missing data and ambiguous identity are explicit result types.
  Identity-resolution results are consistent with the identity audit.
- Every record carries source, source record ID and snapshot ID.

Hypothesis properties check that:
- input order is irrelevant;
- adding records unavailable at a decision cannot change results at that decision;
- changing future corrections cannot change earlier results;
- a constructed eligible assertion is never suppressed by a constructed unavailable
  revision, whether that revision is a superseding assertion or a retraction, and
  whatever its basis;
- ticker reuse never merges identities;
- identity resolution agrees with the audit;
- timezone representation is irrelevant;
- mutating caller-owned input is isolated.

Mutation testing showed that each of these is caught: removing the knowledge filter,
taking withdrawals from unavailable revisions, dropping revision scopes, ignoring the
reverse identity direction, and comparing raw timestamps across bases.

## Still requires empirical vendor evidence

- Whether a source supplies **dated** ticker histories, venue histories, listing status
  and classifications at all. Current-only fields can populate only assertions
  effective from the snapshot date.
- Whether a source supplies real **knowledge times**, or only dates that must become
  `CONSERVATIVE_BOUND`s through a documented lag.
- Whether vendor identifiers are stable across that vendor's own snapshots.
- How corrections appear in a feed. In-place rewrites must be turned into superseding
  assertions by diffing snapshots in the ingestion layer. That layer must also:
  - encode economic transitions as close-and-replace pairs with coordinated `known_at`;
  - make corrections name every assertion they replace;
  - keep each revision within its source and revision scope.
- Intraday timing of reference-data changes. Effective dates are date-granular, so
  ambiguous intraday changes must fail closed in ingestion.
- Delisting reasons and terminal values are not modelled here.

## Future requirement: price-series identity continuity

Not implemented: there is no normalized price schema yet. Splice detection from price
movements is deliberately not attempted, because an unusual return does not prove a
splice. The future price-ingestion layer must enforce these invariants:
1. Every price row is keyed by `SecurityId`, resolved **point-in-time** from the row's
   source identifier through `resolve_vendor_identity` / `resolve_ticker_identity` and
   `require_identity`. The one-way lookups are not enough. `AmbiguousIdentity` or
   `NoEligibleInformation` blocks the row instead of guessing.
2. A source series that a vendor re-keys or "attaches" to a successor (for example a
   vendor that merges a predecessor's history into an acquirer) must be split back by
   effective date. No `SecurityId` may contain rows from dates when its identity
   assertions point elsewhere.
3. Row dates must fall inside the security's asserted listing history. Rows outside it
   are reported, not silently dropped or kept.
4. Every row records the snapshot and source record it came from.
