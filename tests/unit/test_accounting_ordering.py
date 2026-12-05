"""H. Simultaneous batches, temporal boundaries and ambiguous splits (1C.3A hardening).

A *complete simultaneous batch* is every event at one timestamp supplied to one
``apply_events`` call. Its feasibility must depend only on the aggregate, never on event
identifiers or listing order. Incrementally supplied events are checked against the
history applied so far, and the cursor forbids inserting into it.
"""

from collections.abc import Sequence
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import event, given
from hypothesis import strategies as st

from equity_research.accounting import (
    AccountingEvent,
    AmbiguousSplitError,
    EventRank,
    InsufficientCashError,
    InsufficientPositionError,
    OutOfOrderEventError,
    PortfolioState,
    Side,
    StockSplit,
    Trade,
    apply_event,
    apply_events,
    order_key,
)
from equity_research.security import SecurityId
from support.synthetic_accounting import (
    SEC_A,
    SEC_B,
    SEC_C,
    SEC_D,
    SEC_E,
    SEC_F,
    SECURITIES,
    START,
    Build,
    acquisition,
    act,
    buy,
    dividend,
    entitle,
    every_labelling,
    labelled,
    outcome,
    pay,
    sell,
    settle,
    spinoff,
    split,
    trade,
    unique_outcome,
)

SEC_X = SecurityId("SEC-X")  # an unheld security, acquired only in the rank-pair test
T = 60  # minutes after START: the common timestamp of each simultaneous batch


def held(cash: Decimal | int = 0, **quantities: int) -> PortfolioState:
    """A state at ``START`` with ``cash`` and positions such as ``a=1, b=2``."""
    ids = {"a": SEC_A, "b": SEC_B, "c": SEC_C}
    return PortfolioState(cash, {ids[k]: q for k, q in quantities.items()}, START)


# -- simultaneous batches ---------------------------------------------------------


def test_net_debit_sell_feasibility_does_not_depend_on_event_ids() -> None:
    # Zero cash. Selling A raises $10 gross but costs $15; selling B raises $20 at no
    # cost. Together they net +$15. Before the fix, naming A's sell "a" (so it applied
    # first) failed, while naming it "z" succeeded.
    state = held(0, a=1, b=1)
    builds: list[Build] = [
        lambda i: sell(i, SEC_A, 1, 10, T, 15),
        lambda i: sell(i, SEC_B, 1, 20, T, 0),
    ]
    result = unique_outcome(state, builds)
    assert result is not None
    assert result.cash == 15
    assert dict(result.positions) == {}


def test_net_debit_sell_is_valid_and_never_capped() -> None:
    debit = sell("s1", SEC_A, 1, 10, T, 15)
    assert debit.rank is EventRank.NET_DEBIT_SELL
    assert debit.cash_flow == -5
    assert sell("s2", SEC_A, 1, 10, T, 10).rank is EventRank.SELL  # zero net: cash-raising
    assert buy("b1", SEC_A, 1, 10, T, 1).cash_flow == -11
    result = apply_event(held(5, a=1), debit)
    assert (result.cash, dict(result.positions)) == (0, {})  # charged in full: $15
    with pytest.raises(InsufficientCashError):
        apply_event(held(Decimal("4.99"), a=1), debit)


def test_aggregate_cash_constraint_spans_sells_net_debit_sells_and_buys() -> None:
    # 0 + 20 (sell B) - 5 (net-debit sell A) - 15 (buy C) = 0: exactly feasible.
    def batch(buy_price: int) -> list[Build]:
        return [
            lambda i: sell(i, SEC_A, 1, 10, T, 15),
            lambda i: sell(i, SEC_B, 1, 20, T),
            lambda i: buy(i, SEC_C, 1, buy_price, T),
        ]

    state = held(0, a=1, b=1)
    result = unique_outcome(state, batch(15))
    assert result is not None
    assert (result.cash, dict(result.positions)) == (0, {SEC_C: 1})
    assert unique_outcome(state, batch(16)) is None


def test_aggregate_overselling_rejected_in_any_order() -> None:
    state = held(0, a=10)
    each_fits: list[Build] = [lambda i: sell(i, SEC_A, 6, 1, T), lambda i: sell(i, SEC_A, 5, 1, T)]
    for events in every_labelling(each_fits):
        with pytest.raises(InsufficientPositionError):
            apply_events(state, events)
    assert state == held(0, a=10)
    exactly_all: list[Build] = [
        lambda i: sell(i, SEC_A, 6, 1, T),
        lambda i: sell(i, SEC_A, 4, 1, T),
    ]
    result = unique_outcome(state, exactly_all)
    assert result is not None
    assert (result.cash, dict(result.positions)) == (10, {})


