"""E. Hypothesis properties of point-in-time reference queries on random synthetic records."""

from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

from hypothesis import event, given
from hypothesis import strategies as st

from equity_research.calendar import AvailabilityBasis, KnownAt, is_available
from equity_research.security import (
    AmbiguousIdentity,
    Assertion,
    Conflict,
    EffectiveInterval,
    Fact,
    InstrumentType,
    InstrumentTypeFact,
    NoEligibleInformation,
    RecordId,
    ReferenceRecord,
    ReferenceStore,
    Resolved,
    Retraction,
    SecurityId,
    TickerFact,
)
from support.synthetic_references import (
    BASE_DAY,
    BASE_TS,
    HORIZON_MINUTES,
    NAMESPACES,
    SOURCES,
    SYMBOLS,
    all_query_results,
    facts,
    intervals,
    prov,
    record_lists,
)

ACTUAL = AvailabilityBasis.ACTUAL
BOUND = AvailabilityBasis.CONSERVATIVE_BOUND
ESTIMATED = AvailabilityBasis.ESTIMATED

# Generated intervals start on days 0-150; query mostly inside that range, plus its edges.
query_days = st.integers(-5, 200).map(lambda d: BASE_DAY + timedelta(days=d))
# Biased towards later decisions so that most records are eligible and queries are informative.
decisions = st.integers(-60, HORIZON_MINUTES + 60 * 24 * 60).map(
    lambda m: BASE_TS + timedelta(minutes=m)
)
offsets = st.integers(-14 * 60, 14 * 60).map(lambda m: timezone(timedelta(minutes=m)))


def sum_pair(pair: tuple[datetime, timedelta]) -> datetime:
    return pair[0] + pair[1]


def decision_near(records: list[ReferenceRecord]) -> st.SearchStrategy[datetime]:
    """Mostly a record's knowledge timestamp +/- 1 microsecond (the leakage boundaries),
    sometimes anywhere."""
    stamps = sorted({r.known_at.timestamp for r in records})
    tick = st.sampled_from((-1, 0, 1)).map(lambda us: timedelta(microseconds=us))
    # Hypothesis favours early elements of sampled_from, so also sample latest-first.
    near_early = st.tuples(st.sampled_from(stamps), tick).map(sum_pair)
    near_late = st.tuples(st.sampled_from(stamps[::-1]), tick).map(sum_pair)
    after_all = st.just(stamps[-1] + timedelta(days=1))
    return st.one_of(near_late, near_early, after_all, decisions)


def day_near(records: list[ReferenceRecord]) -> st.SearchStrategy[date]:
    """Mostly an effective-interval edge +/- 1 day, sometimes anywhere."""
    edges = sorted(
        {
            edge
            for r in records
            if isinstance(r, Assertion)
            for edge in (r.effective.start, r.effective.end)
            if edge is not None
        }
    )
    near = st.tuples(st.sampled_from(edges), st.sampled_from((-1, 0, 1))).map(
        lambda pair: pair[0] + timedelta(days=pair[1])
    )
    return st.one_of(near, near, query_days) if edges else query_days


def informative(results: tuple[object, ...]) -> bool:
    """True if any query found eligible information (resolved or conflicting)."""
    return any(r != NoEligibleInformation() and r != () for r in results)


@given(records=record_lists(), data=st.data())
def test_input_order_does_not_change_results(
    records: list[ReferenceRecord], data: st.DataObject
) -> None:
    on, decision = data.draw(day_near(records)), data.draw(decision_near(records))
    shuffled = data.draw(st.permutations(records))
    assert all_query_results(ReferenceStore(records), on, decision) == all_query_results(
        ReferenceStore(shuffled), on, decision
    )


