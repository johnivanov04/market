"""B. Effective time, C. knowledge time, D. revisions, conflicts and structural validation."""

from datetime import UTC, date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from equity_research.calendar import AvailabilityBasis, NaiveTimestampError
from equity_research.security import (
    Assertion,
    Conflict,
    ConflictingAssertionsError,
    EffectiveInterval,
    InstrumentType,
    InstrumentTypeFact,
    InvalidReferenceDataError,
    NoEligibleInformation,
    NoEligibleInformationError,
    RecordId,
    ReferenceStore,
    Resolved,
    Retraction,
    SecurityId,
    SymbolNamespace,
    TickerFact,
    UnresolvedIdentityError,
    VehicleType,
    VehicleTypeFact,
    VendorIdFact,
    VendorNamespace,
    VendorSecurityId,
    require_resolved,
)
from support.synthetic_references import SRC_A, SRC_B, assertion, known, prov, retraction, ts

US = SymbolNamespace("US")
S1, S2 = SecurityId("S1"), SecurityId("S2")
BOUND = AvailabilityBasis.CONSERVATIVE_BOUND
ESTIMATED = AvailabilityBasis.ESTIMATED


# -- B. effective time ---------------------------------------------------------------------------


def test_half_open_interval_boundaries() -> None:
    interval = EffectiveInterval(date(2026, 3, 2), date(2026, 3, 9))
    assert interval.contains(date(2026, 3, 2))  # inclusive start
    assert interval.contains(date(2026, 3, 8))
    assert not interval.contains(date(2026, 3, 9))  # exclusive end
    assert not interval.contains(date(2026, 3, 1))


def test_open_ended_interval() -> None:
    interval = EffectiveInterval(date(2026, 3, 2))
    assert interval.end is None
    assert interval.contains(date(2099, 12, 31))


@pytest.mark.parametrize(
    ("start", "end"),
    [(date(2026, 3, 2), date(2026, 3, 2)), (date(2026, 3, 9), date(2026, 3, 2))],
    ids=["empty", "inverted"],
)
def test_invalid_intervals_rejected(start: date, end: date) -> None:
    with pytest.raises(ValueError, match="empty or inverted"):
        EffectiveInterval(start, end)


def test_interval_dates_must_be_dates_not_timestamps() -> None:
    with pytest.raises(TypeError):
        EffectiveInterval(datetime(2026, 3, 2, tzinfo=UTC))  # type: ignore[arg-type]


def test_store_boundaries_follow_half_open_semantics() -> None:
    store = ReferenceStore(
        [
            assertion(
                "t1", TickerFact(S1, US, "ABC"), date(2026, 3, 2), date(2026, 3, 9), ts(2026, 1, 1)
            )
        ]
    )
    decision = ts(2026, 6, 1)
    assert isinstance(store.ticker_of(S1, US, on=date(2026, 3, 2), decision=decision), Resolved)
    assert (
        store.ticker_of(S1, US, on=date(2026, 3, 9), decision=decision) == NoEligibleInformation()
    )


def test_announced_future_change_is_not_effective_prematurely() -> None:
    # Announced and known on 2026-03-02; the change takes effect 2026-06-01.
    announced = ts(2026, 3, 2)
    store = ReferenceStore(
        [
            assertion("t0", TickerFact(S1, US, "OLD"), date(2020, 1, 1), None, ts(2020, 1, 1)),
            assertion(
                "t1",
                TickerFact(S1, US, "OLD"),
                date(2020, 1, 1),
                date(2026, 6, 1),
                announced,
                supersedes=["t0"],
            ),
            assertion("t2", TickerFact(S1, US, "NEW"), date(2026, 6, 1), None, announced),
        ]
    )
    decision = ts(2026, 3, 3)
    t1 = store.records[1]
    assert isinstance(t1, Assertion)
    assert store.ticker_of(S1, US, on=date(2026, 5, 29), decision=decision) == Resolved(
        "OLD", (t1,)
    )
    new = store.ticker_of(S1, US, on=date(2026, 6, 1), decision=decision)
    assert isinstance(new, Resolved)
    assert new.value == "NEW"
    # Known before effective: the knowledge time precedes the effective start, and that is valid.
    assert store.records[2].known_at.timestamp < datetime(2026, 6, 1, tzinfo=UTC)


