"""1C.3C hardening: claims, historical lifecycle consistency, sequential actions, ordering
regressions and valuation boundaries (synthetic only)."""

from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    AccountingEvent,
    ActionId,
    ActionRecord,
    ActionStatus,
    DividendRecord,
    DuplicateCorporateActionError,
    EventId,
    EventRank,
    InsufficientCashError,
    InvalidAccountingInputError,
    MissingMarkError,
    PortfolioState,
    RestrictedSecurityError,
    StaleMarkError,
    TerminatedSecurityError,
    UnresolvedTerminalOutcomeError,
    apply_event,
    apply_events,
    value_portfolio,
)
from equity_research.security import SecurityId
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
    entitle,
    mark,
    pay,
    resolve,
    settle,
    spinoff,
    split,
    unique_outcome,
    unresolved,
    worthless,
)

T, LATER, PAID = 60, 600, 6000


# -- zero-quantity restriction vs. material unresolved claim --------------------------------


def test_zero_quantity_unresolved_outcome_is_a_restriction_not_a_claim() -> None:
    div = dividend("DIV-B-1", SEC_B, 1, T - 10)
    state = apply_events(
        PortfolioState(100, {SEC_B: 5}, START),
        [entitle("d", div), act("u", unresolved("U1", SEC_A, T))],
    )
    valuation = value_portfolio(state, [mark(SEC_B, 4, T)], at(T))  # no mark for A needed
    assert (valuation.cash, valuation.holdings_value, valuation.receivables_value) == (100, 20, 5)
    assert state.unresolved_claims == ()
    assert state.restricted_securities == {SEC_A: ActionId("U1")}
    with pytest.raises(RestrictedSecurityError):
        apply_event(state, buy("b", SEC_A, 1, 1, T + 1))
    traded = apply_event(state, buy("b", SEC_B, 1, 1, T + 1))  # unrelated trading continues
    resolved = apply_event(
        traded,
        resolve("r", "U1", acquisition("M1", SEC_A, LATER, cash=9, successor=SEC_C, shares=2)),
    )
    assert (resolved.cash, resolved.quantity(SEC_C)) == (traded.cash, 0)  # nothing created
    assert resolved.corporate_actions[ActionId("U1")].status is ActionStatus.RESOLVED
    assert SEC_A in resolved.terminated_securities


def test_positive_claim_blocks_nav_despite_marks_and_unrelated_cash_events() -> None:
    div = dividend("DIV-B-1", SEC_B, 1, T - 10)
    deal = acquisition("M9", SEC_C, T - 5, cash=2, deferred=True)
    state = apply_events(
        PortfolioState(0, {SEC_A: 10, SEC_B: 5, SEC_C: 3}, START),
        [entitle("d", div), act("m", deal), act("u", unresolved("U1", SEC_A, T))],
    )
    paid = apply_events(state, [pay("p", div, LATER), settle("s", deal, LATER)])
    for current, when in ((state, T), (paid, LATER)):
        with pytest.raises(UnresolvedTerminalOutcomeError):
            value_portfolio(current, [mark(SEC_A, 1, when), mark(SEC_B, 1, when)], at(when))
    resolved = apply_event(paid, resolve("r", "U1", worthless("W1", SEC_A, PAID)))
    assert value_portfolio(resolved, [mark(SEC_B, 1, PAID)], at(PAID)).nav == 11 + 5  # cash + B
    with pytest.raises(DuplicateCorporateActionError):
        apply_event(resolved, resolve("r2", "U1", worthless("W2", SEC_A, PAID + 1)))


def test_one_resolution_does_not_unblock_another_open_claim() -> None:
    state = apply_events(
        PortfolioState(0, {SEC_A: 10, SEC_B: 5}, START),
        [act("u1", unresolved("U1", SEC_A, T)), act("u2", unresolved("U2", SEC_B, T))],
    )
    one = apply_event(state, resolve("r1", "U1", acquisition("M1", SEC_A, LATER, cash=1)))
    with pytest.raises(UnresolvedTerminalOutcomeError) as failure:
        value_portfolio(one, [mark(SEC_B, 2, LATER)], at(LATER))
    assert failure.value.action_id == ActionId("U2")
    both = apply_event(one, resolve("r2", "U2", worthless("W2", SEC_B, LATER + 1)))
    assert value_portfolio(both, [], at(LATER + 1)).nav == 10


# -- partially known or unsupported consideration -----------------------------------------


