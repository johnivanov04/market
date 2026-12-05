# Phase 1C integration review

Status: **complete**. Cumulative review of Phases 1C.1–1C.3C before merging `phase-1`
into `main`.
Everything here is verified on **synthetic data only**. Nothing in Phase 1C establishes
real-data support, a backtester, a validated strategy or production readiness.

## Implemented components

| Layer | Package | Document |
|---|---|---|
| Frozen research contracts (Phase 1A, amended 2026-12-01) | `equity_research.config` | `research_contract.md`, `universe_contract.md`, `time_and_execution_contract.md`, `research_contract_amendments.md` |
| Exchange calendar and causal timing (1C.1) | `equity_research.calendar` | `calendar_and_timing.md` |
| Permanent identities and bitemporal reference records (1C.2) | `equity_research.security` | `security_identity_and_temporal_records.md` |
| Exact accounting: trades, costs, splits, valuation (1C.3A) | `equity_research.accounting` | `portfolio_accounting.md` |
| Ordinary USD cash dividends (1C.3B) | `equity_research.accounting` | `portfolio_accounting.md` |
| Acquisitions, spinoffs, terminal outcomes, deferred consideration (1C.3C) | `equity_research.accounting` | `corporate_actions.md` |

**Dependency direction.** `config` ← `calendar` ← `security` ← `accounting`. There are no
cycles, and no layer imports a later one.
- The accounting layer uses `calendar` only for UTC instant normalization, and `config`
  only for the cost scenarios.
- It never imports `KnownAt` or the availability rule, so economic accounting cannot
  decide what a strategy knew.

**One implementation per key rule:**
- UTC normalization and DST rejection: `calendar.instants.utc_instant`. Accounting wraps it.
- Causal availability: `calendar.is_available`. The reference store calls it unchanged.
- Exact numbers: `accounting.numbers`. Floats are rejected everywhere in accounting.
  Configured costs (stored as floats) are converted once, through `scenario_bps`.

**Deliberate duplication.** The same-timestamp overlap and lifecycle rules are checked twice:
- on admission, in `ledger._check_admissible`;
- for direct construction, in `state._check_history`.

The second check is defence in depth: a 1C.3C mutation showed it still rejects overlaps
when the first is removed. Both are tested, so they cannot drift apart silently.

## Frozen research contracts

Verified against `configs/phase1/base.yaml` and the committed contracts. Since Phase
1C.1, neither `base.yaml` nor the config package has changed. The contracts' only change
is the documentation clarification AMD-2026-12-03-E (below).

| Contract item | Value |
|---|---|
| Universe | `INITIAL_UNIVERSE_V2`: US major-exchange common operating-company equity |
| Exclusions | ADR, closed-end fund, ETF/ETP, OTC-only, preferred, right, SPAC, unit, warrant |
| Minimum price | $5 on the signal session's historically unadjusted close |
| Liquidity | $20,000,000 median daily dollar volume over 60 sessions, ending with and including the signal session |
| History | 252 sessions strictly before the signal session |
| Universe size | At most 1,000 |
| Observation rules | Every observation must be known by the decision timestamp; no truncation, extension or substitution |
| Strategy | Long only, gross exposure ≤ 1.0 |
| Timing | Weekly signal after the close of the week's final regular session; execution at the next regular session open |
| Target | Fixed 5-session target from the execution open |
| Costs | Base 10 bps, stress 20 bps, diagnostic 0 bps |
| Holdout | `unset` |

`INITIAL_UNIVERSE_V1`'s hash, recomputed with the Phase 1A code itself, is
`52446149…536e`. That equals the pinned value. Its serialization test passes.

**Accounting and the contracts.** The accounting layer reads costs from the configuration
and never redefines them. It does not touch the universe, timing or target. Its
conventions agree with the contracts:
- a purchase at the ex-date open does not earn that dividend;
- trades at a timestamp come after that timestamp's mandatory actions;
- long-only and no-leverage are enforced by rejecting oversales and negative cash.

**Contract clarification (AMD-2026-12-03-E).** The "Signal time" row of the "Four distinct
times" table in `time_and_execution_contract.md` read "known_at <= signal time". Amendment A
had superseded only the "Signal timestamp" sentence, so the row was left behind. AMD-2026-12-03-E
now supersedes the row explicitly with the per-basis rule at the actual decision timestamp:
- `ACTUAL`: `<=`;
- `CONSERVATIVE_BOUND`: `<`;
- `ESTIMATED` and missing: never eligible.

The close does not prove that any observation has arrived. The code already implemented this
rule, so nothing in code, configuration or behavior changed.

## Cross-component guarantees (verified by integration tests)

`tests/integration/` adds 42 tests. Each crosses at least two layers.

