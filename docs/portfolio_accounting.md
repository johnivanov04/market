# Portfolio accounting (Phases 1C.3A–1C.3C)

Status: **implemented and tested on synthetic data only**. Phase 1C.3A covers cash,
positions, trades, costs, valuation, stock splits and event ordering, including a
hardening pass on same-timestamp ordering, temporal boundaries, settlement assumptions and
duplicate corporate actions. Phase 1C.3B adds **ordinary USD cash dividends**:
entitlement, receivables and payment. Phase 1C.3C adds **mandatory acquisitions (cash,
stock, mixed; immediate or deferred cash), spinoffs, confirmed worthlessness and
unresolved terminal outcomes**, documented in
[`docs/corporate_actions.md`](corporate_actions.md). Package: `equity_research.accounting`.

This layer is **accounting, not a backtester**. It applies already-determined simulated
fills, stock splits, cash-dividend events and corporate actions to an immutable portfolio
state, and values
that state from explicitly supplied prices. It does none of the following:
- generate orders or fills;
- model slippage, liquidity or partial fills;
- size or optimize positions;
- compute performance.

**Not supported:**
- shareholder elections, contingent consideration, complex reorganizations, deferred stock
  delivery and recovery estimates (see `docs/corporate_actions.md`);
- special-distribution entitlement rules, due bills, stock dividends, dividend
  withholding, foreign currencies, dividend reinvestment, partial payments,
  cancellations and unresolved recoveries;
- cash-in-lieu, cost basis, realized gains and taxes.

## Numerical representation

| Decision | Rule |
|---|---|
| Representation | Exact rationals (`fractions.Fraction`) for every quantity, price, cash amount and cost |
| Accepted inputs | `int`, finite `decimal.Decimal`, `Fraction`, each converted exactly |
| Rejected inputs | `float` (binary floating point is not exact), `bool`, strings, NaN, ±infinity |
| Rounding | **None** inside accounting. `to_decimal(value, quantum)` rounds half to even for presentation only. It is computed with exact integer arithmetic and is independent of the caller's `decimal` context. Its output must never be fed back as an exact amount |
| Fractional shares | Allowed as a research abstraction, never rounded or discarded. No broker is assumed to support them |
| Config basis points | `CostScenario.one_way_bps` is a float in the configuration. It is converted through its shortest decimal representation: `12.5` becomes exactly 25/2, and `0.1` becomes exactly 1/10, not the float's binary expansion |

**Why rationals instead of `Decimal`.** A 1-for-3 reverse split turns 100 shares into
100/3. A `Decimal` would have to round, which silently changes holdings, or fail, which
forbids a legitimate split. Rationals keep it exact. A split followed by its inverse
restores the original holding exactly. Reconciliation identities such as
`NAV = cash + Σ quantity × price` and "costs deducted exactly once" hold with exact
equality. Identical inputs give identical results, with no dependence on any decimal
context.

## Portfolio state

`PortfolioState(cash, positions, as_of, last_rank, applied_event_ids, splits_at_as_of,
dividends)`, immutable, created with `PortfolioState.initial(cash, as_of)`:
- `cash`: spendable USD, exact, never negative. There is no borrowing or leverage.
  Outstanding dividend receivables are **not** cash.
- `positions`: shares per `SecurityId`, **never per ticker**, each strictly positive.
  - A ticker change has no effect on a position.
  - Two share classes of one issuer are two `SecurityId`s, so two positions.
  - A position that reaches exactly zero is **removed**, never stored as zero.
- `as_of` and `last_rank`: the ordering cursor (see *Event ordering*).
- `applied_event_ids`: every event ever applied, used to reject duplicates.
- `splits_at_as_of`: securities already split at exactly `as_of`, used to reject an
  ambiguous second split or same-time dividend entitlement (see *Duplicate events*).
- `dividends`: the lifecycle record of every processed dividend (see *Cash dividends*).
- `corporate_actions`: the lifecycle record of every applied corporate action (see
  `docs/corporate_actions.md`), from which `terminated_securities`,
  `restricted_securities`, `consideration_receivables` and `transformed_at_as_of` derive.
  `receivables` and `receivables_total` derive the outstanding ones.

Initial capital is explicit. There are no deposits or withdrawals: cash changes only
through events. The state owns copies of its inputs.

## Trade accounting

`Trade(event_id, security_id, side, quantity, price, executed_at, cost)` is an
already-determined simulated fill:
- `quantity > 0`;
- `price > 0`: the unadjusted executable price **before** costs;
- `cost >= 0`: the explicit transaction cost;
- `executed_at` is timezone-aware.

| Side | Cash | Position |
|---|---|---|
| Buy | `cash − quantity × price − cost` | `+ quantity` |
| Sell | `cash + quantity × price − cost` | `− quantity` |

**Rejected, never adjusted:**
- a buy that would make cash negative (`InsufficientCashError`), even by one cent;
- a sale larger than the holding, including any sale of an unheld security, since there
  are no shorts (`InsufficientPositionError`);
- invalid quantities, prices or costs.

Orders are never reduced to fit. A rejected event raises, and the previous state is
untouched.

