# equity-research

An empirical research project that tests whether a systematic, long-only, weekly
U.S. equity strategy has a robust edge after costs. It is built so that results can
be trusted, and a negative result is an acceptable outcome.

## Phase 1: research correctness, not ML

Phase 1 builds the foundations every later result depends on: point-in-time data,
a survivorship-free universe, correct signal/execution timing, cost-aware evaluation,
and reproducible experiment manifests. Phase 1 involves no machine learning and no
broker integration.

Phase progression (high level):

1. **Phase 1:** contracts, data audit and normalization, universe, labels, simple
   baselines, and an evaluation harness. Implemented so far: 1A (repository foundation
   and typed research contracts) and 1C.1 (a vendor-independent exchange calendar and
   causal timing layer, validated on synthetic calendars only; see
   [`docs/calendar_and_timing.md`](docs/calendar_and_timing.md)), 1C.2 (security identity
   and point-in-time reference records,
   [`docs/security_identity_and_temporal_records.md`](docs/security_identity_and_temporal_records.md)),
   1C.3A (exact portfolio accounting and stock splits), 1C.3B (ordinary USD cash
   dividends) ([`docs/portfolio_accounting.md`](docs/portfolio_accounting.md)) and 1C.3C
   (mandatory acquisitions, spinoffs and terminal outcomes,
   [`docs/corporate_actions.md`](docs/corporate_actions.md)). All are validated on
   synthetic data only. The cumulative review, with limitations and known performance
   limits, is in [`docs/phase_1c_integration_review.md`](docs/phase_1c_integration_review.md).
   No real-data ingestion, universe construction, labels or backtester exist yet.
   Phase 1D prepares for licensed vendor data in stages:
   - **1D.1A** (implemented): private storage outside the repository, runtime-only
     credentials and publication safeguards
     ([`docs/private_data_management.md`](docs/private_data_management.md)).
   - **1D.1B** (implemented): a deterministic vendor API client and validation probes,
     tested on synthetic responses only; no live request has been made
     ([`docs/data_probe_infrastructure.md`](docs/data_probe_infrastructure.md)).
   - **1D.1C** (implemented): the remaining probes, offline cross-run comparisons and an
     acceptance-criteria evaluator, all tested on synthetic responses; the trial itself
     is pre-registered privately.
   - **1D.2**: a controlled vendor trial and empirical validation.
   - **1D.3**: conditional production ingestion.

   Performance engineering of the accounting and reference layers (see the Phase 1C
   review) must precede full-scale historical backtests. Vendor limitations never
   weaken accounting or causal guarantees.
2. **Phase 2:** model development and tuning. This starts only after the final
   holdout is frozen.
3. **Later:** single evaluation on the final holdout, then any consideration of live
   operation.

## Research contracts

Frozen decisions live in [`docs/`](docs/). Their machine-readable form is
[`configs/phase1/base.yaml`](configs/phase1/base.yaml), validated by
`equity_research.config`:

- [Research contract](docs/research_contract.md)
- [Universe contract (`INITIAL_UNIVERSE_V2`; original `INITIAL_UNIVERSE_V1`)](docs/universe_contract.md)
- [Contract amendments](docs/research_contract_amendments.md)
- [Time and execution contract](docs/time_and_execution_contract.md)
- [Data contract](docs/data_contract.md)
- [Experiment contract](docs/experiment_contract.md)

## Setup

Requires [uv](https://docs.astral.sh/uv/). Python 3.12 is pinned in `.python-version`,
and uv installs it if needed.

```sh
uv sync
```

## Validation

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run pyright
git diff --check
```

Set `HYPOTHESIS_PROFILE=ci` to make property-based tests derandomized.

## Credentials and licensed data

Do not add data-vendor or broker credentials, API keys, or tokens to this repository.
Credentials are supplied at runtime through environment variables. Licensed data lives
in a private root outside the repository. No broker is integrated. The vendor probe
client is offline unless explicitly run with `--live` and a request budget.

Once per clone, activate the pre-commit publication guard and create the private root:

```sh
uv run python -m equity_research.private_data.publication_guard install
uv run python -m equity_research.private_data.storage init
```

See [`docs/private_data_management.md`](docs/private_data_management.md). These are
safeguards against mistakes, not security boundaries.
