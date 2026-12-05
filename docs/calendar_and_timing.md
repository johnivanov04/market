# Calendar and causal timing (Phase 1C.1)

Status: **implemented on synthetic calendars only.** Package: `equity_research.calendar`.
- No real exchange calendar is bundled, downloaded or inferred.
- No exchange-calendar dependency was added; only the standard library (`datetime`,
  `zoneinfo`) is used.
- The layer implements `docs/time_and_execution_contract.md` and the timing literals in
  `configs/phase1/base.yaml`, and reuses `MARKET_TIMEZONE`, `DateInterval` and
  `PrimaryTargetSpec` from `equity_research.config`.

## Session dates vs. timestamps

| Concept | Representation |
|---|---|
| Session date | `datetime.date`: the exchange-local (America/New_York) calendar date. A `datetime` is rejected |
| Open / close | Aware `datetime`, accepted in any zone and **stored UTC-normalized** |
| Comparison | Always between UTC instants |

**Why UTC.** Python compares two aware datetimes that share one `tzinfo` by wall clock
and ignores `fold`. On 2026-11-01, `01:30 ET (fold=0)` and `01:30 ET (fold=1)` compare
equal, although they are an hour apart. Normalizing to UTC removes that trap. For the same
reason, local wall times that a DST transition repeats or skips are **rejected**
(`AmbiguousTimestampError`). Naive datetimes raise `NaiveTimestampError`.

A `TradingSession(session_date, regular_open, regular_close)` requires:
- `open < close`;
- both instants fall on `session_date` in New York. The UTC date may differ: a 20:00 ET
  close is 00:00 UTC on the next day.

Nothing assumes 09:30–16:00. An early close is simply an earlier `regular_close`.

## The calendar abstraction and coverage

`SessionCalendar(sessions, coverage: DateInterval, *, schedule_provenance, unscheduled_closures=())`:

- **Coverage** is a closed date interval. Inside it the calendar is *complete*: a covered
  date without a session is a non-trading day (weekend, holiday, closure). Outside it,
  nothing is known. Sessions are never inferred from weekdays.
- **Validation:**
  - sessions are in strictly ascending date order, with no duplicate dates;
  - consecutive sessions do not overlap;
  - every session lies inside coverage;
  - unscheduled closures are covered non-session dates.
- **Immutability.** The calendar copies its inputs into tuples, a frozenset and a
  read-only mapping, and rejects attribute assignment. Mutating the caller's list
  afterwards has no effect.

| Operation | Semantics | Failure modes |
|---|---|---|
| `covers(d)` | `start <= d <= end` | — |
| `is_session(d)` | Whether `d` has a session | `OutsideCoverageError` (never "False" for an unknown date) |
| `session(d)` | The session on `d` | `NotATradingSessionError`, `OutsideCoverageError` |
| `previous_session(d)` | Latest session **strictly before** `d`; `d` may be a non-session | `InsufficientCoverageError` if none in coverage |
| `next_session(d)` | Earliest session **strictly after** `d` | `InsufficientCoverageError` |
| `shift(d, n)` | Session `n` sessions after (`n > 0`) or before (`n < 0`) the session on `d`; `n = 0` returns it. `d` **must be a session** | `NotATradingSessionError`, `InsufficientCoverageError` (no clamping) |
| `sessions_in_range(a, b)` | Sessions with `a <= date <= b` (**closed**); both bounds covered | `OutsideCoverageError`; `ValueError` if `a > b` |
| `trailing_sessions(t, n)` | **Exactly** `n` sessions ending **at and including** session `t` | `InsufficientCoverageError` if fewer exist; never truncates |
| `week_sessions(d)` / `final_session_of_week(d)` | Sessions of the Monday–Sunday week containing `d` / its last one, or `None` if the week is empty | `PartialWeekError` unless Monday **and** Sunday are covered; `UnscheduledClosureError` (below) |

Practical consequence: give coverage that ends on a Sunday and extends at least
`horizon_sessions + 1` sessions past the last signal you need.

## Scheduled vs. realized calendars (AMD-2026-12-01-B)

