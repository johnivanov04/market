"""Corporate actions: D. spinoffs, E. terminal outcomes and claim resolution (synthetic)."""

from decimal import Decimal
from fractions import Fraction

import pytest

from equity_research.accounting import (
    ActionId,
    ActionStatus,
    ClaimResolution,
    ClaimResolutionError,
    DuplicateCorporateActionError,
    EventId,
    InvalidAccountingInputError,
    MissingMarkError,
    PortfolioState,
    RestrictedSecurityError,
    TerminatedSecurityError,
    UnknownCorporateActionError,
    UnresolvedTerminalOutcomeError,
    apply_event,
    apply_events,
    value_portfolio,
)
from support.synthetic_accounting import (
    SEC_A,
    SEC_B,
    SEC_C,
    SEC_D,
    START,
    acquisition,
    act,
    at,
    buy,
    dividend,
    entitle,
    mark,
    pay,
    resolve,
    sell,
    settle,
    spinoff,
    split,
    unresolved,
    worthless,
)

EFF, LATER, PAID = 60, 600, 6000


def holding(a: int | Fraction = 100, cash: int = 0, **more: int) -> PortfolioState:
    others = {s: q for s, q in ((SEC_B, more.get("b", 0)), (SEC_D, more.get("d", 0))) if q}
    return PortfolioState(cash, ({SEC_A: a} if a else {}) | others, START)


# -- D. spinoffs --------------------------------------------------------------------------


def test_spinoff_keeps_the_parent_and_adds_exact_child_shares() -> None:
    state = apply_event(
        holding(100, cash=9), act("ev", spinoff("S1", SEC_A, SEC_D, Fraction(1, 5), EFF))
    )
    assert dict(state.positions) == {SEC_A: 100, SEC_D: 20}
    assert state.cash == 9
    assert state.corporate_actions[ActionId("S1")].share_amount == 20


def test_fractional_child_shares_and_addition_to_an_existing_child_holding() -> None:
    state = apply_event(
        holding(7, d=2), act("ev", spinoff("S1", SEC_A, SEC_D, Fraction(1, 3), EFF))
    )
    assert state.quantity(SEC_D) == 2 + Fraction(7, 3)  # never rounded; no cash-in-lieu


@pytest.mark.parametrize(
    ("trade", "parent_after", "child"),
    [
        (sell("t", SEC_A, 100, 1, EFF), 0, 20),  # sold at the boundary: child kept
        (buy("t", SEC_A, 50, 1, EFF), 150, 20),  # bought at the boundary: no child for it
        (buy("t", SEC_A, 50, 1, EFF - 1), 150, 30),  # bought before: participates
    ],
    ids=["sell-at", "buy-at", "buy-before"],
)
def test_spinoff_entitlement_is_captured_before_same_timestamp_trades(
    trade: object, parent_after: int, child: int
) -> None:
    spin = act("ev", spinoff("S1", SEC_A, SEC_D, Fraction(1, 5), EFF))
    for batch in ([trade, spin], [spin, trade]):
        state = apply_events(holding(100, cash=100), batch)  # type: ignore[list-item]
        assert (state.quantity(SEC_A), state.quantity(SEC_D)) == (parent_after, child)


def test_missing_child_mark_fails_valuation_and_no_price_is_manufactured() -> None:
    state = apply_event(holding(100), act("ev", spinoff("S1", SEC_A, SEC_D, Fraction(1, 5), EFF)))
    with pytest.raises(MissingMarkError, match="SEC-D"):
        value_portfolio(state, [mark(SEC_A, 50, EFF)], at(EFF))


def test_duplicate_distribution_and_invalid_spinoffs_rejected() -> None:
    spin = spinoff("S1", SEC_A, SEC_D, 1, EFF)
    state = apply_event(holding(100), act("ev", spin))
    with pytest.raises(DuplicateCorporateActionError):
        apply_event(state, act("ev2", spin))
    with pytest.raises(InvalidAccountingInputError, match="distinct"):
        spinoff("S2", SEC_A, SEC_A, 1, EFF)
    for ratio in (0, Decimal("-1"), 0.2):
        with pytest.raises(InvalidAccountingInputError):
            spinoff("S2", SEC_A, SEC_D, ratio, EFF)  # type: ignore[arg-type]


