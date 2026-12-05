"""Revision semantics and identity-resolution integrity (Phase 1C.2 hardening).

Synthetic records only. Conventions under test:

* **Supersession is full withdrawal.** It never truncates an interval.
* **Economic transitions** close the old value with an explicit replacement assertion,
  and assert the new value separately, without superseding anything.
* **Retroactive corrections** supersede with the corrected interval.
* **Retractions** withdraw explicitly named assertions.
"""

from datetime import date, datetime, timedelta

import pytest

from equity_research.calendar import AvailabilityBasis
from equity_research.security import (
    AmbiguousIdentity,
    Assertion,
    Conflict,
    EffectiveInterval,
    Fact,
    InstrumentType,
    InstrumentTypeFact,
    InvalidReferenceDataError,
    IssuerFact,
    IssuerId,
    ListingStatus,
    ListingStatusFact,
    NoEligibleInformation,
    NoEligibleInformationError,
    Provenance,
    RecordId,
    ReferenceStore,
    Resolved,
    Retraction,
    SecurityId,
    SourceId,
    SymbolNamespace,
    TickerFact,
    UnresolvedIdentityError,
    VehicleType,
    VehicleTypeFact,
    VendorIdFact,
    VendorNamespace,
    VendorSecurityId,
    require_identity,
)
from support.synthetic_references import SRC_A, SRC_B, assertion, known, prov, retraction, ts

SEC1, SEC2 = SecurityId("SEC-001"), SecurityId("SEC-002")
US, XNYS = SymbolNamespace("US"), SymbolNamespace("XNYS")
SPAC = VehicleType.SPECIAL_PURPOSE_ACQUISITION_COMPANY
OPCO = VehicleType.OPERATING_COMPANY
ACTUAL = AvailabilityBasis.ACTUAL
BOUND = AvailabilityBasis.CONSERVATIVE_BOUND
ESTIMATED = AvailabilityBasis.ESTIMATED
TICK = timedelta(microseconds=1)


def value(result: object) -> object:
    """The resolved value, or the result's class name for anything else."""
    if isinstance(result, Resolved):
        return result.value  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    return type(result).__name__


# -- 2. interval preservation ----------------------------------------------------------------

TRANSITION_PUBLISHED = ts(2026, 3, 10)


def spac_transition(
    *, close_basis: AvailabilityBasis = ACTUAL, open_basis: AvailabilityBasis = ACTUAL
) -> ReferenceStore:
    """Jan 1: SPAC, open-ended. Mar 10: the source reports an operating company from Mar 2.
    The transition uses the close-and-replace convention."""
    return ReferenceStore(
        [
            assertion("v0", VehicleTypeFact(SEC1, SPAC), date(2026, 1, 1), None, ts(2026, 1, 1)),
            assertion(
                "v1",
                VehicleTypeFact(SEC1, SPAC),
                date(2026, 1, 1),
                date(2026, 3, 2),
                TRANSITION_PUBLISHED,
                basis=close_basis,
                supersedes=["v0"],
            ),
            assertion(
                "v2",
                VehicleTypeFact(SEC1, OPCO),
                date(2026, 3, 2),
                None,
                TRANSITION_PUBLISHED,
                basis=open_basis,
            ),
        ]
    )


@pytest.mark.parametrize(
    ("on", "decision", "expected"),
    [
        (date(2026, 2, 15), ts(2026, 3, 1), SPAC),
        (date(2026, 3, 5), ts(2026, 3, 5), SPAC),  # what was known then
        (date(2026, 3, 5), ts(2026, 3, 11), OPCO),
        (date(2026, 2, 15), ts(2026, 3, 11), SPAC),  # earlier history preserved
    ],
)
def test_economic_transition_preserves_earlier_history(
    on: date, decision: datetime, expected: VehicleType
) -> None:
    assert value(spac_transition().vehicle_type(SEC1, on=on, decision=decision)) == expected


