"""Candidate-universe specification. See ``docs/universe_contract.md``.

This module describes eligibility rules only; it does not construct a universe.

Versions:

* ``INITIAL_UNIVERSE_V1`` is the original specification. Its registered values are kept
  exactly as first frozen. Its lookback timing was never specified, so its timing-semantics
  fields are absent (``None``) and are omitted from serialization. V1's serialized form and
  hash are therefore unchanged.
* ``INITIAL_UNIVERSE_V2`` is V1's deliberate pre-experiment successor (2026-12-01). It has
  the same thresholds and exclusions, with explicit, typed timing semantics. It is the
  canonical universe for Phase-1 research.
"""

from collections.abc import Mapping
from typing import Any, Literal, Self

from pydantic import Field, field_validator, model_validator

from equity_research.config._base import (
    FrozenMap,
    FrozenModel,
    Identifier,
    PositiveCount,
    PositiveSessions,
    PositiveUsd,
)

ExcludedSecurityClass = Literal[
    "adr",
    "closed_end_fund",
    "etf_etp",
    "otc_only",
    "preferred",
    "right",
    "spac",
    "unit",
    "warrant",
]

PriceReference = Literal["previous_known_price", "signal_session_unadjusted_close"]
"""``previous_known_price``: V1's original, timing-unspecified wording.
``signal_session_unadjusted_close``: the signal session's historically unadjusted close."""

ObservationAvailability = Literal["known_by_decision_timestamp"]
"""Every observation a rule uses must be available (``known_at``) by the decision
timestamp. Otherwise it is missing, never replaced."""

LiquidityWindow = Literal["through_signal_session"]
"""The liquidity lookback is the N regular sessions ending with and including the signal
session."""

HistoryWindow = Literal["strictly_before_signal_session"]
"""The minimum-history count uses regular sessions strictly preceding the signal session."""

MissingObservationPolicy = Literal["no_truncation_extension_or_substitution"]
"""Missing observations never shorten a window, extend it to collect more rows, or substitute
older data. The resulting eligibility outcome is left to the universe implementation."""

TIMING_SEMANTICS_FIELDS = (
    "observation_availability",
    "liquidity_window",
    "history_window",
    "missing_observation_policy",
)

INITIAL_UNIVERSE_V1_ID = "INITIAL_UNIVERSE_V1"
INITIAL_UNIVERSE_V2_ID = "INITIAL_UNIVERSE_V2"

_INITIAL_UNIVERSE_V1_PARAMETERS: dict[str, Any] = {
    "listing_scope": "us_major_exchange",
    "security_type": "common_operating_company_equity",
    "excluded_security_classes": (
        "adr",
        "closed_end_fund",
        "etf_etp",
        "otc_only",
        "preferred",
        "right",
        "spac",
        "unit",
        "warrant",
    ),
    "eligibility_information": "point_in_time",
    "price_reference": "previous_known_price",
    "min_price_usd": 5.0,
    "liquidity_lookback_sessions": 60,
    "min_median_dollar_volume_usd": 20_000_000.0,
    "min_history_sessions": 252,
    "ranking_metric": "lagged_median_dollar_volume",
    "max_constituents": 1000,
}

# Parameters of each frozen universe version. A spec that claims one of these version
# identifiers must match it exactly; changing a rule requires a new version identifier.
# Read-only at runtime so a definition cannot be altered after import.
FROZEN_UNIVERSE_VERSIONS: Mapping[str, Mapping[str, Any]] = FrozenMap(
    {
        INITIAL_UNIVERSE_V1_ID: FrozenMap(_INITIAL_UNIVERSE_V1_PARAMETERS),
        INITIAL_UNIVERSE_V2_ID: FrozenMap(
            {
                **_INITIAL_UNIVERSE_V1_PARAMETERS,
                "price_reference": "signal_session_unadjusted_close",
                "observation_availability": "known_by_decision_timestamp",
                "liquidity_window": "through_signal_session",
                "history_window": "strictly_before_signal_session",
                "missing_observation_policy": "no_truncation_extension_or_substitution",
            }
        ),
    }
)


