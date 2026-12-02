"""A. Security identity: securities vs issuers vs tickers vs vendor identifiers."""

from datetime import date, datetime

import pytest

from equity_research.security import (
    Assertion,
    EffectiveInterval,
    IssuerFact,
    IssuerId,
    ListingStatus,
    ListingStatusFact,
    NoEligibleInformation,
    Provenance,
    RecordId,
    ReferenceStore,
    Resolved,
    SecurityId,
    SourceId,
    SymbolNamespace,
    TickerFact,
    VendorIdFact,
    VendorNamespace,
    VendorSecurityId,
    require_resolved,
)
from support.synthetic_references import assertion, known, prov, ts

US = SymbolNamespace("US")
XNYS = SymbolNamespace("XNYS")
S1, S2, S3 = SecurityId("S1"), SecurityId("S2"), SecurityId("S3")
LATE = ts(2026, 12, 1)  # a decision long after every synthetic fact below


def value_at(result: object) -> object:
    assert isinstance(result, Resolved)
    return result.value  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]


# -- value types ---------------------------------------------------------------------------------


@pytest.mark.parametrize("bad", ["", " S1", "S 1", "-S1", "S1\n"])
def test_identifiers_reject_blank_or_whitespace(bad: str) -> None:
    for kind in (SecurityId, IssuerId, SymbolNamespace, VendorNamespace, RecordId):
        with pytest.raises(ValueError, match="invalid"):
            kind(bad)


def test_identifiers_reject_non_strings() -> None:
    with pytest.raises(TypeError):
        SecurityId(1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        VendorSecurityId("vendor-a", "123")  # type: ignore[arg-type]


def test_identity_types_are_distinct_even_with_equal_strings() -> None:
    assert SecurityId("X1") != IssuerId("X1")  # type: ignore[comparison-overlap]
    assert SecurityId("X1") != "X1"  # type: ignore[comparison-overlap]


@pytest.mark.parametrize("symbol", ["BRK.B", "BF-B", "BRK/B", "abc"])
def test_symbols_keep_punctuation_and_case(symbol: str) -> None:
    assert TickerFact(S1, US, symbol).symbol == symbol


@pytest.mark.parametrize("symbol", ["", "A B", " ABC"])
def test_symbols_reject_whitespace(symbol: str) -> None:
    with pytest.raises(ValueError, match="ticker symbol"):
        TickerFact(S1, US, symbol)


def test_provenance_is_mandatory_and_complete() -> None:
    with pytest.raises(TypeError):
        Provenance(SourceId("vendor-a/reference"), "rec-1")  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="snapshot_id"):
        Provenance(SourceId("vendor-a/reference"), "rec-1", "")
    with pytest.raises(TypeError, match="SourceId"):
        Provenance("vendor-a/reference", "rec-1", "snap")  # type: ignore[arg-type]
    with pytest.raises(TypeError, match="provenance"):
        Assertion(
            RecordId("a1"),
            TickerFact(S1, US, "ABC"),
            EffectiveInterval(date(2026, 1, 1)),
            known(ts(2026, 1, 1)),
            None,  # type: ignore[arg-type]
        )


def test_facts_require_typed_identities() -> None:
    with pytest.raises(TypeError, match="SecurityId"):
        TickerFact("S1", US, "ABC")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        IssuerFact(S1, "I1")  # type: ignore[arg-type]


# -- identity scenarios ----------------------------------------------------------------------


def test_ticker_reuse_by_two_securities_keeps_them_distinct() -> None:
    store = ReferenceStore(
        [
            assertion(
                "t1", TickerFact(S1, US, "ABC"), date(2020, 1, 1), date(2022, 3, 1), ts(2020, 1, 1)
            ),
            assertion("t2", TickerFact(S2, US, "ABC"), date(2023, 5, 1), None, ts(2023, 5, 1)),
        ]
    )

    def holder(on: date) -> object:
        return store.security_for_ticker(US, "ABC", on=on, decision=LATE)

    assert value_at(holder(date(2021, 6, 1))) == S1
    assert value_at(holder(date(2024, 6, 1))) == S2
    assert holder(date(2022, 6, 1)) == NoEligibleInformation()  # the gap is not S1 or S2
    assert store.ticker_of(S1, US, on=date(2024, 6, 1), decision=LATE) == NoEligibleInformation()
    assert store.conflicts(LATE) == ()