def test_aggregate_unaffordable_buying_rejected_in_any_order() -> None:
    state = held(100)
    each_fits: list[Build] = [lambda i: buy(i, SEC_A, 1, 60, T), lambda i: buy(i, SEC_B, 1, 41, T)]
    for events in every_labelling(each_fits):
        with pytest.raises(InsufficientCashError):
            apply_events(state, events)
    assert state == held(100)
    exactly_all: list[Build] = [
        lambda i: buy(i, SEC_A, 1, 60, T),
        lambda i: buy(i, SEC_B, 1, 40, T),
    ]
    result = unique_outcome(state, exactly_all)
    assert result is not None
    assert (result.cash, dict(result.positions)) == (0, {SEC_A: 1, SEC_B: 1})


def test_shares_bought_at_a_timestamp_cannot_fund_a_sale_at_that_timestamp() -> None:
    # Sells precede buys, so a same-timestamp buy never covers a same-timestamp sale.
    for events in every_labelling(
        [lambda i: buy(i, SEC_A, 1, 1, T), lambda i: sell(i, SEC_A, 1, 1, T)]
    ):
        with pytest.raises(InsufficientPositionError):
            apply_events(held(10), events)


def test_splits_and_trades_of_distinct_securities_at_one_timestamp() -> None:
    state = held(0, a=10, b=9)
    builds: list[Build] = [
        lambda i: split(i, SEC_A, 2, 1, T),
        lambda i: split(i, SEC_B, 1, 3, T),
        lambda i: sell(i, SEC_A, 20, 1, T),  # post-split shares: all 20
        lambda i: sell(i, SEC_B, 3, 1, T),  # post-split shares: all 3
    ]
    result = unique_outcome(state, builds)
    assert result is not None
    assert (result.cash, dict(result.positions)) == (23, {})


def test_ordering_convention_is_enforced_independently_of_identifiers() -> None:
    # In every pair, the event with the earlier rank has the lexicographically later ID.
    events = [
        buy("a", SEC_C, 1, 1, T),
        sell("b", SEC_A, 1, 1, T, 5),  # net debit
        sell("c", SEC_B, 1, 5, T),  # net credit
        split("d", SEC_A, 2, 1, T),
    ]
    ranks = [order_key(e)[1] for e in sorted(events, key=order_key)]
    assert ranks == [EventRank.SPLIT, EventRank.SELL, EventRank.NET_DEBIT_SELL, EventRank.BUY]


# -- ambiguous splits -------------------------------------------------------------


@pytest.mark.parametrize(("first", "second"), [((2, 1), (2, 1)), ((2, 1), (3, 1))])
def test_two_splits_of_one_security_at_one_timestamp_are_rejected(
    first: tuple[int, int], second: tuple[int, int]
) -> None:
    # Same ratio could be one action recorded twice; it could also be two actions. A
    # different ratio proves neither. Never compounded, never ordered by ID.
    state = held(0, a=10)
    one = split("s1", SEC_A, *first, T)
    two = split("s2", SEC_A, *second, T)
    for events in ([one, two], [two, one]):
        with pytest.raises(AmbiguousSplitError):
            apply_events(state, events)
    after_one = apply_event(state, one)
    with pytest.raises(AmbiguousSplitError):
        apply_event(after_one, two)  # incrementally as well
    assert after_one.quantity(SEC_A) == 10 * Fraction(*first)


def test_splits_of_one_security_at_distinct_timestamps_compound() -> None:
    # Distinct effective times are distinct actions as far as accounting can tell. The
    # caller's normalization must make sure that is true (see the docs).
    result = apply_events(
        held(0, a=10), [split("s1", SEC_A, 2, 1, T), split("s2", SEC_A, 2, 1, T + 1)]
    )
    assert result.quantity(SEC_A) == 40
    assert result.splits_at_as_of == frozenset({SEC_A})
    # The ambiguity window is one timestamp: a split of A at T does not block A's split at
    # T + 1, even when B's split at T + 1 was applied in between.
    later = apply_events(
        held(0, a=10, b=10),
        [
            split("s1", SEC_A, 2, 1, T),
            split("s2", SEC_B, 2, 1, T + 1),
            split("s3", SEC_A, 3, 1, T + 1),
        ],
    )
    assert (later.quantity(SEC_A), later.splits_at_as_of) == (60, frozenset({SEC_A, SEC_B}))


def test_split_of_another_security_at_the_same_timestamp_is_unambiguous() -> None:
    after = apply_event(held(0, a=10, b=10), split("s1", SEC_A, 2, 1, T))
    result = apply_event(after, split("s2", SEC_B, 2, 1, T))
    assert (result.quantity(SEC_A), result.quantity(SEC_B)) == (20, 20)


# -- temporal boundaries ----------------------------------------------------------