**Net-debit sells.** A sell whose explicit cost exceeds its gross proceeds (for example a
fixed minimum fee on a tiny sale) is valid. Its cost is never capped at the proceeds, so
it *consumes* cash, and it has its own rank in the ordering policy below.
`Trade.cash_flow` is the exact cash change: `−(notional + cost)` for a buy,
`notional − cost` for a sell. Configured basis-point costs can never produce a net-debit
sell (bps ≤ 10 000); only explicitly supplied costs can.

## Cash and settlement: a trade-date convention

`cash` is **economic trade-date cash**, not broker-reported settled cash.
- Sale proceeds are reflected in the research ledger immediately, at the sale's
  timestamp, and may fund purchases at that same timestamp.
- The no-negative-cash rule only means the research ledger never borrows. It does **not**
  establish compliance with settlement cycles, cash-account restrictions (such as using
  unsettled proceeds), or any broker's buying-power rules.
- Actual settlement, cash-account restrictions and broker buying power need separate
  validation in a future execution layer.
- A rebalance that this ledger accepts must **not** be presented as proof that it is
  executable in a real cash account.

Settlement accounting, margin, borrowing, leverage and broker integration are not
implemented.

## Transaction costs

```
cost = |quantity × price| × bps / 10 000
```

- **Scenarios.** The bps come from the configured scenarios (`scenario_bps`): diagnostic 0,
  base 10, stress 20. They are not hard-coded.
- **Charged once.** `trade_cost(quantity, price, bps)` computes the cost once. It is
  stored on the `Trade` and deducted exactly once by the ledger. Execution prices are never
  cost-adjusted, so no cost is hidden in a price and charged again.
- **An assumption.** The flat basis-point model is an **initial research assumption**, not a
  validated estimate of live execution costs (spread, impact, fees, borrow).

## Valuation

```
NAV = cash + Σ quantity × mark price + Σ outstanding dividend receivables
           + Σ outstanding cash-consideration receivables
```

`value_portfolio(state, marks, valued_at)` returns a **complete** `Valuation` with each
component explicit (`cash`, `holdings` and `holdings_value`, `receivables` and
`receivables_value`, `consideration_receivables` and `consideration_value`) and a `nav`
that reconciles exactly to their sum. A held security frozen by an unresolved terminal
claim raises `UnresolvedTerminalOutcomeError` instead; no partial NAV is returned. Receivables are
covered under *Cash dividends*. It requires:
- a `Mark(security_id, price, observed_at)` for **every** held security. Otherwise
  `MissingMarkError` is raised. A missing price is never valued at zero or carried
  forward, and the holding is never dropped;
- mark prices strictly positive and exact. NaN, infinity, zero and floats are rejected. A
  confirmed worthless security is removed by an explicit `ConfirmedWorthless` event,
  never by a zero mark;
- **contemporaneous** marks. `observed_at` must equal `valued_at`: a later mark raises
  `FutureMarkError`, and an earlier one raises `StaleMarkError`. No staleness or
  forward-fill policy exists yet;
- `valued_at` not before the state's accounting time. All supplied marks are validated,
  including those for securities not held, with at most one mark per security. Duplicate
  marks are rejected whether they agree or conflict.

Fractional holdings are valued exactly (100/3 shares × $3.00 = $100 exactly). Marks are
matched to holdings by `SecurityId` only, so a price belonging to one security can never
value another through a shared ticker or issuer.

**Caller responsibilities.** Valuation checks the timestamp and the identifier; it cannot
check the economics of the number. The caller must ensure that:
- the mark is an **unadjusted economic price in the same share units** as the position.
  After a split, valuation must use post-split share units and a post-split price. A
  contemporaneous timestamp alone does not prove that the mark has the correct adjustment
  basis: a pre-split price on post-split shares would value the holding wrongly without
  any error being raised;
- every relevant economic event has been applied **through the valuation boundary**.
  Valuing a state at a time later than its `as_of` asserts that nothing happened in
  between;
- valuation is not mistaken for availability. A mark used to measure value is not thereby
  known at any decision time (see *Accounting time vs. decision time*).

Adjusted historical prices are never used as literal executable prices or marks.
Adjusted-price reconstruction and price ingestion are not implemented.

## Stock splits

`StockSplit(event_id, security_id, new_shares, old_shares, effective_at, provenance)` is an
N-for-M split, with N = `new_shares` and M = `old_shares`, both positive and N ≠ M:
- `quantity_after = quantity_before × N / M`.
- Forward splits, reverse splits and non-integer ratios (3-for-2, 1.5-for-1) are exact.
  Fractional results are kept.
- Cash is unchanged. A split is not a trade, and no cost is charged.
- A split of a security that is not held changes no position, but is recorded as applied.
- `theoretical_price_after(price_before) = price_before × M / N` is a **comparison** value:
  the price at which the split is value-neutral. It is never a mark or a market
  observation, and actual post-split prices may differ through ordinary market movement.
  That difference shows up in valuation as real P&L.

## Cash dividends (Phase 1C.3B)