@st.composite
def unavailable_additions(
    draw: st.DrawFn, existing: list[ReferenceRecord], decision: datetime
) -> list[ReferenceRecord]:
    """Records that are not eligible at ``decision``: either known strictly after it, or
    ESTIMATED. They may supersede or retract existing records of the same source."""
    latest = max([decision, *(r.known_at.timestamp for r in existing)])
    additions: list[ReferenceRecord] = []
    for index in range(draw(st.integers(1, 5))):
        record_id = f"x{index:02d}"
        when = latest + timedelta(minutes=draw(st.integers(1, 10_000)))
        basis = draw(st.sampled_from(AvailabilityBasis))
        stamp = KnownAt(timestamp=when, basis=basis)
        template = draw(st.sampled_from(existing))
        source = template.provenance.source
        if isinstance(template, Assertion) and draw(st.booleans()):
            if draw(st.booleans()):
                additions.append(
                    Retraction(
                        RecordId(record_id), (template.record_id,), stamp, prov(record_id, source)
                    )
                )
            else:
                additions.append(
                    Assertion(
                        RecordId(record_id),
                        template.fact,
                        draw(intervals),
                        stamp,
                        prov(record_id, source),
                        supersedes=(template.record_id,),
                    )
                )
        else:
            fact = (
                template.fact
                if isinstance(template, Assertion)
                else TickerFact(SecurityId("S9"), NAMESPACES[0], "NEW")
            )
            additions.append(
                Assertion(
                    RecordId(record_id), fact, draw(intervals), stamp, prov(record_id, source)
                )
            )
    return additions


@given(records=record_lists(), data=st.data())
def test_records_unavailable_at_decision_cannot_change_results(
    records: list[ReferenceRecord], data: st.DataObject
) -> None:
    on, decision = data.draw(day_near(records)), data.draw(decision_near(records))
    additions = data.draw(unavailable_additions(records, decision))
    assert not any(is_available(r.known_at, decision) for r in additions)
    before = all_query_results(ReferenceStore(records), on, decision)
    after = all_query_results(ReferenceStore([*records, *additions]), on, decision)
    event("informative at decision" if informative(before) else "nothing eligible at decision")
    assert before == after


@given(records=record_lists(), data=st.data())
def test_changing_future_corrections_cannot_change_earlier_results(
    records: list[ReferenceRecord], data: st.DataObject
) -> None:
    on, decision = data.draw(day_near(records)), data.draw(decision_near(records))
    # Records known strictly after the decision may be dropped or have their intervals
    # rewritten. Only later records can reference them, so the store stays valid.
    future = {r.record_id for r in records if r.known_at.timestamp > decision}
    altered: list[ReferenceRecord] = []
    for record in records:
        if record.record_id not in future:
            altered.append(record)
        elif isinstance(record, Assertion) and data.draw(st.booleans()):
            altered.append(replace(record, effective=data.draw(intervals)))
        elif isinstance(record, Retraction):
            altered.append(record)
    while True:  # drop revisions whose targets were dropped, transitively
        kept = {r.record_id for r in altered}
        valid = [
            r
            for r in altered
            if all(t in kept for t in (r.supersedes if isinstance(r, Assertion) else r.retracts))
        ]
        if len(valid) == len(altered):
            break
        altered = valid
    before = all_query_results(ReferenceStore(records), on, decision)
    event("informative at decision" if informative(before) else "nothing eligible at decision")
    event("future records changed" if future else "no future records")
    assert before == all_query_results(ReferenceStore(altered), on, decision)


@given(
    lengths=st.lists(st.integers(1, 60), min_size=2, max_size=5),
    gaps=st.lists(st.integers(0, 30), min_size=5, max_size=5),
    probe=st.integers(0, 400),
)
def test_ticker_reuse_never_merges_identities(
    lengths: list[int], gaps: list[int], probe: int
) -> None:
    # One symbol, held by a different security in each consecutive, non-overlapping period.
    namespace = NAMESPACES[0]
    records: list[Assertion] = []
    periods: list[tuple[SecurityId, EffectiveInterval]] = []
    cursor = BASE_DAY
    for index, (length, gap) in enumerate(zip(lengths, gaps, strict=False)):
        cursor += timedelta(days=gap)
        interval = EffectiveInterval(cursor, cursor + timedelta(days=length))
        security = SecurityId(f"R{index}")
        periods.append((security, interval))
        records.append(
            Assertion(
                RecordId(f"t{index}"),
                TickerFact(security, namespace, "ABC"),
                interval,
                KnownAt(BASE_TS, AvailabilityBasis.ACTUAL),
                prov(f"t{index}"),
            )
        )
        cursor += timedelta(days=length)
    store = ReferenceStore(records)
    decision = BASE_TS + timedelta(days=1)
    day = BASE_DAY + timedelta(days=probe)
    holders = [i for i, (_, interval) in enumerate(periods) if interval.contains(day)]
    result = store.security_for_ticker(namespace, "ABC", on=day, decision=decision)
    if holders:
        (index,) = holders  # periods never overlap
        assert result == Resolved(periods[index][0], (records[index],))
    else:
        assert result == NoEligibleInformation()
    assert store.conflicts(decision) == ()
    for security, interval in periods:
        own = store.ticker_of(security, namespace, on=day, decision=decision)
        assert isinstance(own, Resolved) == interval.contains(day)


