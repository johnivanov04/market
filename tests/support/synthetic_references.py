"""Synthetic reference-data builders for tests. Every identifier and record is invented.

None of these records describes a real security, vendor or event. Source names such as
``vendor-a/reference`` are placeholders.
"""

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta

from hypothesis import strategies as st

from equity_research.calendar import AvailabilityBasis, KnownAt
from equity_research.security import (
    Assertion,
    EffectiveInterval,
    Fact,
    InstrumentType,
    InstrumentTypeFact,
    Provenance,
    RecordId,
    ReferenceRecord,
    ReferenceStore,
    Retraction,
    SecurityId,
    SourceId,
    SymbolNamespace,
    TickerFact,
    in_revision_scope,
)

SRC_A = SourceId("vendor-a/reference")
SRC_B = SourceId("vendor-b/reference")
ACTUAL = AvailabilityBasis.ACTUAL


def ts(y: int, m: int, d: int, hh: int = 12, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=UTC)


def known(at: datetime, basis: AvailabilityBasis = ACTUAL) -> KnownAt:
    return KnownAt(timestamp=at, basis=basis)


def prov(
    record: str, source: SourceId = SRC_A, snapshot: str = "synthetic-snapshot-1"
) -> Provenance:
    return Provenance(source=source, source_record_id=record, snapshot_id=snapshot)


def assertion(
    record: str,
    fact: Fact,
    start: date,
    end: date | None,
    known_ts: datetime,
    *,
    basis: AvailabilityBasis = ACTUAL,
    source: SourceId = SRC_A,
    supersedes: Sequence[str] = (),
) -> Assertion:
    return Assertion(
        record_id=RecordId(record),
        fact=fact,
        effective=EffectiveInterval(start, end),
        known_at=known(known_ts, basis),
        provenance=prov(record, source),
        supersedes=tuple(RecordId(r) for r in supersedes),
    )


def retraction(
    record: str, retracts: Sequence[str], known_ts: datetime, *, source: SourceId = SRC_A
) -> Retraction:
    return Retraction(
        record_id=RecordId(record),
        retracts=tuple(RecordId(r) for r in retracts),
        known_at=known(known_ts),
        provenance=prov(record, source),
    )


# -- Hypothesis: random but structurally valid record sets ---------------------------------------

SECURITIES = (SecurityId("S0"), SecurityId("S1"), SecurityId("S2"))
NAMESPACES = (SymbolNamespace("US"), SymbolNamespace("XNYS"))
SYMBOLS = ("ABC", "XYZ")
SOURCES = (SRC_A, SRC_B)
BASE_DAY = date(2026, 1, 1)
BASE_TS = datetime(2026, 1, 1, tzinfo=UTC)
HORIZON_MINUTES = 60 * 24 * 120

facts = st.one_of(
    st.builds(
        TickerFact,
        st.sampled_from(SECURITIES),
        st.sampled_from(NAMESPACES),
        st.sampled_from(SYMBOLS),
    ),
    st.builds(InstrumentTypeFact, st.sampled_from(SECURITIES), st.sampled_from(InstrumentType)),
)


def _interval(start: int, length: int | None) -> EffectiveInterval:
    first = BASE_DAY + timedelta(days=start)
    return EffectiveInterval(first, None if length is None else first + timedelta(days=length))


intervals = st.builds(_interval, st.integers(0, 150), st.none() | st.integers(1, 150))


@st.composite
def record_lists(
    draw: st.DrawFn, *, max_records: int = 14, first_minute: int = 0, prefix: str = "r"
) -> list[ReferenceRecord]:
    """Records in non-decreasing knowledge time. Revisions target only earlier records of the
    same source within revision scope, so every list is structurally valid on its own."""
    count = draw(st.integers(1, max_records))
    minutes = sorted(
        draw(
            st.lists(
                st.integers(first_minute, first_minute + HORIZON_MINUTES),
                min_size=count,
                max_size=count,
            )
        )
    )
    records: list[ReferenceRecord] = []
    for index, minute in enumerate(minutes):
        record_id = f"{prefix}{index:02d}"
        source = draw(st.sampled_from(SOURCES))
        stamp = KnownAt(
            timestamp=BASE_TS + timedelta(minutes=minute),
            basis=draw(st.sampled_from(AvailabilityBasis)),
        )
        prior = [r for r in records if isinstance(r, Assertion) and r.provenance.source == source]
        if prior and draw(st.integers(0, 7)) == 0:
            targets = draw(
                st.lists(
                    st.sampled_from(prior), min_size=1, max_size=2, unique_by=lambda a: a.record_id
                )
            )
            records.append(
                Retraction(
                    RecordId(record_id),
                    tuple(t.record_id for t in targets),
                    stamp,
                    prov(record_id, source),
                )
            )
            continue
        fact = draw(facts)
        in_scope = [p for p in prior if in_revision_scope(fact, p.fact)]
        supersedes: tuple[RecordId, ...] = ()
        if in_scope and draw(st.booleans()):
            supersedes = tuple(
                t.record_id
                for t in draw(
                    st.lists(
                        st.sampled_from(in_scope),
                        min_size=1,
                        max_size=2,
                        unique_by=lambda a: a.record_id,
                    )
                )
            )
        records.append(
            Assertion(
                RecordId(record_id),
                fact,
                draw(intervals),
                stamp,
                prov(record_id, source),
                supersedes,
            )
        )
    return records


def all_query_results(store: ReferenceStore, on: date, decision: datetime) -> tuple[object, ...]:
    """Every query the synthetic universe supports, at one (effective date, decision)."""
    results: list[object] = []
    for security in SECURITIES:
        results.append(store.instrument_type(security, on=on, decision=decision))
        for namespace in NAMESPACES:
            results.append(store.ticker_of(security, namespace, on=on, decision=decision))
    for namespace in NAMESPACES:
        for symbol in SYMBOLS:
            results.append(store.security_for_ticker(namespace, symbol, on=on, decision=decision))
    results.append(store.conflicts(decision))
    return tuple(results)