**Scope.** Ordinary **USD cash dividends** on long positions only. Not supported:
special-distribution entitlement rules, due bills, withholding, foreign exchange,
reinvestment, partial payments, cancellations, write-offs, payment discrepancies,
unresolved recoveries and short-position dividend liabilities. Input needing any of these
fails explicitly; value is never silently discarded or modified.

**"Special" dividends.** A distribution labelled "special" may use this layer only if
upstream normalization has established that it follows the **ordinary** cash-dividend
entitlement convention: entitled by the holding at the normalized ex-dividend boundary,
paid in USD cash. Several such distributions on one security at one boundary remain
separate records. Large distributions whose entitlement follows different rules (for
example due-bill trading, or an ex-date set after the payment date) are **not**
implemented. A "special" label is not evidence that the ordinary convention applies.

### Lifecycle

| Step | Event or state | Cash | NAV |
|---|---|---|---|
| 1. The security goes ex-dividend | `DividendEntitlement` at the entitlement boundary | unchanged | unchanged with a theoretical ex-dividend mark |
| 2. Eligible quantity captured | `DividendRecord.eligible_quantity` | — | — |
| 3. Receivable recognized | `amount = eligible_quantity × amount_per_share` | unchanged | receivable added |
| 4. Receivable outstanding | `DividendStatus.OUTSTANDING`, for as long as it takes | unchanged | receivable included |
| 5. Payment | `DividendPayment` | `+ amount` | unchanged: receivable → cash |

The layer distinguishes **owned shares** (`positions`), **economic entitlement**
(`DividendRecord`), **outstanding receivables** (`receivables`), **received cash**
(`cash`) and **NAV** (`Valuation.nav`).

### Identity and events

- `DividendId` identifies the **normalized economic dividend**. It is distinct from the
  `EventId` of each accounting event: one dividend has an entitlement event and a payment
  event, each with its own `EventId`, and all lifecycle checks use the `DividendId`.
- `CashDividend(dividend_id, security_id, amount_per_share, entitled_at, provenance,
  currency="USD")` holds the normalized terms:
  - a strictly positive, finite, exact rate (floats, NaN and infinity are rejected);
  - currency `"USD"` only;
  - a `SecurityId`, never a ticker. A ticker change cannot touch a dividend or its
    receivable;
  - a timezone-aware entitlement-effective timestamp;
  - explicit source provenance.
- `DividendEntitlement(event_id, dividend)` happens at `dividend.entitled_at`.
- `DividendPayment(event_id, dividend, paid_at, provenance, amount=None)` is an
  **explicitly supplied, normalized economic payment**. `paid_at` must be strictly after
  `entitled_at` (an initial simplified policy).

**Four distinct things.**

| Concept | Represented by | Role |
|---|---|---|
| Normalized economic dividend identity | `DividendId` plus `CashDividend.economic_terms` (identity, security, rate, entitlement time, currency) | What the lifecycle checks compare |
| Accounting-event identity | each event's `EventId` | Prevents re-applying one record; audit |
| Entitlement evidence | the `provenance` of the `CashDividend` used to entitle | Kept on the record as `DividendRecord.provenance` |
| Payment evidence | `DividendPayment.provenance` | Kept on the settled record as `payment_provenance` |

Provenance is **evidence, not identity**. The entitlement and the payment may come from
different source records or snapshots: a payment whose `CashDividend` has the same
economic terms but different provenance settles the receivable. Conversely, matching
provenance never lets a different security, rate or entitlement time through; those are
`DividendConflictError`. A re-entitlement with the same economic terms from another source
is a `DuplicateDividendError`. Cross-vendor reconciliation remains upstream.

**`DividendPayment.amount`.**
- It is the portfolio's **total actual cash receipt** in USD, not the issuer's per-share
  rate.
- Supply it when the evidence states what this portfolio received; it must then equal the
  receivable exactly.
- Omit it when the evidence establishes that the dividend **was paid** but not this
  portfolio's receipt.

In both cases the credited amount is the recorded receivable. Before supplying any
payment event, the caller must have evidence that payment **actually occurred**, such as a
normalized paid-dividend record or a cash receipt. A scheduled or announced payment date
alone never establishes payment.

**Dates.** Declaration (announcement), ex-dividend, record and payment dates are distinct
concepts. Only two normalized timestamps are used, both supplied by the caller:
- the **entitlement-effective timestamp**, i.e. the normalized ex-dividend boundary;
- the **actual payment** timestamp.

An announced or scheduled payment date is not a payment, and it is not represented. A
missing or delayed payment creates no cash. No vendor-specific date normalization is
done.

### Entitlement

- **Eligible quantity.** The holding **immediately before trading at the entitlement
  boundary**. Entitlements rank before every trade at their timestamp, so:
  - a position held before the boundary earns the dividend;
  - a sale at the boundary keeps the already-earned entitlement;
  - a purchase at the boundary does not earn it;
  - selling everything afterwards does not remove the receivable;
  - buying more afterwards does not increase it.
- **Fixed amount.** `entitlement_amount = eligible_quantity × amount_per_share`, exact.
  Fractional shares earn proportionate exact amounts. Both the quantity and the amount are
  stored on the `DividendRecord` and never recalculated, not at payment, not after later
  trades and not after later splits.
