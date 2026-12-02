"""Invariants of the candidate-universe specification and its frozen versions."""

import json
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from equity_research.config import (
    FROZEN_UNIVERSE_VERSIONS,
    INITIAL_UNIVERSE_V1,
    INITIAL_UNIVERSE_V1_ID,
    INITIAL_UNIVERSE_V2,
    INITIAL_UNIVERSE_V2_ID,
    UniverseSpec,
    config_hash,
    load_yaml_config,
)

POSITIVE_FIELDS = [
    "min_price_usd",
    "liquidity_lookback_sessions",
    "min_median_dollar_volume_usd",
    "min_history_sessions",
    "max_constituents",
]
INTEGER_FIELDS = [
    "liquidity_lookback_sessions",
    "min_history_sessions",
    "max_constituents",
]


def _load(data: object) -> UniverseSpec:
    return load_yaml_config(json.dumps(data), UniverseSpec)


def _v1(**overrides: Any) -> dict[str, Any]:
    return {**INITIAL_UNIVERSE_V1.model_dump(mode="json"), **overrides}


def _v2(**overrides: Any) -> dict[str, Any]:
    return {**INITIAL_UNIVERSE_V2.model_dump(mode="json"), **overrides}


def _experimental(**overrides: Any) -> dict[str, Any]:
    """V2 parameters under a non-frozen version id, so single rules can be varied."""
    return _v2(version="EXPERIMENTAL_TEST", **overrides)


V1_ORIGINAL_JSON: dict[str, Any] = {
    "version": "INITIAL_UNIVERSE_V1",
    "listing_scope": "us_major_exchange",
    "security_type": "common_operating_company_equity",
    "excluded_security_classes": [
        "adr",
        "closed_end_fund",
        "etf_etp",
        "otc_only",
        "preferred",
        "right",
        "spac",
        "unit",
        "warrant",
    ],
    "eligibility_information": "point_in_time",
    "price_reference": "previous_known_price",
    "min_price_usd": 5.0,
    "liquidity_lookback_sessions": 60,
    "min_median_dollar_volume_usd": 20_000_000.0,
    "min_history_sessions": 252,
    "ranking_metric": "lagged_median_dollar_volume",
    "max_constituents": 1000,
}
"""INITIAL_UNIVERSE_V1 exactly as registered in Phase 1A (commit ae26beb)."""

V1_PHASE_1A_HASH = "52446149b693b881cecc539d8f217cf7ea91247f8387a21968f7f2adeb76536e"
"""config_hash(INITIAL_UNIVERSE_V1) computed with the Phase 1A code at commit ae26beb."""

V2_TIMING = {
    "price_reference": "signal_session_unadjusted_close",
    "observation_availability": "known_by_decision_timestamp",
    "liquidity_window": "through_signal_session",
    "history_window": "strictly_before_signal_session",
    "missing_observation_policy": "no_truncation_extension_or_substitution",
}
TIMING_FIELDS = [k for k in V2_TIMING if k != "price_reference"]


# -- V1 (original) and V2 (successor) ---------------------------------------------------------


def test_v1_retains_its_original_values_serialization_and_hash() -> None:
    assert INITIAL_UNIVERSE_V1.model_dump(mode="json") == V1_ORIGINAL_JSON
    assert config_hash(INITIAL_UNIVERSE_V1) == V1_PHASE_1A_HASH
    assert not INITIAL_UNIVERSE_V1.has_explicit_timing_semantics
    assert all(getattr(INITIAL_UNIVERSE_V1, f) is None for f in TIMING_FIELDS)
    assert _load(V1_ORIGINAL_JSON) == INITIAL_UNIVERSE_V1


def test_v2_has_intended_timing_semantics_and_v1_thresholds() -> None:
    v2 = INITIAL_UNIVERSE_V2
    assert v2.version == "INITIAL_UNIVERSE_V2"
    assert v2.has_explicit_timing_semantics
    assert v2.price_reference == "signal_session_unadjusted_close"
    assert v2.observation_availability == "known_by_decision_timestamp"
    assert v2.liquidity_window == "through_signal_session"
    assert v2.history_window == "strictly_before_signal_session"
    assert v2.missing_observation_policy == "no_truncation_extension_or_substitution"
    shared = set(V1_ORIGINAL_JSON) - {"version", "price_reference"}
    v1_json, v2_json = INITIAL_UNIVERSE_V1.model_dump(mode="json"), v2.model_dump(mode="json")
    assert {k: v2_json[k] for k in shared} == {k: v1_json[k] for k in shared}
    assert set(v2_json) - set(v1_json) == set(TIMING_FIELDS)


def test_v1_and_v2_have_distinct_hashes() -> None:
    assert config_hash(INITIAL_UNIVERSE_V1) != config_hash(INITIAL_UNIVERSE_V2)


def test_v1_cannot_be_silently_redefined_as_v2() -> None:
    with pytest.raises(ValidationError, match="frozen universe version"):
        _load(_v2(version=INITIAL_UNIVERSE_V1_ID))
    for field, value in V2_TIMING.items():
        with pytest.raises(ValidationError):
            _load(_v1(**{field: value}))


@pytest.mark.parametrize("field", list(V2_TIMING))
def test_v2_cannot_be_silently_redefined(field: str) -> None:
    with pytest.raises(ValidationError):
        _load(_v2(**{field: None}))  # dropping a timing rule
    with pytest.raises(ValidationError):
        _load({k: v for k, v in _v2().items() if k != field})
    with pytest.raises(ValidationError, match="frozen universe version"):
        _load(_v2(min_price_usd=1.0))