def test_established_consideration_cannot_be_counted_twice_or_extended_later() -> None:
    cash_leg = acquisition("M1", SEC_A, T, cash=5)
    state = apply_event(PortfolioState(0, {SEC_A: 10}, START), act("m", cash_leg))
    # A "later" stock leg cannot be bolted onto an extinguished target ...
    with pytest.raises(TerminatedSecurityError):
        apply_event(state, act("m2", acquisition("M2", SEC_A, LATER, successor=SEC_B, shares=1)))
    # ... nor can boundary cash be "settled" again.
    with pytest.raises(InvalidAccountingInputError, match="no deferred cash"):
        settle("s", cash_leg, LATER)
    # An unresolved outcome creates no speculative receivable.
    claim = apply_event(PortfolioState(0, {SEC_A: 10}, START), act("u", unresolved("U1", SEC_A, T)))
    assert (claim.consideration_receivables, claim.cash) == ((), 0)


# -- historical lifecycle consistency (direct construction) ---------------------------------


def _state(
    *records: ActionRecord,
    divs: tuple[DividendRecord, ...] = (),
    positions: dict[SecurityId, int] | None = None,
) -> PortfolioState:
    ids = {r.applied_by for r in records} | {d.entitled_by for d in divs}
    return PortfolioState(
        0,
        positions or {},
        at(10_000),
        EventRank.BUY,
        frozenset(ids),
        dividends={d.dividend_id: d for d in divs},
        corporate_actions={r.action_id: r for r in records},
    )


def _r(action: object, quantity: int, event: str, **links: ActionId) -> ActionRecord:
    return ActionRecord(action, quantity, EventId(event), **links)  # type: ignore[arg-type]


def _d(dividend_id: str, security: SecurityId, minute: int, event: str) -> DividendRecord:
    return DividendRecord(dividend(dividend_id, security, 1, minute), 0, EventId(event))


GONE = worthless("W1", SEC_A, 100)
FROZEN = unresolved("U1", SEC_A, 100)
OUTCOME = worthless("W2", SEC_A, 300)


@pytest.mark.parametrize(
    "make",
    [
        lambda: _state(_r(GONE, 1, "e1"), _r(spinoff("S1", SEC_A, SEC_D, 1, 200), 0, "e2")),
        lambda: _state(_r(GONE, 1, "e1"), divs=(_d("DIV-1", SEC_A, 200, "e2"),)),
        lambda: _state(
            _r(GONE, 1, "e1"), _r(acquisition("M1", SEC_C, 200, successor=SEC_A, shares=1), 0, "e2")
        ),
        lambda: _state(_r(FROZEN, 0, "e1"), _r(spinoff("S1", SEC_A, SEC_D, 1, 200), 0, "e2")),
        lambda: _state(_r(FROZEN, 0, "e1"), divs=(_d("DIV-1", SEC_A, 200, "e2"),)),
        lambda: _state(
            _r(FROZEN, 0, "e1", resolved_by=ActionId("W2")),
            _r(OUTCOME, 0, "e3", resolves=ActionId("U1")),
            _r(spinoff("S1", SEC_A, SEC_D, 1, 200), 0, "e2"),  # before the resolution
        ),
        lambda: _state(
            _r(acquisition("M1", SEC_A, 100, cash=1), 0, "e1"),
            _r(acquisition("M2", SEC_B, 100, successor=SEC_A, shares=1), 0, "e2"),
        ),
        lambda: _state(
            _r(spinoff("S1", SEC_A, SEC_D, 1, 100), 0, "e1"), divs=(_d("DIV-1", SEC_D, 100, "e2"),)
        ),
    ],
    ids=[
        "spinoff-after-extinguishment",
        "dividend-after-extinguishment",
        "delivery-into-extinguished",
        "spinoff-while-frozen",
        "dividend-while-frozen",
        "action-before-resolution",
        "historical-action-overlap",
        "historical-entitlement-overlap",
    ],
)
def test_contradictory_historical_lifecycles_are_rejected(make: object) -> None:
    # Defect fixed in this pass: these were accepted once as_of had moved past them.
    with pytest.raises(InvalidAccountingInputError):
        make()  # type: ignore[operator]