@given(records=record_lists(), data=st.data())
def test_equivalent_timestamps_give_equivalent_results(
    records: list[ReferenceRecord], data: st.DataObject
) -> None:
    on, decision = data.draw(day_near(records)), data.draw(decision_near(records))

    def shifted(record: ReferenceRecord) -> ReferenceRecord:
        zone = data.draw(offsets)
        stamp = replace(record.known_at, timestamp=record.known_at.timestamp.astimezone(zone))
        return replace(record, known_at=stamp)

    elsewhere = [shifted(r) for r in records]
    assert all_query_results(ReferenceStore(records), on, decision) == all_query_results(
        ReferenceStore(elsewhere), on, decision.astimezone(data.draw(offsets))
    )


@given(records=record_lists(), data=st.data())
def test_mutating_caller_collections_does_not_change_the_store(
    records: list[ReferenceRecord], data: st.DataObject
) -> None:
    on, decision = data.draw(day_near(records)), data.draw(decision_near(records))
    source = list(records)
    store = ReferenceStore(source)
    snapshot = (store.records, all_query_results(store, on, decision))
    action = data.draw(st.sampled_from(["clear", "reverse", "pop", "append"]))
    if action == "clear":
        source.clear()
    elif action == "reverse":
        source.reverse()
    elif action == "pop":
        source.pop()
    else:
        source.append(source[0])
    assert (store.records, all_query_results(store, on, decision)) == snapshot


# -- targeted future-information leakage ---------------------------------------------------------


def _changed_value(fact: Fact) -> Fact:
    """A same-scope fact with a different value: a plausible correction of ``fact``."""
    match fact:
        case TickerFact():
            return TickerFact(fact.security_id, fact.namespace, fact.symbol + "X")
        case InstrumentTypeFact():
            other = next(t for t in InstrumentType if t is not fact.instrument_type)
            return InstrumentTypeFact(fact.security_id, other)
        case _:
            return fact


def _query_for(store: ReferenceStore, fact: Fact, on: date, decision: datetime) -> object:
    match fact:
        case TickerFact():
            return store.ticker_of(fact.security_id, fact.namespace, on=on, decision=decision)
        case InstrumentTypeFact():
            return store.instrument_type(fact.security_id, on=on, decision=decision)
        case _:
            raise AssertionError(f"unsupported fact {fact!r}")


def _supported_by(result: object, record_id: RecordId) -> bool:
    if isinstance(result, Resolved):
        return any(a.record_id == record_id for a in result.support)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if isinstance(result, Conflict):
        return any(
            a.record_id == record_id
            for c in result.candidates  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            for a in c.support  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
        )
    return False