- **`test_timing_reference_integration.py`**: canonical timing → decision timestamp →
  reference queries.
  - The effective date and the knowledge cutoff are both applied. A ticker change
    announced before the decision but effective on the execution date does not apply on
    the signal date.
  - A reused ticker never merges two permanent identities.
  - A classification correction published after the decision changes nothing at it.
    Removing every record unavailable at the decision changes no result.
  - Availability exactly at the decision:
    - `ACTUAL` is eligible;
    - `CONSERVATIVE_BOUND` is not;
    - `ESTIMATED` never is.

    A parametrized test shows that the calendar layer (a closing price) and the reference
    layer (a fact) give the same answer at −1 µs, 0 and +1 µs for every basis.
  - Schedule changes:
    - a scheduled Monday holiday moves execution legitimately;
    - an unscheduled closure before execution, or of the signal session itself, raises;
    - an `UNVERIFIED` schedule fails closed.

    Neither signal nor execution is ever shifted.
- **`test_accounting_end_to_end.py`**: the worked example below.
  - Timestamps come from calendar sessions, and the cost from the base scenario.
  - Positions are keyed by identities resolved from tickers, across a ticker change.
- **`test_failure_paths_integration.py`**:
  - forward and reverse identity ambiguity block price attachment;
  - unresolved-outcome propagation;
  - missing or stale successor and child marks;
  - atomic failure of overlapping simultaneous actions, including on successors and children;
  - later reference corrections and later economic events cannot alter an earlier decision
    or fund an earlier trade.

Eight cross-layer mutations were run against `tests/integration/`. Each was caught, and every
source file was restored and hash-verified.

| Mutation | Tests failing |
|---|---|
| `CONSERVATIVE_BOUND` eligible at equality | 2 |
| Reference store ignores the knowledge cutoff | 7 |
| Execution shifted past an unscheduled closure | 1 |
| One-way identity resolution | 1 |
| Receivables fund purchases | 1 |
| Unresolved claim valued from marks | 3 |
| Valuation before `as_of` | 2 |
| Unmarked holdings dropped | 1 |

### End-to-end worked example (hand-calculated)

Start: $2,000 cash. Security A has ticker `AAA`, which becomes `AAZ` on 2026-10-15. The
signal is on Fri 2026-10-09, and execution at Mon 2026-10-12 09:30 ET.

| Step | Event | Cash | Holdings | Dividend receivable | Consideration receivable | NAV |
|---|---|---|---|---|---|---|
| A | Buy 100 A at $10; cost 100 × 10 × 10 bps = $1 | 999 | 100 A × $10 = 1,000 | 0 | 0 | 1,999 |
| B | $1/share entitlement; ex-mark $9 | 999 | 100 × $9 = 900 | 100 | 0 | 1,999 |
| C | 2-for-1 split; theoretical mark $4.50 | 999 | 200 × $4.50 = 900 | 100 | 0 | 1,999 |
| D | Acquisition of A by B: 0.5 B + $1 deferred per A share; B at $7 | 999 | 100 B × $7 = 700 | 100 | 200 | 1,999 |
| E | Dividend paid | 1,099 | 700 | 0 | 200 | 1,999 |
| F | Consideration settled | 1,299 | 700 | 0 | 0 | 1,999 |

**Verified in addition:**
- The cost is charged exactly once, and only the $1 cost leaves the portfolio
  (2,000 → 1,999). Mandatory events charge nothing.
- The dividend record (100 shares, $100) survives the split and the acquisition.
- A is extinguished and cannot be bought again.
- A $1,191.19 purchase fails with $1,099 cash and $200 owed. It succeeds after settlement.
- Earlier states are unchanged, and replay (event by event, batched, or batched in reverse
  listing order) is identical.

## Economic time vs. knowledge time

| Time | Where it lives | What it is not |
|---|---|---|
| Knowledge time | `KnownAt` on reference records and observations | Not an effective date; never inferred from one |
| Decision | Explicit `ObservationTiming.decision_timestamp` | Never defaulted to the close |
| Effective (economic) time | `executed_at`, `entitled_at`, `paid_at`, `effective_at`, `settled_at`; `EffectiveInterval` dates | Not evidence that anything was known then |
| Valuation | `value_portfolio(valued_at)`, `Mark.observed_at` | Not a feature: a mark at T is not thereby known at T |

**Enforced in Phase 1C:**
- per-basis availability against an explicit decision, identically in both layers;
- knowledge-first reference resolution: unavailable corrections cannot alter results;
- a decision strictly before execution, with closures never shifting either;
- events applied only in time order: a later payment or settlement cannot fund an earlier
  trade (`OutOfOrderEventError`), and a state cannot be valued before its `as_of`;
- receivables never spendable;
- no complete NAV while a held claim is unresolved;
- late evidence of an earlier event is rejected rather than applied as a later event.
  Correct handling requires a rebuild.

**Not established yet, and owned by future layers:**
- **Event selection and backtesting.** Apply events only through the accounting boundary.
  Choose events for a portfolio's ownership history. Never pass accounting records or
  marks into features. Rebuild the sequence when corrected events arrive.
- **Ingestion.**
  - Honest `KnownAt` bases.
  - `KnownAt` for announcements: dividend and corporate-action announcements are not yet
    connected to it.
  - Normalization of economic actions.
