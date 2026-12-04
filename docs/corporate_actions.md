# Corporate actions and terminal outcomes (Phase 1C.3C)

Status: **implemented and tested on synthetic data only.** Module:
`equity_research.accounting.corporate_actions`, applied by the same ledger, state, ordering
and valuation as trades, splits and dividends (`docs/portfolio_accounting.md`). There is no
second ledger.

This is the last vendor-independent accounting stage before Phase 1D. It provides
**economically correct accounting for a small set of normalized, mandatory events**. It does
not detect corporate actions, normalize vendor data, estimate recoveries, or decide what a
strategy may know.

## Supported normalized actions

| Action | Terms | Effect on eligible holding `q` of the source security |
|---|---|---|
| `Acquisition`, cash | `cash_per_share`, `cash_timing` | position removed; `q × cash` credited at the boundary, or a receivable if deferred |
| `Acquisition`, stock | `successor_id`, `shares_per_share` | position removed; `q × ratio` successor shares added to any existing successor holding |
| `Acquisition`, mixed | both legs | both, from the same `q`, atomically |
| `Spinoff` | `child_id`, `child_shares_per_share` | parent kept; `q × ratio` child shares added |
| `ConfirmedWorthless` | — | position removed with **zero** consideration |
| `UnresolvedTerminalOutcome` | — | position kept, **frozen**; complete valuation blocked |

`ClaimResolution` later applies a supported outcome to an unresolved claim.
`ConsiderationSettlement` pays deferred acquisition cash.

Every action is mandatory and applies to long positions only. Cash, stock and mixed
acquisitions are **one** representation (`Acquisition` with a `Consideration`) applied by
one code path.

Fractional shares are kept exactly. They are never rounded away, and no cash-in-lieu is
invented. An event that actually requires cash-in-lieu is **unsupported** until a faithful
normalization and accounting policy exists.

## Identity and evidence

| Concept | Represented by | Role |
|---|---|---|
| Normalized economic action | `ActionId` plus `economic_terms` (kind, identity, securities, effective time, terms) | Compared by every lifecycle check |
| Accounting event | each event's `EventId` | Prevents re-applying one record; audit |
| Action evidence | `provenance` on the action terms | Kept on `ActionRecord.provenance` |
| Settlement evidence | `ConsiderationSettlement.provenance` | Kept as `ActionRecord.settlement_provenance` |

**Provenance is not identity.** A record of the same action from another source (same
`economic_terms`, different provenance) is a duplicate (`DuplicateCorporateActionError`),
and it may settle the same consideration. The same `ActionId` with different economic terms
is a `CorporateActionConflictError`.

**Validation.** Records are immutable and validated:
- timezone-aware timestamps;
- permanent `SecurityId`s, never tickers;
- exact amounts and ratios;
- cash consideration in USD only;
- successors and children distinct from the source.

**Upstream reconciliation.** One economic action under two `ActionId`s is two actions here.
Cross-vendor matching is upstream normalization and is not implemented.

## Consideration: at the boundary or deferred

- **`CashTiming.AT_EFFECTIVE`.** Cash is credited at the effective boundary. Use it only
  when the normalized event **establishes** that payment occurs there.
- **`CashTiming.DEFERRED`.** `q × cash_per_share` becomes an **outstanding consideration
  receivable**:
  - part of NAV at face value;
  - **never** spendable cash;
  - never written off by time.