@pytest.mark.parametrize(
    "event_",
    [
        buy("b1", SEC_A, 1, 1, 0),
        sell("s1", SEC_A, 1, 1, 0),
        sell("s2", SEC_A, 1, 1, 0, 5),
        split("x1", SEC_A, 2, 1, 0),
    ],
    ids=["buy", "sell", "net-debit-sell", "split"],
)
def test_initial_boundary_admits_any_event_exactly_at_initialization(
    event_: AccountingEvent,
) -> None:
    state = held(10, a=1)  # as_of == START, nothing applied yet
    assert state.last_rank is None
    result = apply_event(state, event_)
    assert result.as_of == START
    assert result.last_rank is order_key(event_)[1]


@pytest.mark.parametrize(
    "event_",
    [buy("b1", SEC_A, 1, 1, -1), sell("s1", SEC_A, 1, 1, -1), split("x1", SEC_A, 2, 1, -1)],
    ids=["buy", "sell", "split"],
)
def test_no_event_precedes_initialization_even_with_empty_history(
    event_: AccountingEvent,
) -> None:
    state = held(10, a=1)
    with pytest.raises(OutOfOrderEventError):
        apply_event(state, event_)
    with pytest.raises(OutOfOrderEventError):
        apply_events(state, [buy("b0", SEC_B, 1, 1, 5), event_])  # atomic: nothing applied


# Dividends entitled at minute 10, so that payments at T are admissible.
_EARLY_A, _EARLY_B = dividend("DIV-A-0", SEC_A, 1, 10), dividend("DIV-B-0", SEC_B, 1, 10)

# Deferred cash acquisitions of unheld securities at minute 10, so settlements at T are
# admissible (with zero amounts).
_EARLY_F = acquisition("ACQ-F", SEC_F, 10, cash=1, deferred=True)
_EARLY_E = acquisition("ACQ-E", SEC_E, 10, cash=1, deferred=True)

_SAME_TIME = {
    EventRank.SPLIT: split("x1", SEC_A, 2, 1, T),
    EventRank.CORPORATE_ACTION: act("c1", spinoff("SPIN-A", SEC_A, SEC_D, 1, T)),
    EventRank.CONSIDERATION_SETTLEMENT: settle("k1", _EARLY_F, T),
    EventRank.DIVIDEND_ENTITLEMENT: entitle("d1", dividend("DIV-A-1", SEC_A, 1, T)),
    EventRank.DIVIDEND_PAYMENT: pay("p1", _EARLY_A, T),
    EventRank.SELL: sell("s1", SEC_A, 1, 1, T),
    EventRank.NET_DEBIT_SELL: sell("s2", SEC_A, 1, 1, T, 2),
    EventRank.BUY: buy("b1", SEC_B, 1, 1, T),
}


@pytest.mark.parametrize("first", list(EventRank), ids=lambda r: r.name)
@pytest.mark.parametrize("later", list(EventRank), ids=lambda r: r.name)
def test_incremental_same_timestamp_events_cannot_be_inserted_retroactively(
    first: EventRank, later: EventRank
) -> None:
    entitled = apply_events(
        held(100, a=10, b=10),
        [
            entitle("e1", _EARLY_A),
            entitle("e2", _EARLY_B),
            act("e3", _EARLY_F),
            act("e4", _EARLY_E),
        ],
    )
    state = apply_event(entitled, _SAME_TIME[first])
    follow_up = {
        EventRank.SPLIT: split("x9", SEC_C, 2, 1, T),  # another security: unambiguous
        EventRank.CORPORATE_ACTION: act("c9", acquisition("ACQ-X", SEC_X, T, cash=1)),
        EventRank.CONSIDERATION_SETTLEMENT: settle("k9", _EARLY_E, T),
        EventRank.DIVIDEND_ENTITLEMENT: entitle("d9", dividend("DIV-B-1", SEC_B, 1, T)),
        EventRank.DIVIDEND_PAYMENT: pay("p9", _EARLY_B, T),
        EventRank.SELL: sell("s9", SEC_B, 1, 1, T),
        EventRank.NET_DEBIT_SELL: sell("s8", SEC_B, 1, 1, T, 2),
        EventRank.BUY: buy("b9", SEC_C, 1, 1, T),
    }[later]
    if later < first:
        with pytest.raises(OutOfOrderEventError):
            apply_event(state, follow_up)
    else:  # same or later rank at the same timestamp: admissible
        assert apply_event(state, follow_up).last_rank is later


def test_incremental_supply_is_not_a_simultaneous_batch() -> None:
    # Fill by fill, a net-debit sell supplied first is checked against cash *so far*. The
    # complete batch gives the aggregate answer; once the debit sell has been rejected,
    # the cursor still admits the cash-raising sell and then the debit sell, in rank order.
    state = held(0, a=1, b=1)
    debit, credit = sell("s1", SEC_A, 1, 10, T, 15), sell("s2", SEC_B, 1, 20, T)
    with pytest.raises(InsufficientCashError):
        apply_event(state, debit)
    batch = apply_events(state, [debit, credit])
    assert apply_event(apply_event(state, credit), debit) == batch
    # Once a debit sell at T has been applied, a cash-raising sell at T is a retroactive
    # insertion, even though the batch of both would have been ordered the other way.
    funded = apply_event(held(10, a=1, b=1), debit)
    with pytest.raises(OutOfOrderEventError):
        apply_event(funded, credit)