A calendar built from history is a **realized** calendar: it records the sessions that
actually took place. A trader at a decision time knew only the **schedule** announced by
then.
- For scheduled holidays the two agree.
- For an **unexpected closure**, the realized calendar alone would move a week's signal
  to an earlier session. For example, Thursday becomes the final session when an
  unannounced Friday closure is known only in hindsight.

`schedule_provenance` is **required** (no default), so missing provenance can never pass
as proof that every closure was announced in advance:

| Provenance | Session arithmetic | Weekly signal selection |
|---|---|---|
| `UNVERIFIED` (realized sessions only) | Works | **Always** raises `UnverifiedScheduleError`, even for empty weeks |
| `CLOSURES_DECLARED` (supplier attests `unscheduled_closures` is complete) | Works | Raises `UnscheduledClosureError` if a declared closure falls after the week's last realized session; otherwise last session or `None` |

- `unscheduled_closures` contains dates that were still scheduled at the preceding
  session's close but did not trade. A closure announced before that close is an
  ordinary non-session date and is not listed.
- `observation_timing` also raises `UnscheduledClosureError` when a declared unscheduled
  closure lies **between** the signal session and the realized next session. A Friday
  decision intended for Monday is never silently executed on Tuesday. A closure **after**
  execution, inside the label window, is not an error. The fixed horizon counts realized
  sessions.
- Both errors derive from `UnresolvedScheduleError`. A week is **never** silently moved
  earlier and **never** silently turned into "no signal". The future report layer must
  surface these events.
- `CLOSURES_DECLARED` is an attestation. The types cannot verify it; the layer that
  sources a real calendar must, from announcement evidence.
- Execution and label timestamps use realized sessions. They describe what actually
  happened after the decision, and must never feed the decision itself.

**Not implemented (deferred):** schedule-announcement history, historical schedule
revisions, and any closure-resolution policy.

## Weekly signal, execution and label timing

For each Monday–Sunday week (`weekly_signal`, `observation_timing`,
`weekly_observation_timing`):

```
signal_boundary  <=  decision_timestamp  <  execution_timestamp == label_start  <  label_end
```

| Timestamp | Definition |
|---|---|
| `signal_boundary` | Actual `regular_close` of the week's final session (an early close counts as is). The earliest permitted decision |
| `decision_timestamp` | **Caller-supplied**, never defaulted. Must be `>= signal_boundary` and strictly before the next session's open. Otherwise the observation is invalid and is **not rescheduled** (`TimingViolationError`, AMD-2026-12-01-C) |
| `execution_timestamp` | `regular_open` of the next session after the signal session (`next_session`, so holidays are skipped) |
| `label_start` | `== execution_timestamp` |
| `label_end` | `regular_open` of `shift(E, horizon_sessions)`, with the horizon from `PrimaryTargetSpec` (5 in `base.yaml`) |

- **Empty weeks.** A week with no session yields `None`: no signal.
- **Fixed horizon.** The horizon counts sessions, not days, and is independent of the
  rebalance interval. Labels can therefore overlap the next week's execution (for example
  after a Monday holiday), as the contract describes.
- **Missing coverage.** Future coverage gaps raise `InsufficientCoverageError`.
- **Close vs. data arrival.** The close does **not** mean closing prices have arrived. Every
  input must pass the availability check against the decision timestamp
  (AMD-2026-12-01-A).

### Which guarantees are intrinsic and which need the factory

| Guarantee | Direct `ObservationTiming(...)` | `observation_timing(...)` factory |
|---|---|---|
| Aware UTC instants; correct field types | ✓ | ✓ |
| `signal_boundary <= decision < execution` | ✓ | ✓ |
| `execution == label_start` (structural: both are the execution open) | ✓ | ✓ |
| `label_start < label_end`; signal < execution < label-end dates; positive int horizon | ✓ | ✓ |
| Signal session is the calendar's final session of its week, with resolved provenance | — | ✓ |
| Execution session is the **next** session | — | ✓ |
| Label end is **exactly** `horizon_sessions` sessions after execution | — | ✓ |