- **`ConsiderationSettlement(event_id, action, settled_at, provenance, amount=None)`**
  credits exactly the recorded amount and marks the record settled. It requires:
  - a processed action (`UnknownCorporateActionError`);
  - matching economic terms (`CorporateActionConflictError`);
  - deferred cash (rejected at construction otherwise);
  - `settled_at` strictly after the effective time;
  - no earlier settlement (`DuplicateCorporateActionError`, whatever the event ID);
  - `amount`, if supplied (the portfolio's total actual receipt), equal to the receivable
    (`ConsiderationSettlementError`).

  Failures leave the state unchanged.

Announcement, expected closing and expected payment dates are **not** payments. Supply a
settlement only with evidence that the cash was actually paid.

**Stock consideration** is delivered at the boundary only. There are no stock-delivery
receivables: shares not yet delivered are never treated as owned. If delivery is deferred
or its terms are unresolved, supply an `UnresolvedTerminalOutcome` until delivery is
established, then resolve it.

## Acquisitions

The eligible quantity is the holding **immediately before discretionary trades at the
boundary**:
- a sale at the boundary is of a security that no longer exists, so it is rejected;
- a sale before the boundary simply reduces the eligible quantity.

**Effects:**
- the old position is removed once;
- consideration is computed once from the original quantity: cash immediately or as a
  receivable, and successor shares added exactly;
- no trading cost is charged;
- unrelated holdings, cash and earned dividend receivables are untouched.

**Extinguishment is permanent.** The target is recorded in `terminated_securities`, and no
later event may buy it, split it, entitle it to a dividend, acquire it again, or deliver
shares into it (`TerminatedSecurityError`). Payments of its **earlier** dividends and
settlement of its consideration still work.

**Identities and marks.** The acquired and acquiring securities remain distinct
`SecurityId`s; historical price series are never merged. After a stock acquisition the
successor needs its own mark (`MissingMarkError` otherwise). The target's old price is
irrelevant.

## Spinoffs

- **Parent:** quantity unchanged.
- **Child:** shares are added to any existing child holding, exactly, fractions included.
- **No cost and no prices:** no cash, no trading cost, and no parent or child price is
  manufactured. Both need actual marks.
- **Boundary trades:** the entitlement is captured before same-timestamp trades. A sale of
  the parent at the boundary keeps the child shares; a purchase at the boundary does not
  receive any.
- **Universe eligibility:** a child received economically is **not** thereby eligible for
  `INITIAL_UNIVERSE_V2` or for new discretionary purchases. Universe eligibility and any
  forced-disposition policy are deferred to the backtester.
- **Unsupported:** deferred child delivery, cost-basis allocation, taxes, optional
  distributions and complex reorganizations.

## Terminal outcomes

These must be distinguished:

| | Situation | Accounting |
|---|---|---|
| A | Listing, venue or trading-status change, suspension, missing prices, discontinued ticker or vendor record, with **no** established terminal economic event | **Not an accounting event.** The shares stay owned; valuation needs a real mark (`MissingMarkError`), never a zero or a last price |
| B | Known terminal consideration | `Acquisition` (cash, stock or mixed, at the boundary or deferred) |
| C | Confirmed extinguishment with zero recovery | `ConfirmedWorthless`, only on explicit normalized evidence that the claim is extinguished with nothing recovered |
| D | Terminal outcome established, consideration unknown | `UnresolvedTerminalOutcome` |
| E | An event whose known economics this model cannot represent faithfully (see *Partially known or unsupported consideration*) | **Not representable.** Normalization must reject or quarantine it and stop the affected accounting sequence |

Confirmed worthlessness is **never** inferred from a bankruptcy filing, delisting,
suspension, missing prices, a discontinued ticker, a missing vendor record or the last
observed price. Zero recovery is an explicit economic event, not a fabricated zero mark;
ordinary zero marks remain rejected.

**Unresolved claims (D).**
- **The claim is preserved.** The affected quantity stays in `positions`, frozen
  (`restricted_securities`).
- **No other event may change it.** Trades, splits, dividend entitlements and other actions
  on it raise `RestrictedSecurityError`. Only a `ClaimResolution` of that claim can.
- **No complete NAV.** `value_portfolio` raises `UnresolvedTerminalOutcomeError`, naming the
  security and the claim's `ActionId`, **even if a mark is supplied**. The claim is never
  valued at zero, at its last price, or through an ordinary mark, and no partial NAV is
  returned.
- **Unrelated balances survive:** cash, other positions and earned receivables are
  untouched.
- **No ownership, no claim.** If nothing is held, the outcome is a **security-level
  restriction**, not an economic claim. It is recorded with quantity 0 and is not in
  `unresolved_claims`.
  - It creates no asset and no loss.
  - It requires no mark for the security, and blocks no valuation of cash, other holdings
    or receivables.
  - It still prevents buying the security, while unrelated trading continues.
  - Resolving it records the outcome (status `RESOLVED`; the security is then
    extinguished) but credits nothing, since 0 × any consideration is 0.
- **Only a held claim blocks NAV.** A **material** claim (positive frozen holding) blocks
  complete NAV until its own resolution:
  - no ordinary mark bypasses it;
  - no unrelated dividend payment or consideration settlement removes it;
  - resolving one claim does not unblock another open one.

**Restriction vs. extinguishment.**
- **Restriction** (an unresolved claim) is potentially reversible: it ends only through
  resolution.
- **Extinguishment** (an acquisition or confirmed worthlessness) is permanent. No trade can
  reopen ownership.

## Partially known or unsupported consideration

An `Acquisition` asserts the **complete** consideration: every cash and stock leg, with
cash either paid at the boundary or deferred, and stock delivered at the boundary. An
`UnresolvedTerminalOutcome` asserts that **nothing** about the consideration is established
yet. Neither can express an outcome that is only partly known:

| Scenario | Faithful under this model? |
|---|---|
| Mixed deal: cash paid, stock delivery unresolved | **No** |
| Unconditional cash receivable known, stock consideration unresolved | **No** |
| Successor shares delivered, an additional cash component unknown | **No** |
| Fractional successor shares settled by cash-in-lieu | **No** (cash-in-lieu unsupported) |

Using a supported action for any of these would misstate the portfolio:
- an `Acquisition` with only the known leg would silently discard the unknown leg, and
  present an unsupported event as a fully resolved acquisition;
- an `UnresolvedTerminalOutcome` for the whole outcome is **not** faithful when some legs
  have already occurred and materially changed cash or ownership. It would hide cash or
  shares the portfolio actually has.

The accounting layer therefore guarantees only what it can:
- unknown consideration is never interpreted as zero, because `Consideration` must be
  positive and zero recovery requires `ConfirmedWorthless`;
- no speculative receivable is ever created, because an unresolved outcome creates none;
- established consideration cannot be counted twice. A target can be extinguished only
  once, so a "later leg" for it is rejected, and boundary cash can never be "settled".

It cannot tell that a supplied consideration is incomplete. That is a **normalization**
duty. A future normalization layer must:
- reject or quarantine such events;
- **stop the affected accounting sequence** pending a supported representation, rather
  than approximating it;
- ensure that affected research results are not reported as complete.

No partial-claim settlement system is implemented.

## Resolution of unresolved claims

`ClaimResolution(event_id, claim_id, outcome)` applies an `Acquisition` (cash, stock or
mixed; at the boundary or deferred) or a `ConfirmedWorthless` to the claim:
- it uses the claim's **recorded quantity**, which the frozen holding equals, never an
  invented new holding;
- the claim is marked `RESOLVED` (`resolved_by`), and the outcome is recorded under its own
  `ActionId` with `resolves` pointing back;
- the frozen position is replaced by the consideration, so the claim and its replacement
  are never both assets;
- it is atomic, resolves at most once (`DuplicateCorporateActionError`), and preserves
  unrelated balances.

**Rejected** (`ClaimResolutionError` or `UnknownCorporateActionError`):
- an unknown claim;
- a claim that is not an unresolved claim;
- an outcome for another security;
- an outcome that does **not take effect strictly after the claim**.

**A later resolution is not late evidence.** A genuine resolution occurs later in economic
time. Evidence that arrives late about an outcome that actually occurred **earlier** must
not be booked at a later timestamp. The accounting sequence has to be rebuilt from the
corrected economic events. No general replay or revision engine is implemented; such input
is rejected (out of order, or a resolution that is not later than its claim).

Accounting-time reconstruction is separate from strategy-time knowledge. Rebuilding the
economic history never makes the corrected facts available to earlier decisions.

## NAV reconciliation

```
NAV = cash
    + Σ quantity × mark            (held, unfrozen securities)
    + Σ outstanding dividend receivables
    + Σ outstanding cash-consideration receivables
```

- **Complete or nothing.** The identity holds only when every outcome is resolved and every
  required mark is supplied. Otherwise valuation raises; it never returns a partial NAV.
- **Explicit components:** `cash`, `holdings_value`, `receivables_value` and
  `consideration_value`.
- **Face value only for established cash.** Only explicitly established, unconditional cash
  consideration is a receivable at face value. No speculative recovery estimate is ever a
  receivable.
- **Receivables need no mark** and never fund trades. Receiving them changes cash, not NAV.
- **Earned dividend receivables survive** acquisitions, spinoffs and terminal events.
- **Neutrality is a test device, not a rule.** Exchange and spinoff neutrality hold under
  **explicitly supplied equivalent marks** in synthetic tests. Actual observed prices are
  never forced to satisfy it, and none is manufactured.

## Ordering and ambiguity

Ranks within one timestamp:

| Rank | Name | Events |
|---|---|---|
| 0 | `SPLIT` | splits |
| 1 | `CORPORATE_ACTION` | acquisitions, spinoffs, terminal outcomes, claim resolutions |
| 2 | `DIVIDEND_ENTITLEMENT` | dividend entitlements |
| 3 | `DIVIDEND_PAYMENT` | dividend payments |
| 4 | `CONSIDERATION_SETTLEMENT` | deferred consideration paid |
| 5 | `SELL` | cash-raising sells |
| 6 | `NET_DEBIT_SELL` | net-debit sells |
| 7 | `BUY` | buys |

Two new ranks were added: `CORPORATE_ACTION` and `CONSIDERATION_SETTLEMENT`.

- **Transformations before trades.** Mandatory transformations precede discretionary trades
  at their boundary.
- **Cash only rises, then only falls.** Boundary cash and settlements precede every
  cash-consuming event. Cash only rises through rank 5 and then only falls, so a complete
  batch's feasibility depends on its aggregate, never on event IDs.
- **Deferred receivables** never contribute to spendable cash.

**Overlap rule (fail closed).** At one timestamp, the **affected securities** of splits,
corporate actions, claim resolutions and dividend entitlements must not overlap:
- an action's affected securities include its source, its successor (for acquisitions)
  and its child (for spinoffs);
- a split or an entitlement affects its own security.

Rejected as `AmbiguousCorporateActionError` (or `AmbiguousSplitError` for two splits):
- an acquisition and a split, or an acquisition and a dividend entitlement, of one
  security;
- a spinoff and a dividend entitlement of the parent or the child;
- an acquisition into a successor that splits at that instant;
- an action whose created shares would be another action's base (e.g. a spun-off child
  acquired at the same instant);