- **Zero holdings.** If nothing is held, the entitlement is still **processed and
  recorded**, with quantity 0, amount 0 and status `NO_ENTITLEMENT`. It is not a
  receivable. This makes "processed with nothing owed" distinguishable from "never
  processed", which is absent from `dividends`.
- **Not supported.** Recognition on announcement, and short-position liabilities.

### Receivables

`DividendRecord` is immutable and identifies:
- the `DividendId` and `SecurityId`;
- the original eligible quantity;
- the rate;
- the exact amount;
- the entitlement timestamp;
- entitlement provenance;
- the entitling `EventId`;
- once paid, the paying `EventId`, `paid_at` and `payment_provenance`, which are all set
  together or all absent.

`PortfolioState.dividends` keeps every record by `DividendId`. Its properties:
- **No negative values.** Quantities and amounts are never negative.
- **Isolated.** It is copied from caller collections and is read-only.
- **Never merged.** Records are not merged by security: two normalized ordinary-convention
  distributions on one ex-date, or successive quarters, stay distinct. `receivables` lists the
  outstanding ones in `DividendId` order, and `receivables_total` sums them for reporting.
- **Independent of the holding.** Selling the security, a ticker change and a later split
  leave the record unchanged.

### Payment

For a valid payment of an outstanding receivable:

```
cash_after = cash_before + receivable_amount
outstanding_after = 0
```

**Convention.** The record is **kept and marked settled** (`paid_by`, `paid_at`,
`payment_provenance`, status `SETTLED`), never deleted, so the dividend's lifecycle
position stays known.

Payment requires:
- an already processed entitlement for the same `DividendId`. Otherwise
  `UnknownDividendError`: an unknown entitlement is never treated as zero;
- identical **economic terms** (`CashDividend.economic_terms`; provenance may differ). A
  different security, rate or entitlement time under the same `DividendId` raises
  `DividendConflictError`;
- not already settled. Otherwise `DuplicateDividendError`, **whatever the payment's event
  ID**; the same event ID raises `DuplicateEventError`;
- a supplied `amount`, if any, equal to the receivable. Otherwise `DividendPaymentError`;
  partial payment is unsupported.

The credited amount is the **recorded** receivable, never derived from the holding at
payment time. Payment works after the position has been fully liquidated. Paying a
`NO_ENTITLEMENT` record credits nothing and settles it; paying it again is rejected. A
failed payment raises and leaves the state unchanged. Time passing never pays, cancels or
writes off a receivable.

### Spendable cash

Purchasing power in this abstraction is **cash only**, not NAV and not receivables:
- an unpaid receivable cannot fund a purchase;
- the same purchase succeeds once the payment has been applied;
- a payment at `T` ranks before cash-consuming trades at `T`, so it funds same-timestamp
  purchases (the trade-date convention);
- a payment at a later timestamp can never fund an earlier purchase, because events apply
  chronologically.

### Valuation of receivables

- **Face value.** Receivables are valued at their recorded face amount (no discounting or
  credit risk; an initial simplified convention).
- **No mark needed.** A receivable needs no security mark, so it is valued after the
  shares are sold. Every security still **held** still needs a contemporaneous mark, under
  the unchanged rules.
- **Payment is value-neutral.** It moves value from receivables to cash.
- **No manufactured price adjustment.** No ex-dividend price adjustment is ever created.
  - Market-value changes come only from the supplied **unadjusted** marks.
  - The dividend counts only through the receivable and its payment.
  - A dividend-adjusted mark would count the dividend twice and must not be supplied.
  - A theoretical ex-dividend price, `price − amount_per_share`, may be supplied in
    synthetic tests to show neutrality. Actual marks around the ex-date remain measurable
    market movement.
- **Share units.** The caller must supply unadjusted marks in the share units of the
  position.

## Event ordering

### Ranks within one timestamp

Events apply in the order `(timestamp, rank, event_id)`. The rank is an economic property
of the event (its kind, side and the sign of its net cash flow), never of its identifier.

| Rank | Name | Events |
|---|---|---|
| 0 | `SPLIT` | stock splits |
| 1 | `CORPORATE_ACTION` | acquisitions, spinoffs, terminal outcomes, claim resolutions (cash only rises) |
| 2 | `DIVIDEND_ENTITLEMENT` | cash-dividend entitlements (no cash moves) |
| 3 | `DIVIDEND_PAYMENT` | cash-dividend payments (cash rises) |
| 4 | `CONSIDERATION_SETTLEMENT` | deferred acquisition cash paid (cash rises) |
| 5 | `SELL` | sells with net cash flow `notional − cost ≥ 0` |
| 6 | `NET_DEBIT_SELL` | sells whose explicit cost exceeds their gross proceeds |
| 7 | `BUY` | buys |

Corporate-action ordering and the overlap rule are detailed in `docs/corporate_actions.md`.

- A split effective at `T` applies before entitlements and trades at `T`, so those are
  in post-split shares.
- An entitlement at `T` reads the holding before any trade at `T`, and moves no cash.
- A payment at `T` raises cash before every cash-consuming event at `T`. Recognition
  (entitlement) never increases spendable cash; payment does.
