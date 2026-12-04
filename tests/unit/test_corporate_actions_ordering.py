"""Corporate actions: F. ordering, ambiguity and direct-construction invariants."""

from fractions import Fraction

import pytest

from equity_research.accounting import (
    AccountingEvent,
    ActionId,
    ActionRecord,
    AmbiguousCorporateActionError,
    DividendRecord,
    EventId,
    EventRank,
    InsufficientCashError,
    InvalidAccountingInputError,
    OutOfOrderEventError,
    PortfolioState,
    apply_event,
    apply_events,
)
from equity_research.security import Provenance, SourceId
from support.synthetic_accounting import (
    SEC_A,
    SEC_B,
    SEC_C,
    SEC_D,
    SEC_E,
    START,
    Build,
    acquisition,
    act,
    at,
    buy,
    dividend,
    economic_view,
    entitle,
    every_labelling,
    resolve,
    sell,
    spinoff,
    split,
    unique_outcome,
    unresolved,
    worthless,
)

T = 60
EVIDENCE = Provenance(SourceId("synthetic/settlements"), "set-1", "snap-1")


def base(cash: int = 0) -> PortfolioState:
    return PortfolioState(cash, {SEC_A: 30, SEC_B: 20, SEC_C: 10, SEC_D: 6}, START)


# -- overlapping transformations -----------------------------------------------------------

OVERLAPS: dict[str, tuple[Build, Build]] = {
    "acquisition+split": (
        lambda i: act(i, acquisition("M1", SEC_A, T, cash=1)),
        lambda i: split(i, SEC_A, 2, 1, T),
    ),
    "acquisition+dividend": (
        lambda i: act(i, acquisition("M1", SEC_A, T, cash=1)),
        lambda i: entitle(i, dividend("DIV-1", SEC_A, 1, T)),
    ),
    "spinoff+child-dividend": (
        lambda i: act(i, spinoff("S1", SEC_A, SEC_E, 1, T)),
        lambda i: entitle(i, dividend("DIV-1", SEC_E, 1, T)),
    ),
    "spinoff+parent-dividend": (
        lambda i: act(i, spinoff("S1", SEC_A, SEC_E, 1, T)),
        lambda i: entitle(i, dividend("DIV-1", SEC_A, 1, T)),
    ),
    "acquisition-into-splitting-successor": (
        lambda i: act(i, acquisition("M1", SEC_A, T, successor=SEC_B, shares=1)),
        lambda i: split(i, SEC_B, 2, 1, T),
    ),
    "spinoff-child-acquired": (
        lambda i: act(i, spinoff("S1", SEC_A, SEC_E, 1, T)),
        lambda i: act(i, acquisition("M1", SEC_E, T, cash=1)),
    ),
    "two-acquisitions-of-one-target": (
        lambda i: act(i, acquisition("M1", SEC_A, T, cash=1)),
        lambda i: act(i, acquisition("M2", SEC_A, T, successor=SEC_B, shares=1)),
    ),
    "two-acquisitions-into-one-successor": (
        lambda i: act(i, acquisition("M1", SEC_A, T, successor=SEC_B, shares=1)),
        lambda i: act(i, acquisition("M2", SEC_C, T, successor=SEC_B, shares=1)),
    ),
    "acquired-successor-of-another-acquisition": (
        lambda i: act(i, acquisition("M1", SEC_A, T, successor=SEC_B, shares=1)),
        lambda i: act(i, acquisition("M2", SEC_B, T, cash=1)),
    ),
}


@pytest.mark.parametrize("pair", list(OVERLAPS.values()), ids=list(OVERLAPS))
def test_overlapping_transformations_fail_closed_in_every_order(pair: tuple[Build, Build]) -> None:
    state = base()
    for events in every_labelling(pair):
        with pytest.raises(AmbiguousCorporateActionError):
            apply_events(state, events)
    first, second = sorted((pair[0]("x1"), pair[1]("x2")), key=lambda e: e.rank)
    applied = apply_event(state, first)
    if first.rank == second.rank:
        with pytest.raises(AmbiguousCorporateActionError):
            apply_event(applied, second)  # incrementally, either way round
        with pytest.raises(AmbiguousCorporateActionError):
            apply_event(apply_event(state, second), first)
    else:
        with pytest.raises(AmbiguousCorporateActionError):
            apply_event(applied, second)
        with pytest.raises(OutOfOrderEventError):
            apply_event(apply_event(state, second), first)
    assert state == base()