def test_overlapping_conflicting_assignments_are_explicitly_ambiguous() -> None:
    store = ReferenceStore(
        [
            assertion("t1", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, ts(2026, 1, 1)),
            assertion(
                "t2",
                TickerFact(S2, US, "ABC"),
                date(2026, 3, 1),
                None,
                ts(2026, 3, 1),
                source=SRC_B,
            ),
        ]
    )
    decision = ts(2026, 6, 1)
    before = store.security_for_ticker(US, "ABC", on=date(2026, 2, 1), decision=decision)
    assert isinstance(before, Resolved)
    assert before.value == S1
    during = store.security_for_ticker(US, "ABC", on=date(2026, 4, 1), decision=decision)
    assert isinstance(during, Conflict)
    assert during.values == (S1, S2)
    with pytest.raises(UnresolvedIdentityError):
        require_resolved(during)
    (finding,) = [
        f for f in store.conflicts(decision) if f.rule == "ticker assigned to several securities"
    ]
    assert finding.overlap == EffectiveInterval(date(2026, 3, 1))


# -- C. knowledge time ---------------------------------------------------------------------------


def single(basis: AvailabilityBasis, known_ts: datetime) -> ReferenceStore:
    return ReferenceStore(
        [assertion("t1", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, known_ts, basis=basis)]
    )


def holder(store: ReferenceStore, decision: datetime) -> object:
    return store.security_for_ticker(US, "ABC", on=date(2026, 1, 5), decision=decision)


def test_facts_not_yet_available_cannot_be_queried() -> None:
    store = single(AvailabilityBasis.ACTUAL, ts(2026, 1, 10))
    assert holder(store, ts(2026, 1, 9)) == NoEligibleInformation()
    assert isinstance(holder(store, ts(2026, 1, 10)), Resolved)


def test_actual_availability_at_decision_is_accepted() -> None:
    at = ts(2026, 1, 10, 18, 30)
    assert isinstance(holder(single(AvailabilityBasis.ACTUAL, at), at), Resolved)


def test_conservative_bound_must_be_strictly_before_decision() -> None:
    at = ts(2026, 1, 10, 18, 30)
    store = single(BOUND, at)
    assert holder(store, at) == NoEligibleInformation()
    assert isinstance(holder(store, at + timedelta(microseconds=1)), Resolved)


def test_estimated_availability_is_never_eligible() -> None:
    store = single(ESTIMATED, ts(2026, 1, 1))
    for decision in (ts(2026, 1, 1), ts(2026, 6, 1), ts(2030, 1, 1)):
        assert holder(store, decision) == NoEligibleInformation()


def test_naive_timestamps_rejected() -> None:
    with pytest.raises(NaiveTimestampError):
        known(datetime(2026, 1, 1, 12))
    with pytest.raises(NaiveTimestampError):
        holder(single(AvailabilityBasis.ACTUAL, ts(2026, 1, 1)), datetime(2026, 2, 1))


def test_equivalent_timezone_representations_are_identical() -> None:
    at = ts(2026, 1, 10, 23, 30)  # 18:30 ET
    in_new_york = at.astimezone(ZoneInfo("America/New_York"))
    in_tokyo = at.astimezone(timezone(timedelta(hours=9)))
    a = ReferenceStore(
        [assertion("t1", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, in_new_york)]
    )
    b = ReferenceStore(
        [assertion("t1", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, in_tokyo)]
    )
    for decision in (at, in_new_york, in_tokyo, at - timedelta(seconds=1)):
        assert holder(a, decision) == holder(b, decision)


# -- D. revisions ----------------------------------------------------------------------------


def corrected_assignment() -> ReferenceStore:
    """2026-01-01: ABC -> S1, open-ended. 2026-06-04: correction, the assignment ended 06-01."""
    return ReferenceStore(
        [
            assertion("orig", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, ts(2026, 1, 1)),
            assertion(
                "fix",
                TickerFact(S1, US, "ABC"),
                date(2026, 1, 1),
                date(2026, 6, 1),
                ts(2026, 6, 4),
                supersedes=["orig"],
            ),
        ]
    )