def test_supersession_is_full_withdrawal_not_truncation() -> None:
    # Mis-encoding the transition as "OPCO supersedes the open-ended SPAC record" withdraws
    # the whole SPAC assertion. February then has no information at a Mar 11 decision. That
    # is fail-closed (nothing false is asserted), but it loses history. This is why
    # transitions must use close-and-replace.
    store = ReferenceStore(
        [
            assertion("v0", VehicleTypeFact(SEC1, SPAC), date(2026, 1, 1), None, ts(2026, 1, 1)),
            assertion(
                "v1",
                VehicleTypeFact(SEC1, OPCO),
                date(2026, 3, 2),
                None,
                TRANSITION_PUBLISHED,
                supersedes=["v0"],
            ),
        ]
    )
    assert (
        value(store.vehicle_type(SEC1, on=date(2026, 2, 15), decision=ts(2026, 3, 11)))
        == "NoEligibleInformation"
    )
    assert value(store.vehicle_type(SEC1, on=date(2026, 2, 15), decision=ts(2026, 3, 1))) == SPAC


def test_ticker_change_preserves_earlier_ticker_history() -> None:
    change, published = date(2022, 6, 9), ts(2022, 6, 1)
    store = ReferenceStore(
        [
            assertion("t0", TickerFact(SEC1, US, "OLD"), date(2019, 1, 2), None, ts(2019, 1, 2)),
            assertion(
                "t1",
                TickerFact(SEC1, US, "OLD"),
                date(2019, 1, 2),
                change,
                published,
                supersedes=["t0"],
            ),
            assertion("t2", TickerFact(SEC1, US, "NEW"), change, None, published),
        ]
    )
    late = ts(2026, 1, 1)
    assert value(store.ticker_of(SEC1, US, on=date(2020, 5, 5), decision=late)) == "OLD"
    assert value(store.ticker_of(SEC1, US, on=change - timedelta(days=1), decision=late)) == "OLD"
    assert value(store.ticker_of(SEC1, US, on=change, decision=late)) == "NEW"


def test_future_announced_change_is_known_early_and_effective_on_time() -> None:
    announced = ts(2026, 3, 2)  # change effective 2026-06-01
    store = ReferenceStore(
        [
            assertion("t0", TickerFact(SEC1, US, "OLD"), date(2020, 1, 2), None, ts(2020, 1, 2)),
            assertion(
                "t1",
                TickerFact(SEC1, US, "OLD"),
                date(2020, 1, 2),
                date(2026, 6, 1),
                announced,
                supersedes=["t0"],
            ),
            assertion("t2", TickerFact(SEC1, US, "NEW"), date(2026, 6, 1), None, announced),
        ]
    )
    at = ts(2026, 3, 3)
    assert value(store.ticker_of(SEC1, US, on=date(2026, 2, 2), decision=at)) == "OLD"
    assert value(store.ticker_of(SEC1, US, on=date(2026, 5, 29), decision=at)) == "OLD"
    assert value(store.ticker_of(SEC1, US, on=date(2026, 6, 1), decision=at)) == "NEW"
    before_announcement = ts(2026, 3, 1)
    assert (
        value(store.ticker_of(SEC1, US, on=date(2026, 6, 1), decision=before_announcement)) == "OLD"
    )


def test_late_correction_of_a_historical_interval() -> None:
    # Retroactive correction (C): the assignment really started on Feb 1, not Jan 1.
    store = ReferenceStore(
        [
            assertion("t0", TickerFact(SEC1, US, "ABC"), date(2026, 1, 1), None, ts(2026, 1, 1)),
            assertion(
                "t1",
                TickerFact(SEC1, US, "ABC"),
                date(2026, 2, 1),
                None,
                ts(2026, 6, 4),
                supersedes=["t0"],
            ),
        ]
    )
    jan = date(2026, 1, 15)
    assert value(store.ticker_of(SEC1, US, on=jan, decision=ts(2026, 6, 3))) == "ABC"
    assert (
        value(store.ticker_of(SEC1, US, on=jan, decision=ts(2026, 6, 5))) == "NoEligibleInformation"
    )
    assert value(store.ticker_of(SEC1, US, on=date(2026, 2, 15), decision=ts(2026, 6, 5))) == "ABC"


