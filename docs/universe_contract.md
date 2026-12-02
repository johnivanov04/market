# Universe contract: `INITIAL_UNIVERSE_V1` (original) and `INITIAL_UNIVERSE_V2` (canonical)

> **Since 2026-12-01 the canonical universe is `INITIAL_UNIVERSE_V2`** (see
> [below](#initial_universe_v2-2026-12-01)). The rules in the next sections are
> `INITIAL_UNIVERSE_V1` exactly as originally frozen. They remain registered and
> unchanged.

Status: **frozen**. `INITIAL_UNIVERSE_V1` may not be redefined. Any change to a rule
below requires a new version identifier (for example `UNIVERSE_V2`), recorded here
with its date and rationale. The code enforces this: a `UniverseSpec` that claims
`INITIAL_UNIVERSE_V1` but differs from its frozen parameters fails validation
(`equity_research.config.universe.FROZEN_UNIVERSE_VERSIONS`).

Not yet implemented. This document specifies eligibility rules only.

## Point-in-time principle

At every historical signal timestamp, eligibility is decided using **only information
available by that timestamp**. Current index membership, current listing status,
current security type, current ticker, or any later reclassification must **never**
be used to decide historical eligibility. Securities that later delisted, merged or
went bankrupt must be present in the historical universe while they were eligible.

## Candidate security

A security is a candidate at a signal timestamp if, as known at that timestamp:

1. **Listing:** it is listed on a major U.S. exchange (`listing_scope: us_major_exchange`).
2. **Type:** it is common equity of an operating company.
3. **Exclusions (initially):**
   - ETFs / ETPs
   - closed-end funds
   - preferred shares
   - warrants
   - rights
   - units
   - SPACs
   - OTC-only securities
   - ADRs
4. **Price:** previous known price >= **$5.00**. This is the most recent price
   available at the signal timestamp, raw and unadjusted for later corporate actions.
5. **Liquidity:** median daily dollar volume over the prior **60** regular sessions
   >= **$20,000,000**.
6. **History:** at least **252** prior regular trading sessions of history.

> **V1 is not redefined.** V1 never specified whether these windows include the signal
> session, or how missing observations are handled. Rather than reinterpret V1, those
> timing semantics are fixed in its successor `INITIAL_UNIVERSE_V2` (below).

## Size cap

Among candidates, retain at most the **1,000** securities with the highest lagged
60-session median dollar volume.

## Open questions for the data-coverage audit

These points do not change the rules above. They must be resolved, and recorded as
a new version if necessary, before the universe is implemented:

- The exact venue list behind "major U.S. exchange", for example whether Cboe-listed
  common stocks are included.
- Tie-breaking at the 1,000 boundary. It must be deterministic and must not use
  future information.
- How the vendor's security-type classification maps onto the exclusion list, and
  whether that classification is itself point-in-time.
- The treatment of trading halts and sessions with missing volume in the 60-session
  median.
- Whether "history" counts sessions under the stable security identifier across
  ticker changes. The intended answer is yes.

## `INITIAL_UNIVERSE_V2` (2026-12-01)

**Rationale.** AMD-2026-12-01-D
([`research_contract_amendments.md`](research_contract_amendments.md)) fixes lookback and
price timing that V1 left unspecified, and narrows V1's "most recent price available" to
the signal session's close. Under this contract's own rule, that is a rule change, so it
gets a new version identifier instead of redefining V1. V2 is V1's **deliberate
pre-experiment successor**. No experiment has used V1.

**Unchanged from V1:**
- listing scope and security type;
- all nine exclusions;
- point-in-time eligibility;
- the $5.00 / 60-session / $20,000,000 / 252-session / 1,000-constituent thresholds;
- ranking by lagged median dollar volume.

**Changed timing semantics.** `S` is the signal session and `D` the decision timestamp.
Each item is a typed field of `UniverseSpec`, pinned in `FROZEN_UNIVERSE_VERSIONS`:

| Rule | V1 (original) | V2 (`base.yaml`) |
|---|---|---|
| Price reference (`price_reference`) | `previous_known_price`: "most recent price available at the signal timestamp" | `signal_session_unadjusted_close`: the historically unadjusted close of `S` |
| Availability (`observation_availability`) | unspecified | `known_by_decision_timestamp`: every observation used must be available by `D` |
| Liquidity window (`liquidity_window`) | "prior 60 regular sessions" (inclusion of `S` unspecified) | `through_signal_session`: 60 sessions ending with and including `S` |
| History window (`history_window`) | "252 prior regular trading sessions" (unspecified) | `strictly_before_signal_session`: 252 sessions before `S` |
| Missing observations (`missing_observation_policy`) | unspecified | `no_truncation_extension_or_substitution`: never shorten, extend or back-fill a window |

**Enforcement:**
- V1's registered values and serialization are unchanged. Its config hash equals the
  Phase 1A hash, which a test pins.
- Only V1 may leave timing unspecified. Any other version must declare all timing fields.
- `Phase1Config` rejects a universe without explicit timing.
- Redefining either frozen version fails validation.

**Still open for the universe implementation (not decided by V2):**
- What happens to a **security** whose required observations within a window are
  missing, halted or unavailable by `D`. Ineligibility is the obvious candidate, but it is
  not yet decided.
- How exchange-session history (the calendar) is distinguished from the security's own
  observed history, including across ticker changes.
- The open questions listed above.

**Vendor suitability.** The vendor audits in `docs/vendor_evidence/` and
`docs/vendor_evaluation.md` are historical records evaluated against V1. Any eventual
vendor approval must reassess suitability against V2's requirements. The key ones are
point-in-time availability timestamps for the signal-session close, and the
availability-basis rules of AMD-2026-12-01-A.

## Amendments

- 2026-12-01: AMD-2026-12-01-D introduces `INITIAL_UNIVERSE_V2` (above).
  `INITIAL_UNIVERSE_V1` is unchanged.