def test_ticker_change_keeps_one_security() -> None:
    change = date(2022, 6, 9)
    store = ReferenceStore(
        [
            assertion("t1", TickerFact(S1, US, "OLD"), date(2019, 1, 1), change, ts(2022, 5, 1)),
            assertion("t2", TickerFact(S1, US, "NEW"), change, None, ts(2022, 5, 1)),
        ]
    )
    day_before = change.replace(day=8)
    assert value_at(store.ticker_of(S1, US, on=day_before, decision=LATE)) == "OLD"
    assert value_at(store.ticker_of(S1, US, on=change, decision=LATE)) == "NEW"
    assert value_at(store.security_for_ticker(US, "OLD", on=day_before, decision=LATE)) == S1
    assert value_at(store.security_for_ticker(US, "NEW", on=change, decision=LATE)) == S1
    assert store.security_for_ticker(US, "OLD", on=change, decision=LATE) == NoEligibleInformation()


def test_two_share_classes_of_one_issuer_are_distinct_securities() -> None:
    issuer = IssuerId("I1")
    start = date(2020, 1, 1)
    store = ReferenceStore(
        [
            assertion("i1", IssuerFact(S1, issuer), start, None, ts(2020, 1, 1)),
            assertion("i2", IssuerFact(S2, issuer), start, None, ts(2020, 1, 1)),
            assertion("t1", TickerFact(S1, US, "XYZ.A"), start, None, ts(2020, 1, 1)),
            assertion("t2", TickerFact(S2, US, "XYZ.B"), start, None, ts(2020, 1, 1)),
        ]
    )
    on = date(2021, 1, 4)
    assert value_at(store.issuer_of(S1, on=on, decision=LATE)) == issuer
    assert value_at(store.issuer_of(S2, on=on, decision=LATE)) == issuer
    assert value_at(store.security_for_ticker(US, "XYZ.A", on=on, decision=LATE)) == S1
    assert value_at(store.security_for_ticker(US, "XYZ.B", on=on, decision=LATE)) == S2


def test_one_security_in_several_ticker_namespaces() -> None:
    start = date(2020, 1, 1)
    store = ReferenceStore(
        [
            assertion("t1", TickerFact(S1, US, "ABC"), start, None, ts(2020, 1, 1)),
            assertion("t2", TickerFact(S1, XNYS, "ABC.N"), start, None, ts(2020, 1, 1)),
        ]
    )
    on = date(2021, 1, 4)
    assert value_at(store.ticker_of(S1, US, on=on, decision=LATE)) == "ABC"
    assert value_at(store.ticker_of(S1, XNYS, on=on, decision=LATE)) == "ABC.N"
    assert store.security_for_ticker(US, "ABC.N", on=on, decision=LATE) == NoEligibleInformation()
    assert store.conflicts(LATE) == ()


def test_identical_vendor_id_strings_from_different_vendors_do_not_match() -> None:
    a, b = VendorNamespace("vendor-a"), VendorNamespace("vendor-b")
    id_a, id_b = VendorSecurityId(a, "12345"), VendorSecurityId(b, "12345")
    assert id_a != id_b
    start = date(2020, 1, 1)
    store = ReferenceStore(
        [
            assertion("v1", VendorIdFact(S1, id_a), start, None, ts(2020, 1, 1)),
            assertion("v2", VendorIdFact(S2, id_b), start, None, ts(2020, 1, 1)),
        ]
    )
    on = date(2021, 1, 4)
    assert value_at(store.security_for_vendor_id(id_a, on=on, decision=LATE)) == S1
    assert value_at(store.security_for_vendor_id(id_b, on=on, decision=LATE)) == S2
    assert value_at(store.vendor_id_of(S1, a, on=on, decision=LATE)) == id_a
    assert store.vendor_id_of(S1, b, on=on, decision=LATE) == NoEligibleInformation()
    assert store.conflicts(LATE) == ()