def test_regression_knowledge_filter_precedes_revision_selection() -> None:
    """Choosing the newest revision first and filtering by knowledge second would leak the
    June 4 correction into a June 2 decision. Here it must not."""
    store = corrected_assignment()
    as_of_june_2 = store.security_for_ticker(
        US, "ABC", on=date(2026, 6, 2), decision=ts(2026, 6, 2)
    )
    assert isinstance(as_of_june_2, Resolved)
    assert as_of_june_2.value == S1
    assert [a.record_id for a in as_of_june_2.support] == [RecordId("orig")]


def test_later_cutoff_reveals_the_correction() -> None:
    store = corrected_assignment()
    later = ts(2026, 6, 5)
    assert (
        store.security_for_ticker(US, "ABC", on=date(2026, 6, 2), decision=later)
        == NoEligibleInformation()
    )
    before_end = store.security_for_ticker(US, "ABC", on=date(2026, 5, 29), decision=later)
    assert isinstance(before_end, Resolved)
    assert [a.record_id for a in before_end.support] == [RecordId("fix")]
    assert len(store.records) == 2  # both assertions retained


def test_late_arriving_classification_change() -> None:
    # Vehicle known as a SPAC. The business combination closed 2026-03-02 but the source
    # only published the reclassification on 2026-03-10.
    published = ts(2026, 3, 10)
    store = ReferenceStore(
        [
            assertion(
                "v0",
                VehicleTypeFact(S1, VehicleType.SPECIAL_PURPOSE_ACQUISITION_COMPANY),
                date(2025, 1, 2),
                None,
                ts(2025, 1, 2),
            ),
            assertion(
                "v1",
                VehicleTypeFact(S1, VehicleType.SPECIAL_PURPOSE_ACQUISITION_COMPANY),
                date(2025, 1, 2),
                date(2026, 3, 2),
                published,
                supersedes=["v0"],
            ),
            assertion(
                "v2",
                VehicleTypeFact(S1, VehicleType.OPERATING_COMPANY),
                date(2026, 3, 2),
                None,
                published,
            ),
            assertion(
                "i0",
                InstrumentTypeFact(S1, InstrumentType.COMMON_EQUITY),
                date(2025, 1, 2),
                None,
                ts(2025, 1, 2),
            ),
        ]
    )
    on = date(2026, 3, 5)

    def vehicle(decision: datetime) -> object:
        result = store.vehicle_type(S1, on=on, decision=decision)
        assert isinstance(result, Resolved)
        return result.value  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]

    assert vehicle(ts(2026, 3, 5)) == VehicleType.SPECIAL_PURPOSE_ACQUISITION_COMPANY
    assert vehicle(ts(2026, 3, 11)) == VehicleType.OPERATING_COMPANY
    # The instrument type is an independent dimension and did not change.
    instrument = store.instrument_type(S1, on=on, decision=ts(2026, 3, 11))
    assert isinstance(instrument, Resolved)
    assert instrument.value == InstrumentType.COMMON_EQUITY


def test_conflicting_sources_remain_unresolved_until_an_available_resolution() -> None:
    store = ReferenceStore(
        [
            assertion(
                "a1",
                InstrumentTypeFact(S1, InstrumentType.COMMON_EQUITY),
                date(2026, 1, 2),
                None,
                ts(2026, 1, 2),
            ),
            assertion(
                "b1",
                InstrumentTypeFact(S1, InstrumentType.DEPOSITARY_RECEIPT),
                date(2026, 1, 2),
                None,
                ts(2026, 1, 3),
                source=SRC_B,
            ),
            retraction("b2", ["b1"], ts(2026, 2, 1), source=SRC_B),
        ]
    )
    on = date(2026, 1, 15)
    early = store.instrument_type(S1, on=on, decision=ts(2026, 1, 20))
    assert isinstance(early, Conflict)
    with pytest.raises(ConflictingAssertionsError):
        require_resolved(early)
    # The future retraction does not resolve the earlier conflict...
    assert store.conflicts(ts(2026, 1, 20)) != ()
    # ...but is honoured once it is available.
    late = store.instrument_type(S1, on=on, decision=ts(2026, 2, 1))
    assert isinstance(late, Resolved)
    assert late.value == InstrumentType.COMMON_EQUITY
    assert store.conflicts(ts(2026, 2, 1)) == ()