def test_resolution_overlapping_a_same_time_split_fails_closed() -> None:
    claimed = apply_event(base(), act("c", unresolved("U1", SEC_A, T - 10)))
    pair: tuple[Build, Build] = (
        lambda i: resolve(i, "U1", acquisition("M1", SEC_A, T, successor=SEC_B, shares=1)),
        lambda i: split(i, SEC_B, 2, 1, T),
    )
    for events in every_labelling(pair):
        with pytest.raises(AmbiguousCorporateActionError):
            apply_events(claimed, events)


def test_independent_actions_on_distinct_securities_remain_valid_and_label_free() -> None:
    builds: list[Build] = [
        lambda i: act(
            i, acquisition("M1", SEC_A, T, cash=2, successor=SEC_E, shares=Fraction(1, 2))
        ),
        lambda i: act(i, spinoff("S1", SEC_B, SEC_D, Fraction(1, 4), T)),
        lambda i: split(i, SEC_C, 3, 1, T),
        lambda i: buy(i, SEC_E, 1, 60, T),  # funded by the acquisition's boundary cash
    ]
    result = unique_outcome(base(cash=0), builds)
    assert result is not None
    assert result.cash == 0
    assert dict(result.positions) == {SEC_B: 20, SEC_C: 30, SEC_D: 11, SEC_E: 16}


def test_transformation_precedes_trades_and_cannot_be_inserted_after_them() -> None:
    traded = apply_event(base(cash=100), sell("s", SEC_B, 1, 1, T))
    with pytest.raises(OutOfOrderEventError):
        apply_event(traded, act("a", spinoff("S1", SEC_A, SEC_E, 1, T)))


def test_event_relabelling_changes_audit_references_not_economics() -> None:
    builds: list[Build] = [
        lambda i: act(i, acquisition("M1", SEC_A, T, cash=1, deferred=True)),
        lambda i: act(i, worthless("W1", SEC_C, T)),
        lambda i: sell(i, SEC_B, 20, 1, T),
    ]
    one = apply_events(base(), [b(i) for b, i in zip(builds, ["e0", "e1", "e2"], strict=True)])
    two = apply_events(base(), [b(i) for b, i in zip(builds, ["e2", "e0", "e1"], strict=True)])
    assert economic_view(one) == economic_view(two)
    assert one != two  # which event applied which action differs, for audit


# -- direct-construction invariants -----------------------------------------------------------

M1 = acquisition("M1", SEC_A, T, cash=5, deferred=True)
U1 = unresolved("U1", SEC_A, T)
W1 = worthless("W1", SEC_A, T + 10)


def restored(
    *records: ActionRecord,
    positions: dict[object, int] | None = None,
    as_of: int = T + 100,
    last_rank: EventRank | None = EventRank.BUY,
    extra_ids: tuple[str, ...] = (),
    dividends: tuple[DividendRecord, ...] = (),
) -> PortfolioState:
    ids = {r.applied_by for r in records} | {r.settled_by for r in records if r.settled_by}
    ids |= {d.entitled_by for d in dividends} | {EventId(i) for i in extra_ids}
    return PortfolioState(
        0,
        positions or {},  # type: ignore[arg-type]
        at(as_of),
        last_rank,
        frozenset(ids),
        dividends={d.dividend_id: d for d in dividends},
        corporate_actions={r.action_id: r for r in records},
    )