@st.composite
def leakage_scenarios(
    draw: st.DrawFn,
) -> tuple[list[ReferenceRecord], Assertion, ReferenceRecord, date, datetime]:
    """Background noise, plus an original assertion that is **eligible** at the decision and
    covers the queried date, plus a revision of it (superseding assertion or retraction)
    that is **not** eligible at the decision. Suppressing the original would change the
    answer, so any leakage of the revision is observable on every example."""
    noise = draw(record_lists(max_records=8, prefix="n"))
    decision = BASE_TS + timedelta(
        days=draw(st.integers(5, 100)), minutes=draw(st.integers(0, 1439))
    )
    original_known = draw(
        st.sampled_from(
            (
                KnownAt(decision, ACTUAL),  # eligible exactly at the decision
                KnownAt(decision - timedelta(microseconds=1), BOUND),
                KnownAt(decision - timedelta(days=3), ACTUAL),
                KnownAt(decision - timedelta(days=3), BOUND),
            )
        )
    )
    source = draw(st.sampled_from(SOURCES))
    fact = draw(facts)
    effective = draw(intervals)
    original = Assertion(RecordId("o0"), fact, effective, original_known, prov("o0", source))
    revision_known = draw(
        st.sampled_from(
            (
                KnownAt(decision, BOUND),  # boundary: a bound equal to the decision is ineligible
                KnownAt(decision + timedelta(microseconds=1), ACTUAL),
                KnownAt(decision + timedelta(days=2), ACTUAL),
                KnownAt(decision + timedelta(days=2), BOUND),
                KnownAt(decision - timedelta(days=1), ESTIMATED),
                KnownAt(decision + timedelta(days=2), ESTIMATED),
            )
        )
    )
    if draw(st.booleans()):
        revision: ReferenceRecord = Retraction(
            RecordId("x0"), (RecordId("o0"),), revision_known, prov("x0", source)
        )
    else:
        replacement = draw(st.sampled_from((fact, _changed_value(fact))))
        revision = Assertion(
            RecordId("x0"),
            replacement,
            draw(intervals),
            revision_known,
            prov("x0", source),
            supersedes=(RecordId("o0"),),
        )
    span = 150 if effective.end is None else (effective.end - effective.start).days
    on = effective.start + timedelta(days=draw(st.integers(0, span - 1)))
    return noise, original, revision, on, decision


@given(scenario=leakage_scenarios())
def test_unavailable_revision_never_suppresses_an_eligible_assertion(
    scenario: tuple[list[ReferenceRecord], Assertion, ReferenceRecord, date, datetime],
) -> None:
    noise, original, revision, on, decision = scenario
    assert is_available(original.known_at, decision)
    assert not is_available(revision.known_at, decision)
    with_revision = ReferenceStore([*noise, original, revision])
    without_revision = ReferenceStore([*noise, original])
    event(type(revision).__name__)
    event(f"revision basis {revision.known_at.basis.value}")
    # The original is visible and supports the answer for its own key...
    assert _supported_by(_query_for(with_revision, original.fact, on, decision), original.record_id)
    # ...and the unavailable revision changes no answer at all.
    assert all_query_results(with_revision, on, decision) == all_query_results(
        without_revision, on, decision
    )


# -- identity resolution agrees with the identity audit -------------------------------------------


@given(records=record_lists(), data=st.data())
def test_identity_resolution_is_consistent_with_the_audit(
    records: list[ReferenceRecord], data: st.DataObject
) -> None:
    on, decision = data.draw(day_near(records)), data.draw(decision_near(records))
    store = ReferenceStore(records)
    findings = [f for f in store.conflicts(decision) if f.overlap.contains(on)]
    by_symbol = {f.key for f in findings if f.rule == "ticker assigned to several securities"}
    by_security = {
        f.key for f in findings if f.rule == "security has several tickers in one namespace"
    }
    for namespace in NAMESPACES:
        for symbol in SYMBOLS:
            identity = store.resolve_ticker_identity(namespace, symbol, on=on, decision=decision)
            symbol_ambiguous = repr((namespace, symbol)) in by_symbol
            match identity:
                case Resolved():
                    event("identity resolved")
                    assert not symbol_ambiguous
                    assert repr((identity.value, namespace)) not in by_security
                case NoEligibleInformation():
                    assert not symbol_ambiguous
                case AmbiguousIdentity():
                    event("identity ambiguous")
                    candidates = (
                        identity.forward.values
                        if isinstance(identity.forward, Conflict)
                        else (identity.forward.value,)
                    )
                    assert symbol_ambiguous or any(
                        repr((security, namespace)) in by_security for security in candidates
                    )
