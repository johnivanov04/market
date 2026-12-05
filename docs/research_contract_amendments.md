# Research contract amendments

Dated, approved amendments to the frozen research contracts. Each amendment states what
it changes and what it does not. The amended documents carry references back to this
file. Original contract text is never rewritten.

| ID | Date | Amends | Subject |
|---|---|---|---|
| AMD-2026-12-01-A | 2026-12-01 | `time_and_execution_contract.md`, `data_contract.md` | Closing-price availability |
| AMD-2026-12-01-B | 2026-12-01 | `time_and_execution_contract.md` | Unexpected closures |
| AMD-2026-12-01-C | 2026-12-01 | `time_and_execution_contract.md`, `research_contract.md` | Missed execution |
| AMD-2026-12-01-D | 2026-12-01 | `universe_contract.md`: introduces `INITIAL_UNIVERSE_V2` | Universe lookback timing |
| AMD-2026-12-03-E | 2026-12-03 | `time_and_execution_contract.md` | Signal-time availability row (clarification) |

**Machine-readable changes.**
- Only D changes the configuration: `configs/phase1/base.yaml` now selects
  `INITIAL_UNIVERSE_V2`, whose timing semantics are typed fields.
- `INITIAL_UNIVERSE_V1` and every numeric threshold are unchanged.
- The timing, target, cost and holdout values in `base.yaml` are unchanged.
- E is a documentation clarification only. It changes no configuration, code or behavior.

Implementation status is given per amendment.

---

## AMD-2026-12-01-A — Closing-price availability

**Decision.**
- The regular-session close is the **earliest signal-generation boundary**. It is **not**
  proof that closing prices or any other end-of-day data have arrived.
- Every observation a signal requires must pass the causal availability rules at the
  **actual decision timestamp**.

**Causal availability rules** (implemented in `equity_research.calendar.availability`):

| `known_at` basis | Eligible at decision `D` iff |
|---|---|
| `ACTUAL`: the recorded time the fact became available to the intended data consumer | `known_at <= D` |
| `CONSERVATIVE_BOUND`: a documented, defensible latest availability time | `known_at < D` |
| `ESTIMATED`: a best guess, not guaranteed to be an upper bound | never (diagnostics only) |
| missing / unknown | never |

- The type system records the caller's claim about the basis. It cannot prove that the
  claim is supported by evidence. Establishing that belongs to the ingestion and
  provenance layer.

**Supersedes.** The sentence in `time_and_execution_contract.md`, "At that point that
session's official close and all earlier data are available", no longer holds as written.
Availability is decided per observation by the rules above.

**Status.** Implemented: the decision timestamp is separate from the close boundary, and
the availability rules exist. Vendor-specific timestamp inference is not implemented.

---

## AMD-2026-12-01-B — Unexpected closures

**Decision.**
- **Fail closed** when point-in-time scheduling correctness cannot be established.
- **Never** move a signal earlier on the basis of a realized historical calendar.
- **Never silently omit** affected weeks from research results. An unresolved scheduling
  event must be **explicitly reported**.
- A realized calendar is **not** equivalent to the schedule known at the decision
  timestamp.

**Out of scope.** No schedule-announcement history or closure-resolution engine is built
under this amendment.

**Status.** Implemented in `SessionCalendar.final_session_of_week` / `weekly_signal`:
- A calendar must declare `schedule_provenance`, which has no default.
  - With `UNVERIFIED` provenance, every weekly signal selection raises
    `UnverifiedScheduleError`.
  - With `CLOSURES_DECLARED`, a declared unscheduled closure after a week's last realized
    session raises `UnscheduledClosureError`.
- `observation_timing` also raises `UnscheduledClosureError` when a declared unscheduled
  closure lies between the signal session and the realized next session. The intended
  execution is never shifted to a later realized session.
- Closures after execution, inside the label window, are not an error. The label counts
  realized sessions.
- Both errors are `UnresolvedScheduleError`. Neither returns an earlier session or `None`.
- Reporting these events in research results is the responsibility of the future
  backtest/report layer.

---

## AMD-2026-12-01-C — Missed execution

**Decision.**
- A decision at or after the open of the next regular session is **invalid** under the
  current execution contract (next-regular-session open only).
- It is **not** automatically rescheduled. No later execution price is substituted, and
  no new signal is created.

**Status.** Implemented: `observation_timing` raises `TimingViolationError`, and
`ObservationTiming` rejects `decision_timestamp >= execution_timestamp`.

---

## AMD-2026-12-01-D — Universe lookback timing (`INITIAL_UNIVERSE_V2`)

**Versioning.** An earlier draft of this amendment, written the same day, applied D to
V1 in place. Because D changes how V1's rules would be interpreted,
`universe_contract.md` requires a new version instead. D is therefore realized as
`INITIAL_UNIVERSE_V2`, and V1 is unchanged.

**Decision.** Let `S` be the signal session and `D` the decision timestamp.

| Rule | Sessions used |
|---|---|
| 60-session liquidity lookback | The 60 regular sessions **ending with and including `S`**, provided the required observations for `S` are available at `D` |
| 252-session minimum history | Regular sessions **strictly preceding `S`** |
| $5 minimum price | The **historically unadjusted close of `S`**, provided it is available at `D` |

**Missing observations** must not cause:
- silent truncation of a lookback;
- substitution of older prices;
- extension of a lookback to collect enough non-missing rows.

How a security with missing observations is treated (for example, ineligible for that
week) is **not decided here**. It remains an open universe question.

The eventual universe implementation must distinguish **exchange-session history** (the
calendar) from **security-specific observed history** (the security's own rows).

**Scope.**
- V2 changes **timing semantics only**. It is not permission to change any numeric
  threshold (`5.0`, `60`, `20,000,000`, `252`, `1,000`) or exclusion.
- The semantics are typed configuration fields of `INITIAL_UNIVERSE_V2`:
  `price_reference: signal_session_unadjusted_close`, `observation_availability`,
  `liquidity_window`, `history_window`, `missing_observation_policy`.
- V1 keeps `price_reference: previous_known_price` with no timing fields.
- Vendor audits evaluated against V1 must be reassessed against V2 before any vendor
  approval.

**Status.** Configuration implemented (`INITIAL_UNIVERSE_V2`, selected in `base.yaml`).
Universe construction is not implemented.
- Calendar support exists: `trailing_sessions(S, 60)` is inclusive of `S`.
- The 252-session history window is `trailing_sessions(previous_session(S), 252)`.

---

## AMD-2026-12-03-E — Signal-time availability row (clarification)

**Clarifies.** In `time_and_execution_contract.md`, the "Four distinct times" table row for
**Signal time** says "Only information with `known_at <= signal time` may be used".
AMD-2026-12-01-A superseded the corresponding sentence under "Signal timestamp" but did not
name this row. This amendment supersedes that row explicitly.

**Authoritative rule.** Eligibility is decided per observation against the **actual decision
timestamp** `D`, never against the market close:

| `known_at` basis | Eligible at `D` iff |
|---|---|
| `ACTUAL` | `known_at <= D` |
| `CONSERVATIVE_BOUND` | `known_at < D` |
| `ESTIMATED` | never |
| missing | never |

The regular-session close of the signal session is the earliest signal boundary. It does
**not** prove that any observation, including that session's closing price, has arrived.

**Does not change.**
- production code;
- configuration values;
- universe versions;
- research behavior.

`equity_research.calendar.availability` already implements exactly this rule (AMD-2026-12-01-A).

**Status.** Documentation only. The original row is left as written, as for every amendment.