def test_v2_cannot_revert_to_v1_semantics() -> None:
    v1_semantics = {k: v for k, v in V1_ORIGINAL_JSON.items() if k != "version"}
    with pytest.raises(ValidationError):
        _load({"version": INITIAL_UNIVERSE_V2_ID, **v1_semantics})


def test_new_versions_must_declare_complete_timing_semantics() -> None:
    legacy_style = {**V1_ORIGINAL_JSON, "version": "EXPERIMENTAL_TEST"}
    with pytest.raises(ValidationError, match="must declare its timing semantics"):
        _load(legacy_style)
    with pytest.raises(ValidationError, match="declared completely"):
        _load(_experimental(history_window=None))
    with pytest.raises(ValidationError, match="signal_session_unadjusted_close"):
        _load(_experimental(price_reference="previous_known_price"))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("liquidity_window", "strictly_before_signal_session"),
        ("history_window", "through_signal_session"),
        ("observation_availability", "known_by_signal_close"),
        ("missing_observation_policy", "forward_fill"),
        ("price_reference", "adjusted_close"),
    ],
)
def test_alternative_timing_semantics_are_not_representable(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        _load(_experimental(**{field: value}))


def test_initial_universe_v1_matches_contract() -> None:
    assert INITIAL_UNIVERSE_V1.version == "INITIAL_UNIVERSE_V1"
    assert INITIAL_UNIVERSE_V1.min_price_usd == 5.0
    assert INITIAL_UNIVERSE_V1.liquidity_lookback_sessions == 60
    assert INITIAL_UNIVERSE_V1.min_median_dollar_volume_usd == 20_000_000.0
    assert INITIAL_UNIVERSE_V1.min_history_sessions == 252
    assert INITIAL_UNIVERSE_V1.max_constituents == 1000
    assert INITIAL_UNIVERSE_V1.eligibility_information == "point_in_time"
    assert set(INITIAL_UNIVERSE_V1.excluded_security_classes) == {
        "adr",
        "closed_end_fund",
        "etf_etp",
        "otc_only",
        "preferred",
        "right",
        "spac",
        "unit",
        "warrant",
    }


@given(field=st.sampled_from(POSITIVE_FIELDS), value=st.integers(max_value=0))
def test_zero_or_negative_thresholds_rejected(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        _load(_experimental(**{field: value}))


@given(
    field=st.sampled_from(["min_price_usd", "min_median_dollar_volume_usd"]),
    value=st.floats(max_value=0, allow_nan=False, allow_infinity=False),
)
def test_non_positive_usd_thresholds_rejected(field: str, value: float) -> None:
    with pytest.raises(ValidationError):
        _load(_experimental(**{field: value}))


@pytest.mark.parametrize("field", INTEGER_FIELDS)
@pytest.mark.parametrize("value", [60.0, 60.5, "60", True])
def test_session_and_count_fields_require_integers(field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        _load(_experimental(**{field: value}))


@given(
    lookback=st.integers(min_value=2, max_value=2_000),
    shortfall=st.integers(min_value=1, max_value=2_000),
)
def test_history_shorter_than_liquidity_lookback_rejected(lookback: int, shortfall: int) -> None:
    history = max(1, lookback - shortfall)
    with pytest.raises(ValidationError, match="min_history_sessions"):
        _load(_experimental(liquidity_lookback_sessions=lookback, min_history_sessions=history))


def test_duplicate_exclusions_rejected() -> None:
    with pytest.raises(ValidationError, match="duplicates"):
        _load(_experimental(excluded_security_classes=["adr", "adr", "spac"]))


@given(order=st.permutations(list(INITIAL_UNIVERSE_V1.excluded_security_classes)))
def test_exclusion_order_is_canonicalized(order: list[str]) -> None:
    assert _load(_v1(excluded_security_classes=order)) == INITIAL_UNIVERSE_V1


def test_unknown_security_class_rejected() -> None:
    with pytest.raises(ValidationError):
        _load(_experimental(excluded_security_classes=["adr", "bitcoin_trust"]))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("min_price_usd", 1.0),
        ("liquidity_lookback_sessions", 20),
        ("min_median_dollar_volume_usd", 10_000_000.0),
        ("min_history_sessions", 504),
        ("max_constituents", 500),
        ("excluded_security_classes", ["etf_etp", "spac"]),
    ],
)
def test_frozen_version_cannot_be_redefined(field: str, value: object) -> None:
    with pytest.raises(ValidationError, match="frozen universe version"):
        _load(_v1(**{field: value}))
    with pytest.raises(ValidationError, match="frozen universe version"):
        _load(_v2(**{field: value}))
    # The same rule change is representable under a new version identifier.
    assert _load(_experimental(**{field: value})).version == "EXPERIMENTAL_TEST"


def test_every_frozen_version_validates() -> None:
    for version, params in FROZEN_UNIVERSE_VERSIONS.items():
        assert _load({"version": version, **params}).version == version
    assert set(FROZEN_UNIVERSE_VERSIONS) == {INITIAL_UNIVERSE_V1_ID, INITIAL_UNIVERSE_V2_ID}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("eligibility_information", "current_membership"),
        ("security_type", "any_equity"),
        ("listing_scope", "otc"),
    ],
)
def test_non_point_in_time_or_broader_scopes_not_representable(field: str, value: str) -> None:
    with pytest.raises(ValidationError):
        _load(_experimental(**{field: value}))