def test_consistent_historical_lifecycles_are_accepted() -> None:
    deal = acquisition("M1", SEC_A, 100, cash=1, deferred=True)
    settled = ActionRecord(
        deal,
        4,
        EventId("e1"),
        settled_by=EventId("s1"),
        settled_at=at(500),
        settlement_provenance=deal.provenance,
    )
    paid_late = DividendRecord(
        dividend("DIV-1", SEC_A, 1, 50), 4, EventId("d1"), EventId("p1"), at(700), deal.provenance
    )
    state = PortfolioState(
        0,
        {},
        at(10_000),
        EventRank.BUY,
        frozenset({EventId(i) for i in ("e1", "s1", "d1", "p1", "e2", "e3", "e4")}),
        dividends={paid_late.dividend_id: paid_late},
        corporate_actions={
            r.action_id: r
            for r in (
                settled,  # settled after extinguishment: allowed
                _r(unresolved("U1", SEC_B, 100), 0, "e2", resolved_by=ActionId("W2")),
                _r(worthless("W2", SEC_B, 300), 0, "e3", resolves=ActionId("U1")),
                _r(spinoff("S1", SEC_C, SEC_E, 1, 200), 0, "e4"),  # unrelated to every window
            )
        },
    )
    assert state.terminated_securities == {SEC_A, SEC_B}


# -- sequential corporate actions -------------------------------------------------------------


def test_sequential_acquisition_split_spinoff_and_acquisition() -> None:
    div = dividend("DIV-A-1", SEC_A, Decimal("0.10"), T - 10)
    deferred_leg = acquisition(
        "M2", SEC_B, T + 30, cash=3, deferred=True, successor=SEC_D, shares=Fraction(1, 3)
    )
    events: list[AccountingEvent] = [
        entitle("d", div),
        act("t1", acquisition("M1", SEC_A, T, successor=SEC_B, shares=Fraction(3, 2))),  # A -> B
        split("t2", SEC_B, 2, 1, T + 10),  # B splits
        act("t3", spinoff("S1", SEC_B, SEC_C, Fraction(1, 6), T + 20)),  # B distributes C
        act("t4", deferred_leg),  # B -> D, with deferred cash
    ]
    state = apply_events(PortfolioState(0, {SEC_A: 100, SEC_B: 10}, START), events)
    b_held = (10 + 150) * 2  # 320 B shares when acquired
    assert dict(state.positions) == {SEC_C: Fraction(320, 6), SEC_D: Fraction(320, 3)}
    assert state.consideration_receivables_total == 3 * b_held
    assert state.receivables_total == 10  # the earlier A dividend survives
    assert state.terminated_securities == {SEC_A, SEC_B}
    for gone in (SEC_A, SEC_B):
        with pytest.raises(TerminatedSecurityError):
            apply_event(state, buy("x", gone, 1, 1, T + 40))
    paid = apply_events(state, [pay("p", div, PAID), settle("s", deferred_leg, PAID)])
    assert paid.cash == 10 + 960
    assert paid.receivables_total == paid.consideration_receivables_total == 0


@pytest.mark.parametrize(
    ("prepare", "attempt", "error"),
    [
        (
            act("p", worthless("W1", SEC_B, T)),
            act("x", acquisition("M1", SEC_A, T + 1, successor=SEC_B, shares=1)),
            TerminatedSecurityError,
        ),
        (
            act("p", unresolved("U1", SEC_B, T)),
            act("x", acquisition("M1", SEC_A, T + 1, successor=SEC_B, shares=1)),
            RestrictedSecurityError,
        ),
        (
            act("p", worthless("W1", SEC_D, T)),
            act("x", spinoff("S1", SEC_A, SEC_D, 1, T + 1)),
            TerminatedSecurityError,
        ),
        (
            act("p", unresolved("U1", SEC_D, T)),
            act("x", spinoff("S1", SEC_A, SEC_D, 1, T + 1)),
            RestrictedSecurityError,
        ),
    ],
    ids=["into-extinguished", "into-frozen", "child-extinguished", "child-frozen"],
)
def test_transformations_into_inactive_securities_fail_atomically(
    prepare: AccountingEvent, attempt: AccountingEvent, error: type[Exception]
) -> None:
    state = apply_event(PortfolioState(0, {SEC_A: 10, SEC_B: 1}, START), prepare)
    with pytest.raises(error):
        apply_events(state, [attempt, buy("b", SEC_C, 1, 1, T + 1)])
    assert state.quantity(SEC_A) == 10


@pytest.mark.parametrize(
    "blocker",
    [worthless("W9", SEC_B, T), unresolved("U9", SEC_B, T)],
    ids=["extinguished", "frozen"],
)
def test_resolution_into_an_inactive_successor_fails(blocker: object) -> None:
    state = apply_events(
        PortfolioState(0, {SEC_A: 10}, START),
        [act("u", unresolved("U1", SEC_A, T - 1)), act("p", blocker)],  # type: ignore[arg-type]
    )
    with pytest.raises((TerminatedSecurityError, RestrictedSecurityError)):
        apply_event(
            state, resolve("r", "U1", acquisition("M1", SEC_A, LATER, successor=SEC_B, shares=1))
        )
    assert state.corporate_actions[ActionId("U1")].status is ActionStatus.UNRESOLVED