- two acquisitions of one target;
- two acquisitions into one successor;
- any other overlapping set.

Actions on disjoint securities at one timestamp remain valid and are order- and
label-independent. No order is ever invented from event IDs.

**Payment-only events are outside the overlap rule.** Dividend payments and consideration
settlements pay fixed, earlier obligations and transform no ownership, so they never
conflict with same-time transformations. For example, an earned dividend may be paid at
the instant its security is acquired or confirmed worthless. Several distinct dividend
entitlements of one security at one timestamp also remain valid, as in 1C.3B.

**Incremental application cannot bypass the overlap rule.**
- What was applied at `as_of` is remembered: `splits_at_as_of`, and
  `transformed_at_as_of`, which is derived from the action records.
- A lower-ranked event after a higher-ranked one at the same timestamp is out of order.
- A directly constructed state with overlapping records is itself rejected, at any
  recorded timestamp (see *Direct state construction*).

The existing guarantees are preserved:
- chronological application and the cursor;
- event-ID and `ActionId` duplicate prevention;
- atomic batches;
- no negative cash or shares.

There is no general dependency graph.

## Sequential actions

Each action applies to the holdings at its own boundary. For example (all tested):
- A is acquired into B;
- B splits;
- B spins off C;
- B is acquired into D for stock plus deferred cash.