def test_retraction_does_not_erase_the_earlier_visible_record() -> None:
    store = ReferenceStore(
        [
            assertion("t1", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, ts(2026, 1, 1)),
            retraction("x1", ["t1"], ts(2026, 4, 1)),
        ]
    )
    on = date(2026, 2, 2)
    assert isinstance(store.ticker_of(S1, US, on=on, decision=ts(2026, 3, 31)), Resolved)
    assert store.ticker_of(S1, US, on=on, decision=ts(2026, 4, 1)) == NoEligibleInformation()


def test_retraction_does_not_revive_superseded_assertions() -> None:
    store = ReferenceStore(
        [
            assertion("t1", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, ts(2026, 1, 1)),
            assertion(
                "t2",
                TickerFact(S1, US, "ABD"),
                date(2026, 1, 1),
                None,
                ts(2026, 2, 1),
                supersedes=["t1"],
            ),
            retraction("x1", ["t2"], ts(2026, 3, 1)),
        ]
    )
    assert (
        store.ticker_of(S1, US, on=date(2026, 1, 5), decision=ts(2026, 3, 2))
        == NoEligibleInformation()
    )


def test_identical_repeated_assertions_resolve_deterministically_with_all_provenance() -> None:
    records = [
        assertion(
            "b1", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, ts(2026, 1, 2), source=SRC_B
        ),
        assertion("a1", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, ts(2026, 1, 1)),
        assertion(
            "a2", TickerFact(S1, US, "ABC"), date(2025, 6, 1), None, ts(2026, 1, 3)
        ),  # redelivery
    ]
    results = {
        ReferenceStore(order).ticker_of(S1, US, on=date(2026, 2, 2), decision=ts(2026, 2, 2))
        for order in (records, records[::-1], [records[1], records[2], records[0]])
    }
    (result,) = results
    assert isinstance(result, Resolved)
    assert result.value == "ABC"
    assert [a.record_id.value for a in result.support] == ["a1", "a2", "b1"]
    assert {a.provenance.source for a in result.support} == {SRC_A, SRC_B}


def test_current_only_classification_is_not_applied_to_earlier_dates() -> None:
    # A current snapshot taken in 2026 asserts the type only from its snapshot date.
    store = ReferenceStore(
        [
            assertion(
                "c1",
                InstrumentTypeFact(S1, InstrumentType.COMMON_EQUITY),
                date(2026, 1, 2),
                None,
                ts(2026, 1, 2),
            )
        ]
    )
    result = store.instrument_type(S1, on=date(2019, 6, 3), decision=ts(2026, 6, 1))
    assert result == NoEligibleInformation()
    with pytest.raises(NoEligibleInformationError):
        require_resolved(result)


def test_unknown_classification_is_a_value_not_common_equity() -> None:
    store = ReferenceStore(
        [
            assertion(
                "a1",
                InstrumentTypeFact(S1, InstrumentType.UNKNOWN),
                date(2026, 1, 2),
                None,
                ts(2026, 1, 2),
            ),
            assertion(
                "b1",
                InstrumentTypeFact(S1, InstrumentType.COMMON_EQUITY),
                date(2026, 1, 2),
                None,
                ts(2026, 1, 2),
                source=SRC_B,
            ),
        ]
    )
    result = store.instrument_type(S1, on=date(2026, 2, 2), decision=ts(2026, 6, 1))
    assert isinstance(result, Conflict)
    assert set(result.values) == {InstrumentType.UNKNOWN, InstrumentType.COMMON_EQUITY}


# -- integrity audit ---------------------------------------------------------------------------