- **Reporting.** Never silently omit periods without a complete NAV, or unresolved
  scheduling events.

End-to-end backtest causality is **not** established. Phase 1C provides components whose
causal rules are tested in isolation and across layer boundaries.

## Remaining limitations

| Limitation | Classification |
|---|---|
| Real exchange-calendar sessions and closure-announcement provenance | Future vendor evidence |
| Vendor-specific `KnownAt` evidence (does `ACTUAL` really mean receipt time?) | Future vendor evidence |
| Point-in-time classification coverage (instrument, vehicle, venue, listing) | Future vendor evidence |
| Price-series identity continuity; vendor re-keying | Later phase (price ingestion), plus vendor evidence |
| Economic-action normalization and deduplication (one action, one ID) | Later phase (ingestion) |
| Partially known consideration | Acceptable deferral: unrepresentable here; ingestion must quarantine it |
| Deferred stock delivery; cash-in-lieu | Acceptable deferral (unresolved until delivery; fractional shares kept exactly) |
| Complex distribution entitlement rules (specials, due bills, withholding) | Acceptable deferral |
| Event selection for portfolio initialization | Later phase (backtester) |
| Rebuilding history after corrected economic events | Later phase (backtester) |
| Settlement cycles, broker buying power | Acceptable deferral (trade-date convention; no broker in Phase 1) |
| Reporting of unresolved periods | Later phase (reporting) |
| Data-quality and coverage validation | Future vendor evidence (data-coverage audit) |
| Label treatment of terminal outcomes and unresolved claims inside a 5-session window | Later phase (labels): must not silently drop delisted names |
| Universe open questions (venue list, tie-breaking, missing observations) | Later phase (already recorded in `universe_contract.md`) |
| Scaling of full-history revalidation and reference scans (below) | Required performance engineering before full-scale historical backtests |

**None of these blocks merging the synthetic infrastructure.**

**Assumptions requiring empirical validation:**
- that vendors supply dated reference histories with honest knowledge times;
- that corporate actions can be normalized to the supported mandatory forms with
  reliable effective boundaries and payment evidence;
- that flat basis-point costs are adequate as an initial assumption;
- that weekly decisions can be made before the next open with the required data
  actually received.

## Performance (synthetic; Apple M4 Pro, Python 3.12, single run, approximate)

| Experiment | Result |
|---|---|
| Trades only, 50 securities | 1k events: 71 µs/event. 20k events: 370 µs/event (7.4 s in total) |
| Dividend lifecycles (entitle + pay) | 1,000 dividends: 0.65 ms/event. 2,000 dividends: 1.28 ms/event (5.1 s) |
| Extinguishing acquisitions | 100: 1.2 ms/event. 400: 17 ms/event. 800: 66 ms/event (53 s) |
| Reference store, two-way identity query | 1k records: 1.3 ms. 10k: 13 ms. 50k: 69 ms |
| Rational denominators | Bounded: 2,000 buys with fractional quantities stay near 140 bits; 40 random splits stay near 10 bits |

**Causes:**
- Every `apply_event` builds a new `PortfolioState` and revalidates the whole recorded
  history:
  - it copies `applied_event_ids`;
  - it re-checks every dividend and action record;
  - `_check_lifecycle_windows` compares each extinguishment or claim window with every record.

  Total work therefore grows about quadratically with the number of events, and cubically
  with the number of terminal records.
- Reference queries scan every record.

These are synthetic measurements; real-data volumes were not measured. A multi-decade
weekly backtest over about 1,000 names could reach hundreds of thousands of events and
thousands of terminal records. At these rates it would be impractically slow.

**Requirements for future performance engineering, before full-scale historical backtests:**
1. Ledger-produced states must avoid revalidating the whole recorded history on every
   event, while keeping direct construction fully validated:
   - `applied_event_ids` copying;
   - dividend and action re-checks;
   - lifecycle-window comparisons.
2. Reference-data queries must avoid scanning every record.
3. Any redesign must keep exact arithmetic and preserve every current guarantee. The
   existing unit, property, mutation-checked integration and worked-example tests are the
   acceptance criteria.

Nothing was optimized in Phase 1C. No caching, indexing or alternative numerical
representation was introduced.

## Merge-readiness decision

No correctness defect was found in the cumulative review.
- **Frozen contracts:** intact, and V1's historical hash is unchanged.
- **Integration tests:** cross-layer guarantees hold and are mutation-checked.
- **Limitations:** each one is documented and classified.
- **Contract wording:** clarified by AMD-2026-12-03-E, with no change to behavior.
- **Performance:** measured limits are recorded as requirements for future performance
  engineering. They are not correctness defects of the synthetic infrastructure.
- **Final validation:**
  - 833 tests pass, under both the default and `ci` Hypothesis profiles;
  - Ruff lint and format checks, strict Pyright and `git diff --check` are clean.

**Decision: PHASE_1C_READY_TO_MERGE**, as synthetic, vendor-independent infrastructure. This
does not establish real-data support, a backtester, a validated strategy or production
readiness.