def test_explicit_full_record_retraction() -> None:
    # Full-record withdrawal (A): the assertion was wrong in its entirety.
    store = ReferenceStore(
        [
            assertion(
                "c0",
                InstrumentTypeFact(SEC1, InstrumentType.WARRANT),
                date(2026, 1, 1),
                None,
                ts(2026, 1, 1),
            ),
            retraction("x0", ["c0"], ts(2026, 4, 1)),
        ]
    )
    for on in (date(2026, 1, 1), date(2026, 3, 31), date(2026, 9, 1)):
        assert (
            value(store.instrument_type(SEC1, on=on, decision=ts(2026, 3, 31)))
            == InstrumentType.WARRANT
        )
        assert (
            value(store.instrument_type(SEC1, on=on, decision=ts(2026, 4, 1)))
            == "NoEligibleInformation"
        )


def test_transition_with_a_genuine_gap() -> None:
    store = ReferenceStore(
        [
            assertion("v0", VehicleTypeFact(SEC1, SPAC), date(2026, 1, 1), None, ts(2026, 1, 1)),
            assertion(
                "v1",
                VehicleTypeFact(SEC1, SPAC),
                date(2026, 1, 1),
                date(2026, 3, 2),
                TRANSITION_PUBLISHED,
                supersedes=["v0"],
            ),
            assertion(
                "v2", VehicleTypeFact(SEC1, OPCO), date(2026, 3, 9), None, TRANSITION_PUBLISHED
            ),
        ]
    )
    late = ts(2026, 3, 11)
    assert value(store.vehicle_type(SEC1, on=date(2026, 3, 1), decision=late)) == SPAC
    assert (
        value(store.vehicle_type(SEC1, on=date(2026, 3, 5), decision=late))
        == "NoEligibleInformation"
    )
    assert value(store.vehicle_type(SEC1, on=date(2026, 3, 9), decision=late)) == OPCO


def test_earlier_cutoffs_are_invariant_when_transition_records_are_added() -> None:
    only_original = ReferenceStore(
        [assertion("v0", VehicleTypeFact(SEC1, SPAC), date(2026, 1, 1), None, ts(2026, 1, 1))]
    )
    with_transition = spac_transition()
    for on in (
        date(2026, 1, 1),
        date(2026, 2, 15),
        date(2026, 3, 2),
        date(2026, 3, 5),
        date(2026, 12, 1),
    ):
        for decision in (ts(2026, 1, 1), ts(2026, 3, 5), TRANSITION_PUBLISHED - TICK):
            assert with_transition.vehicle_type(
                SEC1, on=on, decision=decision
            ) == only_original.vehicle_type(SEC1, on=on, decision=decision)


def test_partially_available_transition_fails_closed() -> None:
    on = date(2026, 3, 5)
    # The new value is visible (ACTUAL at T) but the closing replacement is only bounded
    # by T, so not yet eligible: old and new overlap, which gives an explicit conflict.
    store = spac_transition(close_basis=BOUND, open_basis=ACTUAL)
    result = store.vehicle_type(SEC1, on=on, decision=TRANSITION_PUBLISHED)
    assert isinstance(result, Conflict)
    assert set(result.values) == {SPAC, OPCO}
    # The reverse: the old value is withdrawn, but the new one is not yet eligible.
    store = spac_transition(close_basis=ACTUAL, open_basis=BOUND)
    assert (
        value(store.vehicle_type(SEC1, on=on, decision=TRANSITION_PUBLISHED))
        == "NoEligibleInformation"
    )
    # Once both are eligible, the transition is complete.
    assert value(store.vehicle_type(SEC1, on=on, decision=TRANSITION_PUBLISHED + TICK)) == OPCO


# -- 3. revision scope ------------------------------------------------------------------------

START = date(2026, 1, 1)