def _unspecified(value: object) -> bool:
    return value is None


class UniverseSpec(FrozenModel):
    version: Identifier
    listing_scope: Literal["us_major_exchange"]
    security_type: Literal["common_operating_company_equity"]
    excluded_security_classes: tuple[ExcludedSecurityClass, ...]
    eligibility_information: Literal["point_in_time"]
    price_reference: PriceReference
    min_price_usd: PositiveUsd
    liquidity_lookback_sessions: PositiveSessions
    min_median_dollar_volume_usd: PositiveUsd
    min_history_sessions: PositiveSessions
    ranking_metric: Literal["lagged_median_dollar_volume"]
    max_constituents: PositiveCount
    # Timing semantics. Absent (None) only for the original INITIAL_UNIVERSE_V1, which never
    # specified them; omitted from serialization when absent, so V1's form is unchanged.
    observation_availability: ObservationAvailability | None = Field(
        default=None, exclude_if=_unspecified
    )
    liquidity_window: LiquidityWindow | None = Field(default=None, exclude_if=_unspecified)
    history_window: HistoryWindow | None = Field(default=None, exclude_if=_unspecified)
    missing_observation_policy: MissingObservationPolicy | None = Field(
        default=None, exclude_if=_unspecified
    )

    @property
    def has_explicit_timing_semantics(self) -> bool:
        return all(getattr(self, name) is not None for name in TIMING_SEMANTICS_FIELDS)

    @field_validator("excluded_security_classes")
    @classmethod
    def _unique_and_canonically_ordered(
        cls, value: tuple[ExcludedSecurityClass, ...]
    ) -> tuple[ExcludedSecurityClass, ...]:
        if len(set(value)) != len(value):
            raise ValueError("excluded_security_classes contains duplicates")
        return tuple(sorted(value))

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.min_history_sessions < self.liquidity_lookback_sessions:
            raise ValueError(
                "min_history_sessions must be >= liquidity_lookback_sessions so the "
                "liquidity filter is computable from prior history"
            )
        timing = {name: getattr(self, name) for name in TIMING_SEMANTICS_FIELDS}
        if all(value is None for value in timing.values()):
            if self.version != INITIAL_UNIVERSE_V1_ID:
                raise ValueError(
                    f"{self.version} must declare its timing semantics {list(timing)}; only the "
                    f"original {INITIAL_UNIVERSE_V1_ID} leaves them unspecified"
                )
        elif any(value is None for value in timing.values()):
            missing = sorted(name for name, value in timing.items() if value is None)
            raise ValueError(f"timing semantics must be declared completely; missing {missing}")
        elif self.price_reference != "signal_session_unadjusted_close":
            raise ValueError(
                "explicit timing semantics require price_reference "
                "'signal_session_unadjusted_close'"
            )
        frozen = FROZEN_UNIVERSE_VERSIONS.get(self.version)
        if frozen is not None:
            actual = self.model_dump(exclude={"version"})
            diffs = sorted(
                k for k in frozen.keys() | actual.keys() if frozen.get(k) != actual.get(k)
            )
            if diffs:
                raise ValueError(
                    f"{self.version} is a frozen universe version; fields {diffs} differ from "
                    "its definition. Define a new version instead of redefining this one."
                )
        return self


INITIAL_UNIVERSE_V1 = UniverseSpec.model_validate(
    {"version": INITIAL_UNIVERSE_V1_ID, **FROZEN_UNIVERSE_VERSIONS[INITIAL_UNIVERSE_V1_ID]}
)
"""The original specification. Not usable in a ``Phase1Config``: its timing is unspecified."""

INITIAL_UNIVERSE_V2 = UniverseSpec.model_validate(
    {"version": INITIAL_UNIVERSE_V2_ID, **FROZEN_UNIVERSE_VERSIONS[INITIAL_UNIVERSE_V2_ID]}
)
"""The canonical Phase-1 universe: V1's thresholds with explicit timing semantics."""