# -- E. terminal outcomes -------------------------------------------------------------------


def test_confirmed_worthlessness_removes_the_holding_without_consideration() -> None:
    div = dividend("DIV-A-1", SEC_A, 1, EFF - 10)
    state = apply_events(
        holding(100, cash=5, b=1), [entitle("d", div), act("ev", worthless("W1", SEC_A, EFF))]
    )
    assert dict(state.positions) == {SEC_B: 1}
    assert state.cash == 5
    assert state.receivables_total == 100  # an earned dividend survives
    assert value_portfolio(state, [mark(SEC_B, 3, EFF)], at(EFF)).nav == 5 + 3 + 100
    with pytest.raises(TerminatedSecurityError):
        apply_event(state, buy("b1", SEC_A, 1, 1, EFF + 1))
    assert apply_event(state, pay("p", div, PAID)).cash == 105  # payment still arrives


def test_zero_recovery_needs_an_explicit_economic_event() -> None:
    # Missing prices, a delisting or a suspension are not accounting events: the shares
    # stay owned and valuation needs a mark, never a zero price.
    state = holding(100)
    with pytest.raises(MissingMarkError, match="SEC-A"):
        value_portfolio(state, [], at(EFF))
    with pytest.raises(InvalidAccountingInputError):
        mark(SEC_A, 0, EFF)
    assert state.quantity(SEC_A) == 100
    assert state.terminated_securities == frozenset()


def test_unresolved_held_claim_blocks_complete_valuation_even_with_a_mark() -> None:
    state = apply_event(holding(100, cash=5, b=2), act("ev", unresolved("U1", SEC_A, EFF)))
    assert state.quantity(SEC_A) == 100  # the claim is preserved, never discarded
    assert state.restricted_securities == {SEC_A: ActionId("U1")}
    with pytest.raises(UnresolvedTerminalOutcomeError) as failure:
        value_portfolio(state, [mark(SEC_A, 7, EFF), mark(SEC_B, 3, EFF)], at(EFF))
    assert (failure.value.security_id, failure.value.action_id) == (SEC_A, ActionId("U1"))


@pytest.mark.parametrize(
    "event",
    [
        buy("t", SEC_A, 1, 1, EFF + 1),
        sell("t", SEC_A, 1, 1, EFF + 1),
        split("t", SEC_A, 2, 1, EFF + 1),
        entitle("t", dividend("DIV-A-9", SEC_A, 1, EFF + 1)),
        act("t", spinoff("S9", SEC_A, SEC_D, 1, EFF + 1)),
        act("t", acquisition("M9", SEC_A, EFF + 1, cash=1)),  # must go through resolution
        act("t", acquisition("M9", SEC_C, EFF + 1, successor=SEC_A, shares=1)),
        act("t", unresolved("U9", SEC_A, EFF + 1)),
    ],
    ids=["buy", "sell", "split", "dividend", "spinoff", "acquire", "deliver-into", "reclaim"],
)
def test_frozen_holding_cannot_be_traded_or_transformed(event: object) -> None:
    state = apply_event(holding(100, cash=100), act("ev", unresolved("U1", SEC_A, EFF)))
    with pytest.raises(RestrictedSecurityError):
        apply_event(state, event)  # type: ignore[arg-type]


def test_unresolved_outcome_without_ownership_creates_no_asset_or_loss() -> None:
    state = apply_event(holding(0, cash=10), act("ev", unresolved("U1", SEC_A, EFF)))
    record = state.corporate_actions[ActionId("U1")]
    assert (record.eligible_quantity, record.status) == (0, ActionStatus.UNRESOLVED)
    assert value_portfolio(state, [], at(EFF)).nav == 10  # nothing held, nothing blocked
    with pytest.raises(RestrictedSecurityError):
        apply_event(state, buy("b", SEC_A, 1, 1, EFF + 1))


