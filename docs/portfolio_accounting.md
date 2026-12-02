# Portfolio accounting (Phase 1C.3A)

Status: **implemented and tested on synthetic data only**, including a hardening pass on
same-timestamp ordering, temporal boundaries, settlement assumptions and duplicate
corporate actions. Package: `equity_research.accounting`.

This layer is **accounting, not a backtester**. It applies already-determined simulated
fills and stock splits to an immutable portfolio state, and values that state from
explicitly supplied prices. It does none of the following:
- generate orders or fills;
- model slippage, liquidity or partial fills;
- size or optimize positions;
- compute performance.

**Not yet supported:**
- dividends (Phase 1C.3B);
- spinoffs, acquisitions, delistings and terminal values (Phase 1C.3C);
- cash-in-lieu, stock dividends, cost basis, realized gains and taxes.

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

`PortfolioState(cash, positions, as_of, last_rank, applied_event_ids, splits_at_as_of)`,
immutable, created with `PortfolioState.initial(cash, as_of)`:
- `cash`: USD, exact, never negative. There is no borrowing or leverage.
- `positions`: shares per `SecurityId`, **never per ticker**, each strictly positive.
  - A ticker change has no effect on a position.
  - Two share classes of one issuer are two `SecurityId`s, so two positions.
  - A position that reaches exactly zero is **removed**, never stored as zero.
- `as_of` and `last_rank`: the ordering cursor (see *Event ordering*).
- `applied_event_ids`: every event ever applied, used to reject duplicates.
- `splits_at_as_of`: securities already split at exactly `as_of`, used to reject an
  ambiguous second split (see *Duplicate events*).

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
NAV = cash + Σ quantity × mark price
```

`value_portfolio(state, marks, valued_at)` returns a `Valuation` whose `nav` reconciles
exactly to `cash + Σ holding.value`. It requires:
- a `Mark(security_id, price, observed_at)` for **every** held security. Otherwise
  `MissingMarkError` is raised. A missing price is never valued at zero or carried
  forward, and the holding is never dropped;
- mark prices strictly positive and exact. NaN, infinity, zero and floats are rejected. A
  worthless security is a terminal-value question for Phase 1C.3C;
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

## Event ordering

### Ranks within one timestamp

Events apply in the order `(timestamp, rank, event_id)`. The rank is an economic property
of the event (its kind, side and the sign of its net cash flow), never of its identifier.

| Rank | Name | Events |
|---|---|---|
| 0 | `SPLIT` | stock splits |
| 1 | `SELL` | sells with net cash flow `notional − cost ≥ 0` |
| 2 | `NET_DEBIT_SELL` | sells whose explicit cost exceeds their gross proceeds |
| 3 | `BUY` | buys |

- A split effective at `T` applies before trades at `T`, so those trades are in
  post-split shares.
- Every sell precedes every buy. Sale proceeds at `T` fund purchases at `T`, and a
  security bought at `T` cannot be sold at `T`.
- Cash-raising sells precede cash-consuming sells.

### Complete simultaneous batches: aggregate feasibility

A **complete simultaneous batch** is the full set of events at one timestamp, passed to
one `apply_events` call. Because of the ranks, cash within a timestamp only rises (splits
and cash-raising sells) and then only falls (net-debit sells and buys). Its lowest point
is therefore the start or the end of the timestamp, and positions only fall during sells.
Consequently a complete simultaneous batch succeeds **if and only if**:
- final cash `= start cash + Σ cash_flow ≥ 0`; and
- for each security, the total quantity sold `≤` the post-split holding.

This depends only on the aggregate: **never on event identifiers or listing order**.
Within one rank, every event moves cash in one direction and positions in one direction,
and splits multiply, so a valid batch's final state is also independent of order;
`event_id` only fixes a deterministic sequence. `apply_events` sorts the batch, and is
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

## Accounting time vs. decision time

An event's timestamp is when it takes **economic effect**. It is not when information
about it became available. A split is applied at its effective time even if it was
announced weeks earlier or recorded days later. A mark observed at `T` measures value at
`T`; it is not thereby available to a trading decision at `T`. Whether any information
could inform a decision is decided only by `KnownAt` availability
(`docs/calendar_and_timing.md`). A corporate action used to account for an outcome is
**not** automatically usable in an earlier decision.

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
- Nothing is discarded; cash-in-lieu is deferred to 1C.3C.

**4. Failed valuation due to a missing price.**
- The portfolio holds SEC-001 and SEC-002, but only SEC-001 has a mark at the valuation
  time.
- `value_portfolio` raises `MissingMarkError: no mark for held securities ['SEC-002']`.
- It does not value SEC-002 at zero, use a previous price, or omit it.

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

### Simultaneous-batch conventions (documented policy, enforced and tested)

- Rank order split → cash-raising sell → net-debit sell → buy at each timestamp.
- Trade-date cash: same-timestamp sale proceeds fund same-timestamp purchases.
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
- Ensure that distinct event IDs denote distinct economic actions.

### Future ingestion guarantees (not yet built)

- Authoritative normalization and cross-source reconciliation of corporate actions, so
  that one economic action has exactly one event ID.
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
    relabelling of IDs and any listing order.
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
  - never resetting the split cursor.

## Remaining limitations

- Synthetic data only. No real prices, fills or corporate-action records.
- Contemporaneous marks only. A staleness policy, and its effect on valuation, is
  undecided.
- Zero-price marks are rejected. Worthless securities and unresolved terminal values are
  deferred to Phase 1C.3C.
- No cash-in-lieu. Fractional shares are kept exactly; real brokers settle them in cash.
- No dividends, spinoffs, acquisitions, delistings or terminal values (later stages).
- Trade-date cash only; no settlement, margin or buying-power model.
- Flat basis-point costs only, with no market-impact or spread model.
- One economic action recorded under two IDs at different timestamps cannot be detected
  here; it depends on future normalization.
- Rationals can grow large denominators over very long sequences. Exactness is chosen over
  compactness, without performance evidence of a problem; reporting rounds explicitly.