def revision_of(original: Fact, replacement: Fact, *, source: SourceId = SRC_A) -> list[Assertion]:
    """``replacement`` supersedes ``original``. The original is always from ``SRC_A``."""
    return [
        assertion("a", original, START, None, ts(2026, 1, 1)),
        assertion("b", replacement, START, None, ts(2026, 2, 1), supersedes=["a"], source=source),
    ]


VENDOR_A, VENDOR_B = VendorNamespace("vendor-a"), VendorNamespace("vendor-b")


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        (VehicleTypeFact(SEC1, SPAC), VehicleTypeFact(SEC2, OPCO)),
        (
            InstrumentTypeFact(SEC1, InstrumentType.COMMON_EQUITY),
            InstrumentTypeFact(SEC2, InstrumentType.COMMON_EQUITY),
        ),
        (
            ListingStatusFact(SEC1, ListingStatus.EXCHANGE_LISTED),
            ListingStatusFact(SEC2, ListingStatus.OTC_ONLY),
        ),
        (IssuerFact(SEC1, IssuerId("ISS-1")), IssuerFact(SEC2, IssuerId("ISS-1"))),
        (TickerFact(SEC1, US, "ABC"), TickerFact(SEC1, XNYS, "ABC")),
        (TickerFact(SEC1, US, "ABC"), TickerFact(SEC2, US, "XYZ")),
        (
            VendorIdFact(SEC1, VendorSecurityId(VENDOR_A, "777")),
            VendorIdFact(SEC1, VendorSecurityId(VENDOR_B, "777")),
        ),
        (
            VendorIdFact(SEC1, VendorSecurityId(VENDOR_A, "777")),
            VendorIdFact(SEC2, VendorSecurityId(VENDOR_A, "778")),
        ),
        (TickerFact(SEC1, US, "ABC"), InstrumentTypeFact(SEC1, InstrumentType.COMMON_EQUITY)),
    ],
    ids=[
        "classification-of-another-security",
        "instrument-of-another-security",
        "listing-status-of-another-security",
        "issuer-of-unrelated-security",
        "ticker-in-unrelated-namespace",
        "ticker-new-security-and-symbol",
        "vendor-id-in-unrelated-namespace",
        "vendor-id-new-security-and-identifier",
        "different-fact-kind",
    ],
)
def test_unrelated_supersession_is_rejected(original: Fact, replacement: Fact) -> None:
    with pytest.raises(InvalidReferenceDataError, match="revision scope"):
        ReferenceStore(revision_of(original, replacement))


def test_cross_source_revisions_are_rejected() -> None:
    with pytest.raises(InvalidReferenceDataError, match="another source"):
        ReferenceStore(
            revision_of(TickerFact(SEC1, US, "ABC"), TickerFact(SEC1, US, "ABD"), source=SRC_B)
        )
    with pytest.raises(InvalidReferenceDataError, match="another source"):
        ReferenceStore(
            [
                assertion("a", TickerFact(SEC1, US, "ABC"), START, None, ts(2026, 1, 1)),
                retraction("x", ["a"], ts(2026, 2, 1), source=SRC_B),
            ]
        )


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        (TickerFact(SEC1, US, "ABC"), TickerFact(SEC2, US, "ABC")),  # symbol re-mapped
        (TickerFact(SEC1, US, "ABC"), TickerFact(SEC1, US, "ABD")),  # symbol corrected
        (
            VendorIdFact(SEC1, VendorSecurityId(VENDOR_A, "777")),
            VendorIdFact(SEC2, VendorSecurityId(VENDOR_A, "777")),
        ),
        (
            VendorIdFact(SEC1, VendorSecurityId(VENDOR_A, "777")),
            VendorIdFact(SEC1, VendorSecurityId(VENDOR_A, "778")),
        ),
        (VehicleTypeFact(SEC1, SPAC), VehicleTypeFact(SEC1, OPCO)),
        (IssuerFact(SEC1, IssuerId("ISS-1")), IssuerFact(SEC1, IssuerId("ISS-2"))),
    ],
    ids=[
        "ticker-to-other-security",
        "ticker-symbol",
        "vendor-id-to-other-security",
        "vendor-id-value",
        "classification-value",
        "issuer-value",
    ],
)
def test_legitimate_identity_and_value_corrections_are_allowed(
    original: Fact, replacement: Fact
) -> None:
    store = ReferenceStore(revision_of(original, replacement))
    current = store.current(ts(2026, 2, 1))
    assert [a.fact for a in current] == [replacement]
    assert [a.fact for a in store.current(ts(2026, 1, 31))] == [original]