- Every sell precedes every buy. Sale proceeds at `T` fund purchases at `T`, and a
  security bought at `T` cannot be sold at `T`.
- Cash-raising sells precede cash-consuming sells.

### Complete simultaneous batches: aggregate feasibility

A **complete simultaneous batch** is the full set of events at one timestamp, passed to
one `apply_events` call. Because of the ranks, cash within a timestamp only rises
(splits, corporate actions, entitlements, payments, settlements and cash-raising sells)
and then only falls (net-debit sells and buys). Its lowest point is therefore the start or the end of the timestamp, and
positions only fall during sells. Consequently a complete simultaneous batch succeeds
**if and only if**:
- no splits, corporate actions and dividend entitlements touch overlapping securities
  (see *Duplicate events* and `docs/corporate_actions.md`), every dividend and
  corporate-action event is valid for its lifecycle, and no trade touches an extinguished
  or frozen security;
- final cash `= start cash + Σ boundary consideration + Σ payments + Σ settlements +
  Σ trade cash_flow ≥ 0`; and
- for each security, the total quantity sold `≤` the holding after that timestamp's
  mandatory transformations.

This depends only on the aggregate: **never on event identifiers or listing order**.
Within one rank, every event moves cash in one direction and positions in one direction,
splits multiply, and entitlements only read positions, so a valid batch's final economic
state is also independent of order. `event_id` only fixes a deterministic sequence. (The
dividend record does keep, for audit, *which* event ID entitled or paid it; relabelling
IDs changes only that reference.) `apply_events` sorts the batch, and is
**atomic**: if any event fails, nothing is applied.

*Defect found and fixed in hardening.* Before this pass, all sells shared one rank, so
`event_id` decided their order. Starting from zero cash, a sell of A ($10 proceeds, $15
cost) and a sell of B ($20 proceeds, no cost) succeeded when A's ID sorted second and
failed when it sorted first. The `NET_DEBIT_SELL` rank removes the dependence; no fee is
capped.

### Incremental application

`apply_event`, or several separate `apply_events` calls, apply events against the history
supplied **so far**. Incremental application is not a simultaneous batch, and no
order-independence is claimed for it:
- a fill is accepted or rejected on the cash and positions already applied (a net-debit
  sell supplied before the same-timestamp proceeds that would have funded it is rejected);
- once an event of rank `r` has been applied at `T`, any later-supplied event at `T` of
  a lower rank is a retroactive insertion and raises `OutOfOrderEventError`, even if a
  complete batch would have ordered it first.

Supply a timestamp's complete event set to `apply_events` to obtain the aggregate
guarantee.

### Temporal boundaries (the cursor)

- **Initial boundary.** `PortfolioState.initial(cash, T0)` represents the capital
  available at the **start** of `T0`, before any event at `T0`. Events at `T0`, of any
  rank, may be applied. Events before `T0` are rejected, even though no event has been
  applied yet.
- **Accounting timestamp vs. completed ordering.** `as_of` is the accounting timestamp;
  `last_rank` records how far ordering within `as_of` has progressed. An event at
  `as_of` with a lower rank than `last_rank` is rejected, an equal or higher rank is
  accepted, and a later timestamp starts a new cursor.
- **No retroactive insertion.** An event before `as_of` is always rejected
  (`OutOfOrderEventError`). Examples: a split arriving after a same-timestamp trade; a
  sell arriving after a same-timestamp buy; a cash-raising sell after a same-timestamp
  net-debit sell.

## Duplicate events and corporate actions

Two different situations must not be confused:

| | Situation | Who resolves it |
|---|---|---|
| A | The **same normalized event** applied again (same `event_id`) | This layer: `DuplicateEventError`, both against history and within a batch |
| B | **One economic corporate action** recorded under different source or event IDs | Authoritative normalization and identity reconciliation **upstream**, not yet built |

The ledger rejects A. It **cannot** detect B: two records with different IDs are, to this
layer, two events. Matching security, effective time and ratio is not treated as proof
that two records are the same action (two genuine identical splits are possible, and
records of one action may disagree).

**Two splits of one security at one effective timestamp** are rejected
(`AmbiguousSplitError`), whatever their ratios, both within a batch and incrementally.
Such input is either a duplicate of one action (which must not compound) or two actions
(which must), and nothing in the records can decide which. Previously they compounded
silently (two 2-for-1 records turned 10 shares into 40). Splits of the same security at
different timestamps compound, as a sequence must; the caller's normalization must ensure
they really are distinct actions. Splits of different securities at one timestamp are
unambiguous and allowed. Cross-vendor corporate-action deduplication is not implemented.

**A split and a dividend entitlement of one security at one timestamp** are rejected
(`AmbiguousCorporateActionError`). Whether the dividend is per pre-split or post-split
share cannot be inferred, and no corporate-action ordering framework is invented to choose.
Incremental application cannot bypass this:
- a split remembered in `splits_at_as_of` rejects a later entitlement at that timestamp,
  even after other same-time events;
- a split after a same-timestamp entitlement is out of order.