def test_vendor_identifier_mapped_to_two_securities_is_reported() -> None:
    vid = VendorSecurityId(VendorNamespace("vendor-a"), "777")
    store = ReferenceStore(
        [
            assertion("v1", VendorIdFact(S1, vid), date(2026, 1, 1), None, ts(2026, 1, 1)),
            assertion(
                "v2", VendorIdFact(S2, vid), date(2026, 2, 1), date(2026, 3, 1), ts(2026, 6, 1)
            ),
        ]
    )
    assert store.conflicts(ts(2026, 5, 31)) == ()  # discovered later; not visible earlier
    findings = [f for f in store.conflicts(ts(2026, 6, 1)) if "several securities" in f.rule]
    assert [(f.first.record_id.value, f.second.record_id.value) for f in findings] == [("v1", "v2")]
    assert findings[0].overlap == EffectiveInterval(date(2026, 2, 1), date(2026, 3, 1))
    # Earlier point-in-time answers are unchanged by the later discovery.
    early = store.security_for_vendor_id(vid, on=date(2026, 2, 15), decision=ts(2026, 5, 31))
    assert isinstance(early, Resolved)
    assert early.value == S1


def test_valid_store_with_later_corrections_is_not_rejected() -> None:
    store = corrected_assignment()
    assert store.conflicts(ts(2026, 6, 5)) == ()


# -- structural validation -----------------------------------------------------------------------


def base() -> list[object]:
    return [assertion("t1", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, ts(2026, 1, 1))]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (
            assertion("t1", TickerFact(S2, US, "XYZ"), date(2026, 1, 1), None, ts(2026, 1, 2)),
            "duplicate",
        ),
        (
            assertion(
                "t2",
                TickerFact(S1, US, "ABC"),
                date(2026, 1, 1),
                None,
                ts(2026, 1, 2),
                supersedes=["nope"],
            ),
            "unknown",
        ),
        (
            assertion(
                "t2",
                TickerFact(S1, US, "ABD"),
                date(2026, 1, 1),
                None,
                ts(2026, 1, 2),
                supersedes=["t1"],
                source=SRC_B,
            ),
            "another source",
        ),
        (
            assertion(
                "t2",
                InstrumentTypeFact(S1, InstrumentType.COMMON_EQUITY),
                date(2026, 1, 1),
                None,
                ts(2026, 1, 2),
                supersedes=["t1"],
            ),
            "different kind",
        ),
        (
            assertion(
                "t2",
                TickerFact(S1, US, "ABD"),
                date(2026, 1, 1),
                None,
                ts(2025, 12, 31),
                supersedes=["t1"],
            ),
            "known before",
        ),
        (retraction("x1", ["t1"], ts(2025, 12, 31)), "known before"),
    ],
    ids=[
        "duplicate-id",
        "dangling",
        "cross-source",
        "kind-change",
        "early-correction",
        "early-retraction",
    ],
)
def test_invalid_revision_structure_rejected(extra: object, message: str) -> None:
    with pytest.raises(InvalidReferenceDataError, match=message):
        ReferenceStore([*base(), extra])  # type: ignore[list-item]


def test_revision_cycles_and_retraction_targets_rejected() -> None:
    at = ts(2026, 2, 1)
    cycle = [
        assertion("a", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, at, supersedes=["b"]),
        assertion("b", TickerFact(S1, US, "ABC"), date(2026, 1, 1), None, at, supersedes=["a"]),
    ]
    with pytest.raises(InvalidReferenceDataError, match="cycle"):
        ReferenceStore(cycle)
    with pytest.raises(InvalidReferenceDataError, match="retraction"):
        ReferenceStore([*base(), retraction("x1", ["t1"], at), retraction("x2", ["x1"], at)])  # type: ignore[list-item]


def test_record_level_revision_rules() -> None:
    with pytest.raises(ValueError, match="itself"):
        assertion(
            "t1",
            TickerFact(S1, US, "ABC"),
            date(2026, 1, 1),
            None,
            ts(2026, 1, 1),
            supersedes=["t1"],
        )
    with pytest.raises(ValueError, match="at least one"):
        Retraction(RecordId("x1"), (), known(ts(2026, 1, 1)), prov("x1"))
    with pytest.raises(TypeError):
        ReferenceStore(["not a record"])  # type: ignore[list-item]


def test_store_is_immutable_and_owns_its_records() -> None:
    records = base()
    store = ReferenceStore(records)  # type: ignore[arg-type]
    records.clear()
    assert len(store.records) == 1
    with pytest.raises(AttributeError, match="immutable"):
        store._records = ()  # type: ignore[misc]  # pyright: ignore[reportPrivateUsage]