def test_remapping_a_ticker_correction_is_point_in_time() -> None:
    store = ReferenceStore(revision_of(TickerFact(SEC1, US, "ABC"), TickerFact(SEC2, US, "ABC")))
    on = date(2026, 1, 15)
    assert value(store.security_for_ticker(US, "ABC", on=on, decision=ts(2026, 1, 31))) == SEC1
    assert value(store.security_for_ticker(US, "ABC", on=on, decision=ts(2026, 2, 1))) == SEC2


def test_record_id_is_internal_and_source_record_ids_may_repeat() -> None:
    def with_provenance(
        record: str, fact: Fact, source: SourceId, source_record: str, snapshot: str
    ) -> Assertion:
        return Assertion(
            RecordId(record),
            fact,
            EffectiveInterval(START),
            known(ts(2026, 1, 1)),
            Provenance(source, source_record, snapshot),
        )

    vendor_a, vendor_b = SourceId("vendor-a/reference"), SourceId("vendor-b/reference")
    store = ReferenceStore(
        [
            with_provenance("r1", TickerFact(SEC1, US, "ABC"), vendor_a, "row-1", "snap-1"),
            with_provenance(
                "r2",
                InstrumentTypeFact(SEC1, InstrumentType.COMMON_EQUITY),
                vendor_a,
                "row-1",
                "snap-1",
            ),
            with_provenance("r3", TickerFact(SEC1, US, "ABC"), vendor_a, "row-1", "snap-2"),
            with_provenance("r4", TickerFact(SEC1, US, "ABC"), vendor_b, "row-1", "snap-1"),
        ]
    )
    assert len(store.records) == 4
    with pytest.raises(InvalidReferenceDataError, match="duplicate record id"):
        ReferenceStore(
            [
                with_provenance("r1", TickerFact(SEC1, US, "ABC"), vendor_a, "row-1", "snap-1"),
                with_provenance("r1", TickerFact(SEC2, US, "XYZ"), vendor_b, "row-9", "snap-9"),
            ]
        )


# -- 4. availability boundaries in revision chains ------------------------------------------------

T = ts(2026, 3, 10, 18, 30)
CLASS_ON = date(2026, 2, 2)


def corrected(correction_basis: AvailabilityBasis, correction_at: datetime = T) -> ReferenceStore:
    return ReferenceStore(
        [
            assertion(
                "c0",
                InstrumentTypeFact(SEC1, InstrumentType.COMMON_EQUITY),
                START,
                None,
                ts(2026, 1, 1),
            ),
            assertion(
                "c1",
                InstrumentTypeFact(SEC1, InstrumentType.DEPOSITARY_RECEIPT),
                START,
                None,
                correction_at,
                basis=correction_basis,
                supersedes=["c0"],
            ),
        ]
    )


def instrument(store: ReferenceStore, decision: datetime) -> object:
    return value(store.instrument_type(SEC1, on=CLASS_ON, decision=decision))


def test_equal_timestamp_actual_correction_applies_at_t() -> None:
    assert instrument(corrected(ACTUAL), T - TICK) == InstrumentType.COMMON_EQUITY
    assert instrument(corrected(ACTUAL), T) == InstrumentType.DEPOSITARY_RECEIPT


def test_conservative_bound_correction_does_not_apply_at_its_bound() -> None:
    assert instrument(corrected(BOUND), T) == InstrumentType.COMMON_EQUITY
    assert instrument(corrected(BOUND), T + TICK) == InstrumentType.DEPOSITARY_RECEIPT


