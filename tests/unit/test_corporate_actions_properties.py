"""G. Hypothesis properties of corporate-action accounting on synthetic events.

Holdings are generated positive so that transformations are informative; zero eligibility
and infeasible inputs occur deliberately and are labelled.
"""

from decimal import Decimal
from fractions import Fraction

from hypothesis import event, given
from hypothesis import strategies as st

from equity_research.accounting import (
    AccountingError,
    AccountingEvent,
    Acquisition,
    ActionStatus,
    CashTiming,
    CorporateAction,
    PortfolioState,
    Side,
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
    SEC_F,
    START,
    Build,
    acquisition,
    act,
    at,
    dividend,
    dividend_rates,
    economic_view,
    entitle,
    mark,
    outcome,
    prices,
    quantities,
    resolve,
    settle,
    spinoff,
    split,
    split_ratios,
    trade,
    unresolved,
    worthless,
)

EFF, PAID = 60, 6000
ratios = st.fractions(min_value=Fraction(1, 20), max_value=Fraction(5), max_denominator=20)
cash_amounts = st.decimals(min_value=Decimal(0), max_value=Decimal(100_000), places=2)
unit_fractions = st.fractions(
    min_value=Fraction(1, 100), max_value=Fraction(99, 100), max_denominator=100
)


@st.composite
def acquisitions(draw: st.DrawFn, minute: int = EFF) -> Acquisition:
    """Cash, stock or mixed acquisitions of SEC_A into SEC_B; cash at the boundary or
    deferred."""
    kind = draw(st.sampled_from(["cash", "stock", "mixed"]))
    cash = draw(prices) if kind != "stock" else 0
    shares = draw(ratios) if kind != "cash" else 0
    event(f"{kind} acquisition")
    return acquisition(
        "M1",
        SEC_A,
        minute,
        cash=cash,
        deferred=bool(cash) and draw(st.booleans()),
        successor=SEC_B if shares else None,
        shares=shares,
    )


@given(quantity=quantities, prior=st.sampled_from([0, 7]), cash=cash_amounts, deal=acquisitions())
def test_acquisition_consideration_is_exact(
    quantity: Fraction, prior: int, cash: Decimal, deal: Acquisition
) -> None:
    start = PortfolioState(cash, {SEC_A: quantity} | ({SEC_B: prior} if prior else {}), START)
    after = apply_event(start, act("ev", deal))
    terms = deal.consideration
    owed = Fraction(quantity) * terms.cash_per_share
    deferred = after.corporate_actions[deal.action_id].has_deferred_cash
    assert after.cash - start.cash == (0 if deferred else owed)
    assert after.consideration_receivables_total == (owed if deferred else 0)
    assert after.quantity(SEC_B) == prior + Fraction(quantity) * terms.shares_per_share
    assert after.quantity(SEC_A) == 0


@given(quantity=quantities, cash=cash_amounts, deal=acquisitions(), successor_price=prices)
def test_exchange_is_value_neutral_under_equivalent_marks(
    quantity: Fraction, cash: Decimal, deal: Acquisition, successor_price: Decimal
) -> None:
    # Equivalent (theoretical) marks: old price = cash per share + ratio x successor price.
    terms = deal.consideration
    old_price = terms.cash_per_share + terms.shares_per_share * Fraction(successor_price)
    start = PortfolioState(cash, {SEC_A: quantity}, START)
    after = apply_event(start, act("ev", deal))
    before = value_portfolio(start, [mark(SEC_A, old_price, EFF - 1)], at(EFF - 1))
    marks = [mark(SEC_B, successor_price, EFF)] if terms.successor_id else []
    valued = value_portfolio(after, marks, at(EFF))
    assert valued.nav == before.nav
    assert valued.nav == valued.cash + valued.holdings_value + valued.consideration_value