def test_merger_does_not_combine_identities() -> None:
    # S1 is acquired by S2 on 2024-07-01. S1 stops trading; S2 continues under its ticker.
    merger = date(2024, 7, 1)
    store = ReferenceStore(
        [
            assertion("t1", TickerFact(S1, US, "TGT"), date(2015, 1, 1), merger, ts(2024, 7, 2)),
            assertion("t2", TickerFact(S2, US, "ACQ"), date(2010, 1, 1), None, ts(2015, 1, 1)),
            assertion(
                "l1",
                ListingStatusFact(S1, ListingStatus.EXCHANGE_LISTED),
                date(2015, 1, 1),
                merger,
                ts(2024, 7, 2),
            ),
            assertion(
                "l2", ListingStatusFact(S1, ListingStatus.NOT_TRADING), merger, None, ts(2024, 7, 2)
            ),
        ]
    )
    after = date(2024, 7, 15)
    assert store.security_for_ticker(US, "TGT", on=after, decision=LATE) == NoEligibleInformation()
    assert value_at(store.security_for_ticker(US, "ACQ", on=after, decision=LATE)) == S2
    assert value_at(store.security_for_ticker(US, "TGT", on=date(2020, 1, 2), decision=LATE)) == S1
    assert value_at(store.listing_status(S1, on=after, decision=LATE)) == ListingStatus.NOT_TRADING


def test_delisted_security_remains_historically_queryable() -> None:
    delisting = date(2015, 3, 2)
    store = ReferenceStore(
        [
            assertion(
                "t1", TickerFact(S3, US, "GONE"), date(2010, 1, 4), delisting, ts(2015, 3, 3)
            ),
            assertion(
                "l1",
                ListingStatusFact(S3, ListingStatus.EXCHANGE_LISTED),
                date(2010, 1, 4),
                delisting,
                ts(2015, 3, 3),
            ),
            assertion(
                "l2",
                ListingStatusFact(S3, ListingStatus.NOT_TRADING),
                delisting,
                None,
                ts(2015, 3, 3),
            ),
        ]
    )
    during = date(2012, 6, 1)
    assert value_at(store.ticker_of(S3, US, on=during, decision=LATE)) == "GONE"
    assert (
        value_at(store.listing_status(S3, on=during, decision=LATE))
        == ListingStatus.EXCHANGE_LISTED
    )
    assert (
        value_at(store.listing_status(S3, on=date(2020, 1, 2), decision=LATE))
        == ListingStatus.NOT_TRADING
    )


def test_absence_is_never_a_status() -> None:
    store = ReferenceStore([])
    result = store.listing_status(S1, on=date(2021, 1, 4), decision=LATE)
    assert result == NoEligibleInformation()
    with pytest.raises(Exception, match="no eligible assertion"):
        require_resolved(result)


def test_naive_decision_rejected() -> None:
    store = ReferenceStore([])
    with pytest.raises(ValueError, match="naive"):
        store.ticker_of(S1, US, on=date(2021, 1, 4), decision=datetime(2021, 1, 4, 18))


def test_provenance_carried_into_results() -> None:
    store = ReferenceStore(
        [assertion("t1", TickerFact(S1, US, "ABC"), date(2020, 1, 1), None, ts(2020, 1, 1))]
    )
    result = store.ticker_of(S1, US, on=date(2021, 1, 4), decision=LATE)
    assert isinstance(result, Resolved)
    assert [a.provenance for a in result.support] == [prov("t1")]