A split and an entitlement at different timestamps are a sequence: a split before the
boundary changes the eligible quantity, and a split after it leaves the fixed entitlement
unchanged. Several entitlements of one security at one timestamp (distinct normalized
dividends following the ordinary convention) are allowed, because cash entitlements from
the same holding are additive and unambiguous.

**Dividends: identity-level protection.** Beyond event-ID protection, the `DividendId`
lifecycle in `PortfolioState.dividends` rejects, whatever the event IDs:

| Input | Error |
|---|---|
| Second entitlement of a processed `DividendId` (same terms) | `DuplicateDividendError` |
| Reuse of a `DividendId` with other terms, e.g. another security | `DividendConflictError` |
| Payment before the entitlement has been processed | `UnknownDividendError` |
| Second payment, including after settlement, or of a zero entitlement | `DuplicateDividendError` |

One economic dividend recorded under **two different `DividendId`s** is two dividends to
this layer and would be counted twice. Matching security, ex-date and rate is not treated
as proof of a duplicate (two genuine distributions can match). Reconciling them is
upstream normalization, which is not built.

### Direct construction, initialization and restoring

A `PortfolioState` can be constructed directly, for example as a test fixture or a future
restored portfolio. Construction checks **structural consistency** only, and does not
prove that the recorded history happened.

| Check | Where |
|---|---|
| Entitled quantity ≥ 0; amount derived as quantity × rate, never supplied | `DividendRecord` |
| Rate strictly positive, USD | `CashDividend` |
| Zero entitlement is never a receivable | `DividendRecord.status` |
| Settlement metadata all set or all absent; payment strictly after entitlement | `DividendRecord` |
| Record key equals the record's `DividendId` | `PortfolioState` |
| No entitlement or payment after `as_of` | `PortfolioState` |
| Each record's entitling and paying event IDs are in `applied_event_ids` | `PortfolioState` |
| A step exactly at `as_of` requires `last_rank` to have reached its rank; a split and an entitlement of one security at `as_of` are rejected | `PortfolioState` |
| Caller collections are copied; records are immutable | all |

The last three state checks were added in the 1C.3B hardening pass, after direct
construction was found to admit records dated after `as_of`, entitling or paying event IDs
that could then be reused, and a cursor that let a same-security split at the entitlement
instant through.

**A newly initialized cash portfolio is not a restored portfolio.**
`PortfolioState.initial(cash, T0)` owns nothing and has no dividend history. It cannot
collect a dividend entitled before `T0`.

Example: an entitlement on June 1, a portfolio funded on June 5, shares bought on June 6
and a payment on June 15.
- The payment raises `UnknownDividendError`. It is never derived from the June 15
  holding.
- The June 1 entitlement can no longer be applied (`OutOfOrderEventError`).

The future backtester therefore needs an upstream event-selection policy that either:
- **excludes** payments of entitlements outside the portfolio's ownership history; or
- when restoring an existing portfolio, supplies a valid, previously established
  lifecycle record.

The accounting layer never silently ignores an unknown payment. Checkpoint restoration and
persistent serialization are not implemented.

Other boundaries:
- an entitlement exactly at initialization uses the initial holding, which is zero for a
  cash portfolio;
- an entitlement before initialization is out of order;
- a payment at the entitlement instant is rejected at construction;
- valuation before a state's `as_of` is rejected;
- events not yet applied contribute nothing to value.

## Accounting time vs. decision time

An event's timestamp is when it takes **economic effect**. It is not when information
about it became available. A split is applied at its effective time even if it was
announced weeks earlier or recorded days later. A mark observed at `T` measures value at
`T`; it is not thereby available to a trading decision at `T`. Whether any information
could inform a decision is decided only by `KnownAt` availability
(`docs/calendar_and_timing.md`). A corporate action used to account for an outcome is
**not** automatically usable in an earlier decision.

For dividends specifically:
- **Announcements.** Declaration information (amount, dates) must pass the existing
  `KnownAt` causal availability rules before a strategy may use it. An entitlement or
  payment record says what happened economically, not what was known earlier.
- **Future payments.** A payment contributes to cash only once applied. A state including
  a payment at `P` cannot be valued before `P`, and events apply chronologically, so a
  payment can never fund an earlier purchase.
- **Future entitlements.** An entitlement contributes to NAV only once applied, at its
  boundary.
- **Accounting boundary.** Applying a complete historical sequence is safe only if the
  future backtester applies events **only through the requested accounting boundary**.
  This layer exposes nothing to feature generation, and none is implemented.

## Worked examples (synthetic, verified by tests)

**1. Buy and sell with base-case costs (10 bps).** Initial cash is $100,000.00.

| Event | Notional | Cost | Cash after | SEC-001 |
|---|---|---|---|---|
| Buy 100 @ $250.00 | $25,000.00 | $25.00 | $74,975.00 | 100 |
| Sell 100 @ $260.00 | $26,000.00 | $26.00 | $100,949.00 | — (removed) |

The net change is +$949 = $1,000 price gain − $51 in costs.

**2. Four-for-one split.**
- Holding: 25 shares, marked at $400 → $10,000.
- After a 4-for-1 split effective before the open: 100 shares, and cash is unchanged.
- The theoretical post-split price is $400 × 1/4 = $100, so the value is still $10,000:
  the split is neutral.