@given(quantity=quantities, ratio=ratios, parent_price=prices, fraction=unit_fractions)
def test_spinoff_is_value_neutral_under_equivalent_marks(
    quantity: Fraction, ratio: Fraction, parent_price: Decimal, fraction: Fraction
) -> None:
    # The child carries a share ``fraction`` of the parent's pre-spinoff value.
    child_price = Fraction(parent_price) * fraction / ratio
    ex_parent_price = Fraction(parent_price) * (1 - fraction)
    start = PortfolioState(0, {SEC_A: quantity}, START)
    after = apply_event(start, act("ev", spinoff("S1", SEC_A, SEC_D, ratio, EFF)))
    before = value_portfolio(start, [mark(SEC_A, parent_price, EFF - 1)], at(EFF - 1)).nav
    marks = [mark(SEC_A, ex_parent_price, EFF), mark(SEC_D, child_price, EFF)]
    assert value_portfolio(after, marks, at(EFF)).nav == before
    assert after.quantity(SEC_A) == quantity


@given(quantity=quantities, cash=cash_amounts, per_share=prices, held_price=prices)
def test_consideration_settlement_preserves_nav(
    quantity: Fraction, cash: Decimal, per_share: Decimal, held_price: Decimal
) -> None:
    deal = acquisition("M1", SEC_A, EFF, cash=per_share, deferred=True)
    owed = apply_event(PortfolioState(cash, {SEC_A: quantity, SEC_C: 3}, START), act("ev", deal))
    paid = apply_event(owed, settle("set", deal, PAID))
    marks = [mark(SEC_C, held_price, PAID)]
    before, after = value_portfolio(owed, marks, at(PAID)), value_portfolio(paid, marks, at(PAID))
    assert after.nav == before.nav
    assert paid.cash - owed.cash == Fraction(quantity) * Fraction(per_share)
    assert (before.consideration_value, after.consideration_value) == (paid.cash - owed.cash, 0)


# -- sequences ----------------------------------------------------------------------------

POOL = (SEC_A, SEC_B, SEC_C, SEC_D, SEC_E, SEC_F)


@st.composite
def transformations(draw: st.DrawFn) -> list[AccountingEvent]:
    """Mandatory transformations, resolutions and settlements at increasing times."""
    events: list[AccountingEvent] = []
    deferred: list[Acquisition] = []
    claims: list[tuple[str, SecurityId]] = []
    for index in range(draw(st.integers(1, 12))):
        minute, name, action_id = 100 + index, f"e{index:02d}", f"A{index:02d}"
        source, other = draw(st.permutations(POOL))[:2]
        kinds = ["acquire", "spinoff", "worthless", "unresolved", "split"]
        kinds += ["settle"] * bool(deferred) + ["resolve"] * (3 * bool(claims))
        match draw(st.sampled_from(kinds)):
            case "acquire":
                deal = acquisition(
                    action_id,
                    source,
                    minute,
                    cash=draw(st.sampled_from([0, 3])),
                    deferred=draw(st.booleans()),
                    successor=other,
                    shares=draw(ratios),
                )
                if deal.consideration.cash_timing is CashTiming.DEFERRED:
                    deferred.append(deal)
                events.append(act(name, deal))
            case "spinoff":
                events.append(act(name, spinoff(action_id, source, other, draw(ratios), minute)))
            case "worthless":
                events.append(act(name, worthless(action_id, source, minute)))
            case "unresolved":
                claims.append((action_id, source))
                events.append(act(name, unresolved(action_id, source, minute)))
            case "split":
                new, old = draw(split_ratios)
                events.append(split(name, source, new, old, minute))
            case "settle":
                events.append(settle(name, deferred.pop(0), minute))
            case _:
                claim, security = claims.pop(0)
                end = (
                    worthless(action_id, security, minute)
                    if draw(st.booleans())
                    else acquisition(action_id, security, minute, cash=2, deferred=True)
                )
                events.append(resolve(name, claim, end))
    return events


def apply_feasible(
    state: PortfolioState, events: list[AccountingEvent]
) -> tuple[PortfolioState, int]:
    rejected = 0
    for item in events:
        try:
            state = apply_event(state, item)
        except AccountingError:
            rejected += 1
    return state, rejected


holdings = st.fixed_dictionaries(dict.fromkeys(POOL, quantities))