Research code must use the factories. A directly constructed record can be intrinsically
valid and still not match any calendar. A test demonstrates this.

### Worked example (synthetic calendar with a scheduled Monday holiday)

Coverage is 2026-08-31..2026-10-18. Mon 2026-09-07 is a declared holiday. The decision is
chosen as 18:30 ET. All times are EDT (UTC−4).

| Step | Session | ET | UTC |
|---|---|---|---|
| Signal boundary | Fri 2026-09-04 close | 16:00 | 20:00Z |
| Decision (supplied) | — | Fri 18:30 | 22:30Z |
| Execution = label start | Tue 2026-09-08 open (Monday is the holiday) | 09:30 | 13:30Z |
| Label end (E+5: 09, 10, 11, 14, **15**) | Tue 2026-09-15 open | 09:30 | 13:30Z |

The next week's signal (Fri 09-11) executes Mon 09-14, which is `E+4`. The first label
window therefore ends one session after the next execution: an overlap.

## Causal availability (AMD-2026-12-01-A)

`KnownAt(timestamp, basis, observed_at=None)`, `is_available(known_at, decision)`,
`require_available(...)`:

| `basis` | Meaning | Eligible at decision `D` iff |
|---|---|---|
| `ACTUAL` | Recorded time the fact became available to the intended consumer: not an observation date, not an assumed publication time | `known_at <= D` |
| `CONSERVATIVE_BOUND` | Documented, defensible **latest** availability time, never earlier than actual | `known_at < D` |
| `ESTIMATED` | Best guess with no upper-bound guarantee | **never** (diagnostics only) |
| missing (`None`) | — | **never** |

- An estimate can precede the decision while actual publication follows it, so estimates
  can never authorize use. A regression test covers exactly that case.
- The basis is the caller's **claim**. The type system cannot prove a claimed `ACTUAL` or
  `CONSERVATIVE_BOUND` is supported by evidence. That responsibility belongs to the
  future ingestion and provenance layer. No vendor-specific inference is implemented.
- `observed_at` is the time the fact describes (a session close, a period end). It never
  makes data available, and it must not be later than `known_at`.
- Naive or ambiguous timestamps raise. Results are independent of the timezone the inputs
  are expressed in.

## Tests

All tests use synthetic calendars (`tests/support/synthetic_calendars.py`).
- **Example tests** cover session validation, DST, weekends, Monday and Friday holidays,
  consecutive closures, an empty week, year and leap boundaries, partial weeks, early
  closes, overlaps and missing coverage.
- **Hypothesis properties** cover:
  - shift round-trips;
  - exact lookbacks;
  - strict neighbours;
  - execution after decision, with exact label horizons;
  - **locality**: sessions outside `[week start, label end]` cannot change a computed
    timing;
  - input-mutation isolation.

## Contract amendments

The open contract points from the Phase 1C.1 report were resolved by dated amendments
AMD-2026-12-01-A to -D ([`research_contract_amendments.md`](research_contract_amendments.md)):
- A: closing-price availability;
- B: unexpected closures;
- C: missed execution;
- D: universe lookback timing.

D is realized as `INITIAL_UNIVERSE_V2` (typed fields; see `universe_contract.md`). Its
calendar mapping is as follows. The universe itself is not implemented.
- The 60-session liquidity window is `trailing_sessions(S, 60)`, which includes `S`.
- The 252-session history window is `trailing_sessions(previous_session(S), 252)`.

## Still requires real exchange-calendar validation

- A real NYSE/Nasdaq session list (holidays, early closes, historical closures such as
  2001-09-11..14, 2012-10-29..30, 2018-12-05, 2025-01-09), from a vetted source with
  provenance.
- Whether session times ever differed from 09:30–16:00 outside early closes.
- Announcement times of unscheduled closures, so that a real calendar can honestly
  declare `CLOSURES_DECLARED`. Until then a real calendar is `UNVERIFIED`.
- An adapter evaluating a production calendar library against this abstraction. Deferred
  by decision.