def retracted(retraction_basis: AvailabilityBasis) -> ReferenceStore:
    return ReferenceStore(
        [
            assertion(
                "c0",
                InstrumentTypeFact(SEC1, InstrumentType.COMMON_EQUITY),
                START,
                None,
                ts(2026, 1, 1),
            ),
            Retraction(RecordId("x0"), (RecordId("c0"),), known(T, retraction_basis), prov("x0")),
        ]
    )


def test_estimated_corrections_and_retractions_never_suppress() -> None:
    for decision in (T, T + timedelta(days=365)):
        assert instrument(corrected(ESTIMATED), decision) == InstrumentType.COMMON_EQUITY
        assert instrument(retracted(ESTIMATED), decision) == InstrumentType.COMMON_EQUITY


def test_unavailable_retraction_does_not_remove() -> None:
    assert instrument(retracted(BOUND), T) == InstrumentType.COMMON_EQUITY
    assert instrument(retracted(BOUND), T + TICK) == "NoEligibleInformation"
    assert instrument(retracted(ACTUAL), T - TICK) == InstrumentType.COMMON_EQUITY
    assert instrument(retracted(ACTUAL), T) == "NoEligibleInformation"


def test_missing_availability_cannot_be_recorded() -> None:
    with pytest.raises(TypeError, match="known_at"):
        Assertion(
            RecordId("c0"),
            InstrumentTypeFact(SEC1, InstrumentType.COMMON_EQUITY),
            EffectiveInterval(START),
            None,  # type: ignore[arg-type]
            prov("c0"),
        )


@pytest.mark.parametrize(
    ("target_basis", "revision_basis", "accepted"),
    [
        (ACTUAL, ACTUAL, False),  # revision provably earlier than an exact publication
        (ACTUAL, BOUND, False),  # its upper bound is already earlier
        (BOUND, ACTUAL, True),  # the target's true time may be earlier than the revision
        (ESTIMATED, ACTUAL, True),  # an estimate proves nothing
        (ACTUAL, ESTIMATED, True),  # an estimate proves nothing
    ],
)
def test_ordering_rule_does_not_treat_bounds_or_estimates_as_actual_times(
    target_basis: AvailabilityBasis, revision_basis: AvailabilityBasis, accepted: bool
) -> None:
    records = [
        assertion("a", TickerFact(SEC1, US, "ABC"), START, None, T, basis=target_basis),
        assertion(
            "b",
            TickerFact(SEC1, US, "ABD"),
            START,
            None,
            T - timedelta(hours=1),
            basis=revision_basis,
            supersedes=["a"],
        ),
    ]
    if accepted:
        ReferenceStore(records)
    else:
        with pytest.raises(InvalidReferenceDataError, match="provably known before"):
            ReferenceStore(records)


def chain(*, c_supersedes: list[str]) -> ReferenceStore:
    """A -> B -> C. B is a conservative bound at T, and C is an actual publication at T."""
    return ReferenceStore(
        [
            assertion("A", TickerFact(SEC1, US, "AAA"), START, None, ts(2026, 1, 1)),
            assertion(
                "B", TickerFact(SEC1, US, "BBB"), START, None, T, basis=BOUND, supersedes=["A"]
            ),
            assertion("C", TickerFact(SEC1, US, "CCC"), START, None, T, supersedes=c_supersedes),
        ]
    )


def test_chain_with_ineligible_intermediate_fails_closed() -> None:
    # At T, C is eligible but B is not. C withdraws only B, which was invisible anyway,
    # so A is still current. A and C disagree, which gives an explicit conflict, not a
    # silent pick. No transitive withdrawal through an ineligible record is assumed.
    store = chain(c_supersedes=["B"])
    result = store.ticker_of(SEC1, US, on=CLASS_ON, decision=T)
    assert isinstance(result, Conflict)
    assert result.values == ("AAA", "CCC")
    assert value(store.ticker_of(SEC1, US, on=CLASS_ON, decision=T + TICK)) == "CCC"