- If the stock then trades at $102, NAV rises by 100 × $2 = $200. That is real price
  movement, not a split artifact.

**3. Reverse split producing fractional shares.**
- 100 shares become exactly **100/3 shares** after a 1-for-3 reverse split. That shows as
  33.333333 at 6 decimal places through `to_decimal`, but is stored exactly.
- A later 3-for-1 split restores exactly 100.
- Nothing is discarded. Cash-in-lieu is not supported (see `docs/corporate_actions.md`).

**4. Failed valuation due to a missing price.**
- The portfolio holds SEC-001 and SEC-002, but only SEC-001 has a mark at the valuation
  time.
- `value_portfolio` raises `MissingMarkError: no mark for held securities ['SEC-002']`.
- It does not value SEC-002 at zero, use a previous price, or omit it.

### Dividend examples (synthetic, verified by tests)

Security SEC-001; dividend `DIV-SEC-001-Q1` of $1.00 per share. There is no cash before
the entitlement.

**D1. Entitlement with a synthetic ex-dividend mark.**

| Time | Shares | Mark | Holdings | Receivable | Cash | NAV |
|---|---|---|---|---|---|---|
| Before the boundary | 100 | $50.00 | $5,000 | $0 | $0 | $5,000 |
| At the boundary, after entitlement | 100 | $49.00 | $4,900 | $100 | $0 | $5,000 |

The $1 theoretical price decline is exactly offset by the $100 receivable. With an actual
mark of $49.50, NAV would instead be $5,050: real market movement.

**D2. Sell all 100 shares after entitlement, before payment.** Sell 100 @ $49.00 with no
cost:
- shares 0; cash $4,900; receivable still $100;
- NAV $5,000, with no mark needed for SEC-001, which is no longer held.

**D3. Attempted purchase with an unpaid receivable.** With cash $4,900 and receivable
$100:
- buying 100 SEC-002 @ $49.50 ($4,950) raises `InsufficientCashError`, because the
  receivable is not spendable;
- buying 100 @ $49.00 ($4,900) succeeds and leaves $0.

**D4. Payment.** Continuing from D2, the payment at the payment time:

| | Cash | Receivable | NAV |
|---|---|---|---|
| Before payment | $4,900 | $100 | $5,000 |
| After payment | $5,000 | $0 | $5,000 |

NAV does not increase because a receivable became cash.

## Guarantees and responsibilities

### Intrinsic accounting guarantees (enforced and tested)

- **Exact numbers.** Exact conversion of inputs; rejection of floats and non-finite
  values; no rounding inside accounting; context-independent half-even presentation.
- **State.** No negative cash, no non-positive positions, `SecurityId` keys only,
  immutability and caller-input isolation.
- **Trades.** Buy and sell formulas, liquidation, exact affordability boundary, no
  resizing, no shorts, net-debit sells charged in full, failed events leave state
  unchanged.
- **Costs.** Exact 0/10/20 bps values from the configuration; proportional scaling;
  charged exactly once.
- **Valuation.** Exact reconciliation, including fractional holdings; matching by
  `SecurityId` only; missing, future, stale, duplicate and invalid marks rejected; no
  valuation before the accounting time.
- **Splits.** Forward, reverse and non-integer ratios; fractional results; only the target
  security changes; cash unchanged; no fee; re-applied IDs rejected; ambiguous same-time
  splits rejected; theoretical neutrality; observed price moves remain measurable.
- **Time.** No event before the initial state's `as_of` or before already-applied
  history; atomic batches.
- **Dividends.**
  - **Entitlement:** exact entitlement from the holding before trades at the boundary,
    fixed against later trades and splits; zero entitlements recorded, not owed.
  - **Receivables:** distinct per `DividendId`; excluded from spendable cash; included in
    NAV at face value without a mark.
  - **Payment:** credits exactly the recorded amount and is NAV-neutral.
  - **Lifecycle rejections:** unknown, duplicate, conflicting and mismatched dividend
    events are rejected by `DividendId`; same-security split and entitlement at one
    timestamp rejected.

### Simultaneous-batch conventions (documented policy, enforced and tested)

- Rank order split → dividend entitlement → dividend payment → cash-raising sell →
  net-debit sell → buy at each timestamp.
- Trade-date cash: same-timestamp sale proceeds and dividend payments fund
  same-timestamp purchases.
- Shares bought at a timestamp cannot be sold at that timestamp.
- Feasibility of a complete batch equals the aggregate conditions above; event IDs and
  listing order affect neither feasibility nor the final state.

These are conventions suited to weekly open-auction rebalances, not a model of intraday
sequencing.

### Caller responsibilities

- Supply each timestamp's complete event set in one `apply_events` call when simultaneous
  semantics are intended.
- Supply marks that are unadjusted, in post-event share units, observed at the valuation
  time, after applying every event through that time.
- Never treat accounting or valuation inputs as available to a decision; use `KnownAt`.
- Ensure that distinct event IDs denote distinct economic actions, and distinct
  `DividendId`s distinct economic dividends.