def test_unresolved_claim_resolved_later_by_cash_consideration() -> None:
    div = dividend("DIV-A-1", SEC_A, 1, EFF - 10)
    claimed = apply_events(
        holding(100, b=1), [entitle("d", div), act("ev", unresolved("U1", SEC_A, EFF))]
    )
    outcome = acquisition("M1", SEC_A, LATER, cash=Decimal("3.10"), deferred=True)
    resolved = apply_event(claimed, resolve("r1", "U1", outcome))
    assert dict(resolved.positions) == {SEC_B: 1}  # the claim is not also an asset
    claim = resolved.corporate_actions[ActionId("U1")]
    result = resolved.corporate_actions[ActionId("M1")]
    assert (claim.status, claim.resolved_by) == (ActionStatus.RESOLVED, ActionId("M1"))
    assert (result.eligible_quantity, result.resolves, result.outstanding) == (
        100,
        ActionId("U1"),
        310,
    )
    assert resolved.receivables_total == 100  # the earlier dividend survives
    assert value_portfolio(resolved, [mark(SEC_B, 1, LATER)], at(LATER)).nav == 1 + 310 + 100
    assert apply_event(resolved, settle("s", outcome, PAID)).cash == 310


def test_unresolved_claim_resolved_by_stock_or_by_confirmed_worthlessness() -> None:
    claimed = apply_event(holding(100), act("ev", unresolved("U1", SEC_A, EFF)))
    by_stock = apply_event(
        claimed,
        resolve(
            "r1", "U1", acquisition("M1", SEC_A, LATER, successor=SEC_B, shares=Fraction(1, 4))
        ),
    )
    assert dict(by_stock.positions) == {SEC_B: 25}
    by_nothing = apply_event(claimed, resolve("r1", "U1", worthless("W1", SEC_A, LATER)))
    assert dict(by_nothing.positions) == {}
    assert by_nothing.corporate_actions[ActionId("U1")].status is ActionStatus.RESOLVED


def test_invalid_and_duplicate_resolutions_rejected() -> None:
    claimed = apply_event(holding(100, b=5), act("ev", unresolved("U1", SEC_A, EFF)))
    snapshot = apply_event(holding(100, b=5), act("ev", unresolved("U1", SEC_A, EFF)))
    with pytest.raises(UnknownCorporateActionError):
        apply_event(claimed, resolve("r", "U9", worthless("W1", SEC_A, LATER)))
    with pytest.raises(ClaimResolutionError, match="not the claimed"):
        apply_event(claimed, resolve("r", "U1", worthless("W1", SEC_B, LATER)))
    with pytest.raises(ClaimResolutionError, match="rebuilding"):
        # Late evidence of an earlier outcome is not a later resolution.
        apply_event(
            apply_event(holding(100), act("ev", unresolved("U1", SEC_A, EFF + 5))),
            resolve("r", "U1", worthless("W1", SEC_A, EFF + 5)),
        )
    resolved = apply_event(claimed, resolve("r", "U1", worthless("W1", SEC_A, LATER)))
    with pytest.raises(DuplicateCorporateActionError):
        apply_event(resolved, resolve("r2", "U1", worthless("W2", SEC_A, LATER + 1)))
    ended = apply_event(holding(100), act("ev", worthless("W0", SEC_A, EFF)))
    with pytest.raises(ClaimResolutionError, match="not an unresolved"):
        apply_event(ended, resolve("r", "W0", worthless("W1", SEC_A, LATER)))
    with pytest.raises(InvalidAccountingInputError):
        ClaimResolution(EventId("r"), ActionId("U1"), unresolved("U2", SEC_A, LATER))  # type: ignore[arg-type]
    assert claimed == snapshot