def test_chain_naming_every_replaced_assertion_resolves_at_its_publication() -> None:
    store = chain(c_supersedes=["A", "B"])
    assert value(store.ticker_of(SEC1, US, on=CLASS_ON, decision=T)) == "CCC"
    assert value(store.ticker_of(SEC1, US, on=CLASS_ON, decision=T - TICK)) == "AAA"


# -- 5. bidirectional identity resolution ----------------------------------------------------------

ON = date(2026, 1, 15)
LATE = ts(2026, 6, 1)


def test_ticker_ambiguity_within_a_namespace_fails_closed() -> None:
    store = ReferenceStore(
        [
            assertion("a", TickerFact(SEC1, US, "ABC"), START, None, ts(2026, 1, 1)),
            assertion("b", TickerFact(SEC2, US, "ABC"), START, None, ts(2026, 1, 1), source=SRC_B),
        ]
    )
    # Directional attribute lookups answer their own one-way question...
    assert value(store.ticker_of(SEC1, US, on=ON, decision=LATE)) == "ABC"
    assert isinstance(store.security_for_ticker(US, "ABC", on=ON, decision=LATE), Conflict)
    # ...but the identity mapping fails closed.
    identity = store.resolve_ticker_identity(US, "ABC", on=ON, decision=LATE)
    assert isinstance(identity, AmbiguousIdentity)
    assert [s for s, _ in identity.reverse] == [SEC1, SEC2]
    with pytest.raises(UnresolvedIdentityError):
        require_identity(identity)


def test_security_with_two_tickers_in_one_namespace_fails_closed() -> None:
    store = ReferenceStore(
        [
            assertion("a", TickerFact(SEC1, US, "ABC"), START, None, ts(2026, 1, 1)),
            assertion("b", TickerFact(SEC1, US, "ABD"), START, None, ts(2026, 1, 1), source=SRC_B),
        ]
    )
    assert value(store.security_for_ticker(US, "ABC", on=ON, decision=LATE)) == SEC1  # one-way
    identity = store.resolve_ticker_identity(US, "ABC", on=ON, decision=LATE)
    assert isinstance(identity, AmbiguousIdentity)
    ((security, reverse),) = identity.reverse
    assert security == SEC1
    assert isinstance(reverse, Conflict)
    assert reverse.values == ("ABC", "ABD")


def test_vendor_identifier_ambiguity_in_both_directions() -> None:
    vid, other = VendorSecurityId(VENDOR_A, "777"), VendorSecurityId(VENDOR_A, "778")
    two_securities = ReferenceStore(
        [
            assertion("a", VendorIdFact(SEC1, vid), START, None, ts(2026, 1, 1)),
            assertion("b", VendorIdFact(SEC2, vid), START, None, ts(2026, 1, 1), source=SRC_B),
        ]
    )
    assert isinstance(
        two_securities.resolve_vendor_identity(vid, on=ON, decision=LATE), AmbiguousIdentity
    )
    assert (
        value(two_securities.vendor_id_of(SEC1, VENDOR_A, on=ON, decision=LATE)) == vid
    )  # one-way
    two_identifiers = ReferenceStore(
        [
            assertion("a", VendorIdFact(SEC1, vid), START, None, ts(2026, 1, 1)),
            assertion("b", VendorIdFact(SEC1, other), START, None, ts(2026, 1, 1), source=SRC_B),
        ]
    )
    assert (
        value(two_identifiers.security_for_vendor_id(vid, on=ON, decision=LATE)) == SEC1
    )  # one-way
    assert isinstance(
        two_identifiers.resolve_vendor_identity(vid, on=ON, decision=LATE), AmbiguousIdentity
    )