- Supply the normalized entitlement-effective timestamp, and payment events only for
  payments that actually occurred.
- Supply marks free of dividend adjustment, so the dividend is not counted twice.

### Future ingestion guarantees (not yet built)

- Authoritative normalization and cross-source reconciliation of corporate actions and
  dividends, so that one economic action has exactly one event ID and one dividend has
  exactly one `DividendId`.
- Vendor-specific normalization of declaration, ex, record and payment dates into the
  entitlement and actual-payment timestamps.
- Unadjusted prices with a verified adjustment basis, in the share units of the position.
- A staleness or missing-price policy, if ever adopted, defined explicitly.

### Future brokerage and settlement requirements (not yet built)

- Settlement cycles, cash-account restrictions on unsettled proceeds, and broker
  buying-power rules.
- Executability of simulated fills (liquidity, partial fills, fractional-share support,
  cash-in-lieu).

### Tests

- **Properties.**
  - a zero-cost round trip preserves NAV;
  - a costly round trip reduces cash by exactly the two costs;
  - a theoretical split preserves value;
  - split then inverse restores the quantity exactly;
  - random event sequences never produce negative cash or positions;
  - valuation always reconciles;
  - replay and permutation give identical states;
  - a random same-timestamp batch (with splits, net-debit sells and binding cash) succeeds
    exactly when the aggregate conditions hold, with an identical result under any
    relabelling of IDs and any listing order;
  - an entitlement equals the eligible quantity times the rate exactly, and is invariant
    to subsequent trades and to subsequent splits;
  - a theoretical ex-dividend decline plus the receivable preserves NAV;
  - full payment preserves NAV and raises cash by exactly the settled amount;
  - replaying a random dividend lifecycle (trades, splits, entitlements, payments) is
    deterministic, matches any permuted batch of the applied events, and reconciles NAV;
  - a random same-timestamp batch with splits, entitlements, payments and trades is
    ambiguous, infeasible or feasible exactly as predicted from its aggregate, with
    identical economics under any relabelling and listing order.
- **Mutation testing.** Each of these was caught:
  - removing the insufficient-cash check;
  - double-charging costs;
  - inverting splits;
  - removing the duplicate check;
  - removing same-timestamp ranking;
  - merging net-debit sells into one sell rank (restoring ID-dependent feasibility);
  - admitting events before initialization;
  - removing the same-timestamp rank cursor or the earlier-timestamp check;
  - removing the ambiguous-split check;
  - never resetting the split cursor;
  - recomputing the entitlement from payment-date holdings;
  - excluding receivables from NAV;
  - recognizing dividend cash at entitlement;
  - allowing a second payment under a new event ID;
  - processing purchases before a same-timestamp entitlement;
  - letting unpaid receivables fund purchases;
  - removing the split/entitlement ambiguity check;
  - removing the payment-amount check.

## Remaining limitations

- Synthetic data only. No real prices, fills or corporate-action records.
- Contemporaneous marks only. A staleness policy, and its effect on valuation, is
  undecided.
- Zero-price marks are rejected. Worthlessness requires an explicit `ConfirmedWorthless`
  event; an unresolved terminal outcome blocks complete valuation until resolved.
- No cash-in-lieu. Fractional shares are kept exactly; real brokers settle them in cash.
- Only ordinary USD cash dividends on long positions. No special-distribution rules,
  due bills, withholding, foreign exchange, reinvestment, partial payments, cancellations,
  write-offs, recoveries or short dividend liabilities.
- Receivables are carried at face value with no credit or timing risk, and no
  delayed-payment policy exists: an unpaid receivable stays outstanding indefinitely, with
  no automatic write-off.
- Dividend announcement information is not yet integrated with `KnownAt` causal
  availability; that remains a documented requirement for strategy use.
- Direct state construction is checked for consistency, not authenticity. There is no
  checkpoint restoration and no event-selection policy for portfolios that start after an
  entitlement.
- Payment must be strictly after entitlement, and its amount must equal the receivable;
  dividend-rate revisions between entitlement and payment are rejected as conflicts.
- A split and an entitlement of one security at one timestamp are rejected rather than
  ordered.
- One economic dividend under two `DividendId`s is double counted; it depends on future
  normalization.
- Corporate actions: only the mandatory acquisitions, spinoffs and terminal outcomes in
  `docs/corporate_actions.md`, with that document's unsupported cases (elections,
  contingent consideration, deferred stock delivery, cash-in-lieu, partially known
  consideration, recovery estimates, cross-vendor deduplication, and others).
- Periods without a complete NAV, because of an unresolved claim, must not be silently
  omitted by future performance reporting.
- Trade-date cash only; no settlement, margin or buying-power model.
- Flat basis-point costs only, with no market-impact or spread model.
- One economic action recorded under two IDs at different timestamps cannot be detected
  here; it depends on future normalization.
- Rationals can grow large denominators over very long sequences. Exactness is chosen over
  compactness; synthetic measurements show bounded denominators, and reporting rounds explicitly.
- Every applied event revalidates the whole recorded history, so cost grows with history
  length (measured in `docs/phase_1c_integration_review.md`). Long real-history runs need a
  later design decision; no caching or indexing exists.