# -- property: simultaneous-batch feasibility is the aggregate ------------------------

# Cash, prices and costs are of similar size, so net-debit sells, binding cash constraints
# and aggregate oversells all occur. Sells outnumber buys and are mostly small relative to
# holdings, so that many batches are feasible and the boundary is exercised.
_cash = (
    st.just(Decimal(0))
    | st.sampled_from([Decimal("0.50"), Decimal(5)])
    | st.decimals(min_value=Decimal(0), max_value=Decimal(20), places=2)
)
_money = st.sampled_from([Decimal("0.01"), Decimal("0.50"), Decimal(2)]) | st.decimals(
    min_value=Decimal("0.01"), max_value=Decimal(20), places=2
)


@st.composite
def simultaneous_batches(draw: st.DrawFn) -> tuple[PortfolioState, list[Build]]:
    """A state holding A, B and C, and a batch at ``T``: at most one split per security,
    plus trades whose explicit costs may exceed their gross proceeds."""
    holdings = {s: draw(st.integers(1, 40)) for s in SECURITIES}
    state = PortfolioState(draw(_cash), holdings, START)
    builds: list[Build] = []
    for security in draw(st.lists(st.sampled_from(SECURITIES), max_size=3, unique=True)):
        new, old = draw(st.sampled_from([(2, 1), (1, 2), (3, 2)]))
        builds.append(lambda i, s=security, n=new, o=old: split(i, s, n, o, T))
    for _ in range(draw(st.integers(1, 6))):
        security = draw(st.sampled_from(SECURITIES))
        side = draw(st.sampled_from([Side.SELL, Side.SELL, Side.BUY]))
        quantity = draw(st.integers(1, 12) | st.fractions(Fraction(1, 4), 12, max_denominator=4))
        price = draw(_money)
        cost = Fraction(0)
        match draw(st.sampled_from(["zero", "fee", "exceeds proceeds"])):
            case "fee":
                cost = Fraction(draw(_money))
            case "exceeds proceeds":  # a sell with this cost is a net-debit sell
                cost = Fraction(quantity) * Fraction(price) + Fraction(draw(_money))
            case _:
                pass
        builds.append(
            lambda i, s=security, d=side, q=quantity, p=price, c=cost: trade(i, s, d, q, p, T, c)
        )
    return state, builds


def aggregate_feasible(state: PortfolioState, events: Sequence[AccountingEvent]) -> bool:
    """Final cash ``>= 0`` and, per security, total sold ``<=`` the post-split holding."""
    after_split = dict(state.positions)
    for e in events:
        if isinstance(e, StockSplit):
            after_split[e.security_id] = after_split.get(e.security_id, Fraction(0)) * e.ratio
    trades = [e for e in events if isinstance(e, Trade)]
    sold = {
        s: sum(
            (t.quantity for t in trades if t.security_id == s and t.side is Side.SELL), Fraction(0)
        )
        for s in SECURITIES
    }
    cash = state.cash + sum((t.cash_flow for t in trades), Fraction(0))
    return cash >= 0 and all(sold[s] <= after_split.get(s, 0) for s in SECURITIES)


@given(batch=simultaneous_batches(), data=st.data())
def test_simultaneous_batch_feasibility_is_the_aggregate_whatever_the_ids(
    batch: tuple[PortfolioState, list[Build]], data: st.DataObject
) -> None:
    state, builds = batch
    names = [f"e{i:02d}" for i in range(len(builds))]
    reference = labelled(builds, names)
    relabelled = labelled(builds, data.draw(st.permutations(names), label="ids"))
    listed = data.draw(st.permutations(relabelled), label="listing")
    expected = aggregate_feasible(state, reference)
    first, second = outcome(state, reference), outcome(state, listed)
    event("feasible" if expected else "infeasible")
    debit_sells = [
        e for e in reference if isinstance(e, Trade) and e.rank is EventRank.NET_DEBIT_SELL
    ]
    debits = sum((e.cash_flow for e in debit_sells), Fraction(0))
    event(
        "feasible only thanks to same-timestamp proceeds"
        if expected and state.cash + debits < 0
        else "other"
    )
    event(
        "has net-debit sell"
        if any(e.rank is EventRank.NET_DEBIT_SELL for e in reference)
        else "no net-debit sell"
    )
    assert (first is not None) == expected
    assert first == second  # same feasibility and, if feasible, identical final state