def test_identifiers_in_distinct_namespaces_are_not_ambiguous() -> None:
    store = ReferenceStore(
        [
            assertion("a", TickerFact(SEC1, US, "ABC"), START, None, ts(2026, 1, 1)),
            assertion("b", TickerFact(SEC2, XNYS, "ABC"), START, None, ts(2026, 1, 1)),
            assertion(
                "c",
                VendorIdFact(SEC1, VendorSecurityId(VENDOR_A, "777")),
                START,
                None,
                ts(2026, 1, 1),
            ),
            assertion(
                "d",
                VendorIdFact(SEC2, VendorSecurityId(VENDOR_B, "777")),
                START,
                None,
                ts(2026, 1, 1),
            ),
        ]
    )
    assert require_identity(store.resolve_ticker_identity(US, "ABC", on=ON, decision=LATE)) == SEC1
    assert (
        require_identity(store.resolve_ticker_identity(XNYS, "ABC", on=ON, decision=LATE)) == SEC2
    )
    assert (
        require_identity(
            store.resolve_vendor_identity(VendorSecurityId(VENDOR_B, "777"), on=ON, decision=LATE)
        )
        == SEC2
    )
    assert store.conflicts(LATE) == ()


def test_equivalent_assertions_from_multiple_sources_resolve_with_all_support() -> None:
    store = ReferenceStore(
        [
            assertion("a", TickerFact(SEC1, US, "ABC"), START, None, ts(2026, 1, 1)),
            assertion("b", TickerFact(SEC1, US, "ABC"), START, None, ts(2026, 1, 2), source=SRC_B),
        ]
    )
    identity = store.resolve_ticker_identity(US, "ABC", on=ON, decision=LATE)
    assert isinstance(identity, Resolved)
    assert identity.value == SEC1
    assert [a.record_id.value for a in identity.support] == ["a", "b"]


def test_late_correction_resolves_ambiguity_only_from_its_availability() -> None:
    fixed_at = ts(2026, 4, 1)
    store = ReferenceStore(
        [
            assertion("a", TickerFact(SEC1, US, "ABC"), START, None, ts(2026, 1, 1)),
            assertion("b1", TickerFact(SEC2, US, "ABC"), START, None, ts(2026, 1, 1), source=SRC_B),
            assertion(
                "b2",
                TickerFact(SEC2, US, "XYZ"),
                START,
                None,
                fixed_at,
                source=SRC_B,
                supersedes=["b1"],
            ),
        ]
    )
    before = store.resolve_ticker_identity(US, "ABC", on=ON, decision=fixed_at - TICK)
    assert isinstance(before, AmbiguousIdentity)
    assert store.conflicts(fixed_at - TICK) != ()
    assert (
        require_identity(store.resolve_ticker_identity(US, "ABC", on=ON, decision=fixed_at)) == SEC1
    )
    assert store.conflicts(fixed_at) == ()


def test_identity_resolution_agrees_with_the_identity_audit() -> None:
    store = ReferenceStore(
        [
            assertion(
                "a", TickerFact(SEC1, US, "ABC"), date(2026, 1, 1), date(2026, 3, 1), ts(2026, 1, 1)
            ),
            assertion(
                "b",
                TickerFact(SEC2, US, "ABC"),
                date(2026, 2, 1),
                None,
                ts(2026, 1, 1),
                source=SRC_B,
            ),
        ]
    )
    (finding,) = store.conflicts(LATE)
    assert finding.overlap == EffectiveInterval(date(2026, 2, 1), date(2026, 3, 1))
    for day, ambiguous in (
        (date(2026, 1, 15), False),
        (date(2026, 2, 15), True),
        (date(2026, 3, 15), False),
    ):
        result = store.resolve_ticker_identity(US, "ABC", on=day, decision=LATE)
        assert isinstance(result, AmbiguousIdentity) == ambiguous
        assert finding.overlap.contains(day) == ambiguous


def test_no_identity_information_is_explicit() -> None:
    result = ReferenceStore([]).resolve_ticker_identity(US, "ABC", on=ON, decision=LATE)
    assert result == NoEligibleInformation()
    with pytest.raises(NoEligibleInformationError):
        require_identity(result)