def test_existing_successor_holding_is_increased_not_replaced() -> None:
    state = apply_event(
        PortfolioState(0, {SEC_A: 4, SEC_B: 7}, START),
        act("m", acquisition("M1", SEC_A, T, successor=SEC_B, shares=Fraction(1, 2))),
    )
    assert dict(state.positions) == {SEC_B: 9}


# -- same-timestamp regressions -----------------------------------------------------------------


def test_earned_dividend_paid_at_the_instant_its_security_is_extinguished() -> None:
    div = dividend("DIV-A-1", SEC_A, 1, T - 10)
    owed = apply_event(PortfolioState(0, {SEC_A: 10}, START), entitle("d", div))
    builds: list[Build] = [
        lambda i: act(i, worthless("W1", SEC_A, T)),
        lambda i: pay(i, div, T),
        lambda i: buy(i, SEC_B, 1, 10, T),  # funded by the dividend payment
    ]
    result = unique_outcome(owed, builds)
    assert result is not None
    assert (result.cash, dict(result.positions)) == (0, {SEC_B: 1})


def test_payments_and_settlements_fund_same_time_purchases_but_receivables_do_not() -> None:
    div = dividend("DIV-B-1", SEC_B, 1, T - 20)
    deal = acquisition("M1", SEC_A, T - 10, cash=2, deferred=True)
    owed = apply_events(
        PortfolioState(0, {SEC_A: 10, SEC_B: 5}, START), [entitle("d", div), act("m", deal)]
    )
    funded: list[Build] = [
        lambda i: pay(i, div, T),
        lambda i: settle(i, deal, T),
        lambda i: buy(i, SEC_C, 1, 25, T),
    ]
    result = unique_outcome(owed, funded)
    assert result is not None
    assert result.cash == 0
    with pytest.raises(InsufficientCashError):  # receivables alone fund nothing
        apply_event(owed, buy("b", SEC_C, 1, 1, T))


def test_multiple_entitlements_of_one_security_at_one_time_remain_valid() -> None:
    state = apply_events(
        PortfolioState(0, {SEC_B: 10}, START),
        [
            entitle("d1", dividend("DIV-B-1", SEC_B, 1, T)),
            entitle("d2", dividend("DIV-B-2", SEC_B, 2, T)),
            act("m", acquisition("M1", SEC_A, T, cash=1)),
        ],
    )
    assert state.receivables_total == 30


# -- valuation and time boundaries ------------------------------------------------------------


def test_later_events_never_repair_or_alter_an_earlier_state() -> None:
    deal = acquisition("M1", SEC_A, LATER, cash=4, deferred=True, successor=SEC_B, shares=1)
    claimed = apply_event(
        PortfolioState(0, {SEC_A: 10}, START), act("u", unresolved("U1", SEC_A, T))
    )
    snapshot = apply_event(
        PortfolioState(0, {SEC_A: 10}, START), act("u", unresolved("U1", SEC_A, T))
    )
    resolved = apply_event(claimed, resolve("r", "U1", deal))
    settled = apply_event(resolved, settle("s", deal, PAID))
    assert claimed == snapshot  # immutable
    with pytest.raises(UnresolvedTerminalOutcomeError):
        value_portfolio(claimed, [mark(SEC_A, 1, LATER)], at(LATER))  # still no NAV then
    with pytest.raises(InvalidAccountingInputError, match="before the state"):
        value_portfolio(settled, [mark(SEC_B, 1, LATER)], at(LATER))
    owed = value_portfolio(resolved, [mark(SEC_B, 3, LATER)], at(LATER))
    paid = value_portfolio(settled, [mark(SEC_B, 3, PAID)], at(PAID))
    assert owed.nav == paid.nav == 30 + 40  # consideration in NAV until paid, then cash


def test_stock_consideration_needs_contemporaneous_successor_marks() -> None:
    state = apply_event(
        PortfolioState(0, {SEC_A: 10}, START),
        act("m", acquisition("M1", SEC_A, T, successor=SEC_E, shares=1)),
    )
    with pytest.raises(StaleMarkError):
        value_portfolio(state, [mark(SEC_E, 1, T)], at(T + 1))  # stale
    with pytest.raises(MissingMarkError):
        value_portfolio(state, [], at(T))