def test_consistent_direct_construction_is_accepted() -> None:
    settled = ActionRecord(
        M1,
        10,
        EventId("a1"),
        settled_by=EventId("s1"),
        settled_at=at(T + 50),
        settlement_provenance=EVIDENCE,
    )
    claim = ActionRecord(unresolved("U2", SEC_B, T), 4, EventId("a2"))
    state = restored(settled, claim, positions={SEC_B: 4})
    assert state.restricted_securities == {SEC_B: ActionId("U2")}
    assert state.terminated_securities == {SEC_A}


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: restored(ActionRecord(M1, 10, EventId("a1")), as_of=T - 1), "after the state"),
        (
            lambda: restored(
                ActionRecord(
                    M1,
                    10,
                    EventId("a1"),
                    settled_by=EventId("s1"),
                    settled_at=at(T + 50),
                    settlement_provenance=EVIDENCE,
                ),
                as_of=T + 40,
            ),
            "after the state",
        ),
        (
            lambda: PortfolioState(
                0,
                {},
                at(T + 1),
                corporate_actions={M1.action_id: ActionRecord(M1, 1, EventId("a1"))},
            ),
            "not an applied event",
        ),
        (
            lambda: restored(
                ActionRecord(M1, 10, EventId("a1")),
                dividends=(DividendRecord(dividend("DIV-1", SEC_B, 1, T), 1, EventId("a1")),),
            ),
            "several lifecycle steps",
        ),
        (
            lambda: restored(
                ActionRecord(M1, 10, EventId("a1")), as_of=T, last_rank=EventRank.SPLIT
            ),
            "requires last_rank",
        ),
        (
            lambda: restored(
                ActionRecord(M1, 10, EventId("a1")),
                ActionRecord(spinoff("S1", SEC_C, SEC_A, 1, T), 1, EventId("a2")),
                as_of=T,
                last_rank=EventRank.CORPORATE_ACTION,
            ),
            "ambiguous",
        ),
        (
            lambda: restored(ActionRecord(M1, 10, EventId("a1")), positions={SEC_A: 3}),
            "extinguished",
        ),
        (
            lambda: restored(ActionRecord(U1, 10, EventId("a1")), positions={SEC_A: 9}),
            "frozen holding",
        ),
        (
            lambda: restored(ActionRecord(U1, 10, EventId("a1"), resolved_by=ActionId("W1"))),
            "unrecorded outcome",
        ),
        (
            lambda: restored(
                ActionRecord(U1, 10, EventId("a1"), resolved_by=ActionId("W1")),
                ActionRecord(W1, 9, EventId("a2"), resolves=ActionId("U1")),
            ),
            "does not match",
        ),
        (
            lambda: restored(
                ActionRecord(M1, 0, EventId("a1")),
                ActionRecord(worthless("W2", SEC_A, T + 1), 0, EventId("a2")),
            ),
            "only once",
        ),
    ],
    ids=[
        "action-after-as-of",
        "settlement-after-as-of",
        "event-not-applied",
        "event-reused",
        "cursor-behind",
        "overlap-at-as-of",
        "position-in-extinguished",
        "frozen-holding-mismatch",
        "dangling-resolution",
        "resolution-quantity-mismatch",
        "extinguished-twice",
    ],
)
def test_contradictory_direct_construction_is_rejected(make: object, message: str) -> None:
    with pytest.raises(InvalidAccountingInputError, match=message):
        make()  # type: ignore[operator]


def test_record_level_lifecycle_metadata_is_coherent() -> None:
    with pytest.raises(InvalidAccountingInputError, match="together"):
        ActionRecord(M1, 1, EventId("a"), settled_by=EventId("s"))
    with pytest.raises(InvalidAccountingInputError, match="after effective_at"):
        ActionRecord(
            M1,
            1,
            EventId("a"),
            settled_by=EventId("s"),
            settled_at=at(T),
            settlement_provenance=EVIDENCE,
        )
    with pytest.raises(InvalidAccountingInputError, match="only deferred"):
        ActionRecord(
            acquisition("M2", SEC_A, T, cash=1),
            1,
            EventId("a"),
            settled_by=EventId("s"),
            settled_at=at(T + 1),
            settlement_provenance=EVIDENCE,
        )
    with pytest.raises(InvalidAccountingInputError, match="only a terminal"):
        ActionRecord(U1, 1, EventId("a"), resolves=ActionId("U0"))
    with pytest.raises(InvalidAccountingInputError, match="only an unresolved"):
        ActionRecord(W1, 1, EventId("a"), resolved_by=ActionId("W9"))
    with pytest.raises(InvalidAccountingInputError):
        ActionRecord(M1, -1, EventId("a"))
    record = ActionRecord(M1, Fraction(7, 3), EventId("a"))
    assert (record.cash_amount, record.outstanding) == (Fraction(35, 3), Fraction(35, 3))


def test_caller_owned_inputs_cannot_alter_the_state() -> None:
    records = {M1.action_id: ActionRecord(M1, 10, EventId("a1"))}
    state = PortfolioState(
        0, {}, at(T + 1), EventRank.BUY, frozenset({EventId("a1")}), corporate_actions=records
    )
    records.clear()
    assert state.consideration_receivables_total == 50
    with pytest.raises(TypeError):
        state.corporate_actions[ActionId("X")] = None  # type: ignore[index]


def test_failed_batches_leave_no_partial_transformation() -> None:
    state = base(cash=0)
    events: list[AccountingEvent] = [
        act("a1", acquisition("M1", SEC_A, T, cash=1)),
        act("a2", spinoff("S1", SEC_B, SEC_E, 1, T)),
        buy("b1", SEC_E, 1, 31, T),  # $30 of boundary cash is not enough
    ]
    with pytest.raises(InsufficientCashError):
        apply_events(state, events)
    assert state == base(cash=0)
    assert state.corporate_actions == {}