@given(held=holdings, rate=dividend_rates, events=transformations(), data=st.data())
def test_transformations_preserve_earned_dividends_balances_and_determinism(
    held: dict[SecurityId, Fraction],
    rate: Decimal,
    events: list[AccountingEvent],
    data: st.DataObject,
) -> None:
    earned = apply_events(
        PortfolioState(0, held, START),
        [entitle(f"d{i}", dividend(f"DIV-{i}", s, rate, 10)) for i, s in enumerate(POOL)],
    )
    final, rejected = apply_feasible(earned, events)
    event("some rejected" if rejected else "all applied")
    statuses = {r.status for r in final.corporate_actions.values()}
    event("has unresolved claim" if ActionStatus.UNRESOLVED in statuses else "no open claim")
    event("has resolved claim" if ActionStatus.RESOLVED in statuses else "no resolved claim")
    event("extinguished something" if final.terminated_securities else "nothing extinguished")
    assert final.dividends == earned.dividends  # transformations never touch earned dividends
    assert final.cash >= 0
    assert all(q > 0 for q in final.positions.values())
    assert not (final.terminated_securities & set(final.positions))
    assert apply_feasible(earned, list(events))[0] == final
    applied = [e for e in events if e.event_id in final.applied_event_ids]
    assert apply_events(earned, data.draw(st.permutations(applied))) == final


# -- complete simultaneous batches --------------------------------------------------------

T = 600


@st.composite
def corporate_batches(draw: st.DrawFn) -> tuple[PortfolioState, list[Build]]:
    """Holdings and a batch at ``T``: up to three corporate actions on random (possibly
    overlapping) securities, maybe a split, and trades. Overlaps must fail closed."""
    state = PortfolioState(
        draw(st.sampled_from([Decimal(0), Decimal(5)])),
        {s: draw(st.integers(1, 20)) for s in POOL},
        START,
    )
    builds: list[Build] = []
    for index in range(draw(st.integers(1, 3))):
        source, other = draw(st.permutations(POOL))[:2]
        kind = draw(st.sampled_from(["acquire", "spinoff", "worthless", "unresolved"]))
        action: CorporateAction
        match kind:
            case "acquire":
                action = acquisition(
                    f"A{index}",
                    source,
                    T,
                    cash=draw(st.sampled_from([0, 2])),
                    successor=other,
                    shares=draw(ratios),
                )
            case "spinoff":
                action = spinoff(f"A{index}", source, other, draw(ratios), T)
            case "worthless":
                action = worthless(f"A{index}", source, T)
            case _:
                action = unresolved(f"A{index}", source, T)
        builds.append(lambda i, a=action: act(i, a))
    if draw(st.booleans()):
        target = draw(st.sampled_from(POOL))
        builds.append(lambda i, s=target: split(i, s, 2, 1, T))
    for _ in range(draw(st.integers(0, 2))):
        security, side = draw(st.sampled_from(POOL)), draw(st.sampled_from(list(Side)))
        quantity, price = draw(st.integers(1, 10)), draw(st.sampled_from([Decimal(1), Decimal(3)]))
        builds.append(lambda i, s=security, d=side, q=quantity, p=price: trade(i, s, d, q, p, T))
    return state, builds


@given(batch=corporate_batches(), data=st.data())
def test_simultaneous_batches_are_invariant_under_listing_and_relabelling(
    batch: tuple[PortfolioState, list[Build]], data: st.DataObject
) -> None:
    state, builds = batch
    names = [f"e{i:02d}" for i in range(len(builds))]
    reference = [b(i) for b, i in zip(builds, names, strict=True)]
    relabelled = [b(i) for b, i in zip(builds, data.draw(st.permutations(names)), strict=True)]
    first = outcome(state, reference)
    second = outcome(state, data.draw(st.permutations(relabelled)))
    event("feasible" if first is not None else "rejected")
    assert (first is None) == (second is None)
    if first is not None and second is not None:
        assert economic_view(first) == economic_view(second)
        assert outcome(state, data.draw(st.permutations(reference))) == first