The results:
- quantities compound exactly;
- the split affects only the then-held B;
- C stays owned after B's extinguishment;
- the earlier dividend on A and the deferred cash for B survive until paid;
- A and B stay distinct identities, and neither can be bought again.

Transformations into an extinguished or frozen successor or child fail atomically
(`TerminatedSecurityError` or `RestrictedSecurityError`); so does a resolution whose
successor is inactive. Identities are never reactivated, and price series are never
combined.

## Direct state construction

`PortfolioState(..., corporate_actions=...)` checks **structural consistency**, not
authenticity.

| Check | Where |
|---|---|
| Records keyed by their own `ActionId` | state |
| Quantity ≥ 0; cash and share amounts derived exactly, never supplied | `ActionRecord` |
| Settlement metadata all set or all absent; only for deferred cash; strictly after the effective time | `ActionRecord` |
| `resolves` only on terminal outcomes; `resolved_by` only on unresolved claims | `ActionRecord` |
| No action or settlement after `as_of`; event IDs in `applied_event_ids` | state |
| Each lifecycle event ID used for one step only, across dividends and actions | state |
| Cursor consistent with steps at `as_of` | state |
| **At every recorded timestamp**, no overlapping corporate actions, and no dividend entitlement of a security affected by an action at that time; splits only at `as_of` | state |
| **No action or dividend entitlement involving a security after its extinguishment**, or while it was frozen by an unresolved claim (other than that claim's own outcome); later dividend payments and consideration settlements remain valid | state |
| No position in an extinguished security; each security extinguished at most once | state |
| A frozen holding equals its claim's quantity; one open claim per security | state |
| Claim and outcome links mutual, same security, same quantity, outcome strictly later | state |
| Caller collections copied; records immutable | all |

The checks at every recorded timestamp, and the rule against involving an extinguished or
frozen security, were added in the 1C.3C hardening pass. Before that, records that the
ledger would have rejected were accepted once `as_of` had moved past them.

**Cannot be verified without replaying history.** Only facts present in the state are
checked. Not checked:
- whether recorded eligible quantities equal the holdings at those times;
- split overlaps at past timestamps, since splits are not recorded;
- trades in a security after its extinguishment, since trades are not recorded;
- whether the recorded events happened at all.

## Causal information boundaries

- **Announced is not completed.** An acquisition announcement is not a completed
  acquisition, and announced terms are not realized consideration.
- **Nothing counts before it is applied.** Future payments and settlements do not increase
  present cash. Future transformations do not affect present holdings. A state including
  them cannot be valued earlier.
- **Outcomes are not earlier information.** Actual economic outcomes recorded here are
  never exposed as earlier strategy information. Announcement information must satisfy the
  existing `KnownAt` availability rules (`docs/calendar_and_timing.md`) before any strategy
  may use it.
- **Late evidence is not a later event.** Only a genuine economic resolution occurring
  later may be a `ClaimResolution`. Later evidence that an outcome happened **earlier**
  requires rebuilding the accounting sequence from the corrected events. Earlier states
  are immutable, and a later resolution never retroactively makes an earlier unresolved
  state valuable.
- **No silent omission in reporting.** The future research-reporting layer must not
  silently omit periods whose NAV was unavailable because of an unresolved claim, or
  report performance over them as complete.
- **No integration yet.** These events are not used for feature generation or model
  training.

## Upstream normalization responsibilities (future ingestion, not built)

- One `ActionId` per economic action across sources, with reconciled terms.
- Effective boundaries, cash timing (at the boundary or deferred) and actual payment
  evidence.
- Distinguishing listing-status changes (A) from terminal economic events (B–D), and
  supplying `ConfirmedWorthless` only on explicit evidence of zero recovery.
- Identifying unsupported mechanics (elections, contingent consideration, cash-in-lieu,
  due bills, deferred stock delivery) and **not** forcing them into this model.
- Selecting events for a portfolio's ownership history (see `docs/portfolio_accounting.md`).

## Worked examples (synthetic, verified by tests)

All start with 100 shares of SEC-001 and no cash unless stated.

1. **Cash acquisition at $25, paid at the boundary.**
   - Before: 100 × $25 = $2,500.
   - After: cash $2,500, no SEC-001. NAV $2,500.
2. **Stock acquisition, 100 old for 50 new** (0.5 SEC-002 per share).
   - After: 50 SEC-002, no cash.
   - With equivalent marks (SEC-001 $40, SEC-002 $80), NAV is $4,000 before and after.
3. **Mixed: $10 cash plus 0.25 SEC-002 per share.**
   - After: cash $1,000 and 25 SEC-002.
   - At SEC-002 $80: $1,000 + $2,000 = $3,000, which equals 100 × ($10 + 0.25 × $80).
4. **Spinoff, one SEC-003 per five SEC-001.**
   - After: 100 SEC-001 and 20 SEC-003.
   - At $50 before, and $45 / $25 after: $5,000 = $4,500 + $500.
5. **Deferred cash at $25, settled later.**

   | | Cash | Consideration receivable | NAV |
   |---|---|---|---|
   | At the boundary | $0 | $2,500 | $2,500 |
   | After settlement | $2,500 | $0 | $2,500 |

   A $250 purchase before settlement raises `InsufficientCashError`.
6. **Confirmed extinguishment, zero recovery.** Cash $1,000.
   - Before: 100 × $0.50 + $1,000 = $1,050.
   - After `ConfirmedWorthless`: no SEC-001, NAV $1,000. The loss comes only from the
     explicit event.
7. **Delisting with unknown terminal proceeds.** Cash $1,000; `UnresolvedTerminalOutcome`.
   - SEC-001 stays held but frozen.
   - `value_portfolio` raises `UnresolvedTerminalOutcomeError` naming SEC-001 and `UT-1`,
     even with a $0.40 last-price mark. No NAV is produced.

## Unsupported (fail explicitly or keep out of this model)

- shareholder elections, optional consideration, tender participation, proration;
- contingent consideration (CVRs, earnouts, escrow);
- complex reorganizations;
- deferred stock delivery (represent it as unresolved until delivery);
- cash-in-lieu and due bills;
- partial payments;
- taxes and cost basis;
- foreign currencies;
- automatic recovery estimates and write-offs;
- cross-vendor economic-action deduplication;
- short positions.

## Guarantees vs. assumptions

**Guaranteed by this layer** (and tested):
- exact consideration;
- one extinguishment per security;
- no reuse of an extinguished security;
- frozen unresolved holdings and a blocked NAV;
- deferred cash never spendable;
- settlement at most once and exactly;
- earned dividends preserved;
- fail-closed overlap;
- label- and order-independent valid batches;
- atomic failures;
- structural consistency of constructed states.

**Depends on future vendor evidence and normalization:**
- whether an event really is mandatory and supported;
- its effective boundary;
- whether cash is paid at the boundary or later;
- whether a payment actually happened;
- whether zero recovery is confirmed;
- that one economic action has exactly one `ActionId`.
