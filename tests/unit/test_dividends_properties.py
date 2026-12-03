"""F. Hypothesis properties of cash-dividend accounting on synthetic events.

Generators keep holdings mostly positive so that entitlements are informative; zero
eligibility is generated deliberately and labelled, never by accident.
"""

from decimal import Decimal
from fractions import Fraction

from hypothesis import event, given
from hypothesis import strategies as st

from equity_research.accounting import (
    AccountingError,
    AccountingEvent,
    AmbiguousCorporateActionError,
    CashDividend,
    DividendId,
    DividendStatus,
    PortfolioState,
    Side,
    StockSplit,
    Trade,
    apply_event,
    apply_events,
    value_portfolio,
)
from equity_research.security import SecurityId
from support.synthetic_accounting import (
    SEC_A,
    SECURITIES,
    START,
    Build,
    at,
    dividend,
    dividend_rates,
    economic_view,
    entitle,
    mark,
    outcome,
    pay,
    prices,
    quantities,
    sell,
    split,
    split_ratios,
    trade,
)

EX, PAID = 60, 6000
cash_amounts = st.decimals(min_value=Decimal(0), max_value=Decimal(100_000), places=2)
unit_fractions = st.fractions(
    min_value=Fraction(1, 100), max_value=Fraction(99, 100), max_denominator=100
)


def apply_feasible(
    state: PortfolioState, events: list[AccountingEvent]
) -> tuple[PortfolioState, int]:
    """Apply events one by one, skipping (and counting) rejected ones."""
    rejected = 0
    for item in events:
        try:
            state = apply_event(state, item)
        except AccountingError:
            rejected += 1
    return state, rejected


# -- entitlement --------------------------------------------------------------------------


@given(
    quantity=quantities,
    rate=dividend_rates,
    sold=st.sampled_from([Fraction(0), Fraction(1)]) | unit_fractions,
)
def test_entitlement_is_the_eligible_quantity_times_the_rate(
    quantity: Fraction, rate: Decimal, sold: Fraction
) -> None:
    terms = dividend("D1", SEC_A, rate, EX)
    state = PortfolioState(0, {SEC_A: quantity}, START)
    if sold:
        state = apply_event(state, sell("s0", SEC_A, Fraction(quantity) * sold, 1, EX - 1))
    eligible = Fraction(quantity) * (1 - sold)
    event("nothing eligible" if eligible == 0 else "positive entitlement")
    record = apply_event(state, entitle("ent", terms)).dividends[DividendId("D1")]
    assert record.eligible_quantity == eligible
    assert record.amount == eligible * Fraction(rate)  # exact, no rounding
    expected = DividendStatus.OUTSTANDING if eligible else DividendStatus.NO_ENTITLEMENT
    assert record.status is expected


later_trades = st.lists(
    st.tuples(st.sampled_from(list(Side)), quantities | st.just("all"), prices),
    min_size=1,
    max_size=8,
)


@given(quantity=quantities, rate=dividend_rates, trades=later_trades)
def test_entitlement_is_invariant_to_subsequent_trades(
    quantity: Fraction, rate: Decimal, trades: list[tuple[Side, Fraction | str, Decimal]]
) -> None:
    terms = dividend("D1", SEC_A, rate, EX)
    entitled = apply_event(PortfolioState(10_000, {SEC_A: quantity}, START), entitle("ent", terms))
    state = entitled
    for minute, (side, amount, price) in enumerate(trades, start=EX + 1):
        size = state.quantity(SEC_A) if isinstance(amount, str) else amount  # "all"
        if size == 0:
            continue
        try:
            state = apply_event(state, trade(f"t{minute}", SEC_A, side, size, price, minute))
        except AccountingError:
            continue
    event("liquidated before payment" if state.quantity(SEC_A) == 0 else "still held")
    event("bought more" if state.quantity(SEC_A) > quantity else "did not add")
    assert state.dividends == entitled.dividends
    paid = apply_event(state, pay("pay", terms, PAID))
    assert paid.cash - state.cash == Fraction(quantity) * Fraction(rate)


@given(
    quantity=quantities,
    rate=dividend_rates,
    ratios=st.lists(split_ratios, min_size=1, max_size=4),
)
def test_entitlement_is_invariant_to_subsequent_splits(
    quantity: Fraction, rate: Decimal, ratios: list[tuple[int, int]]
) -> None:
    terms = dividend("D1", SEC_A, rate, EX)
    entitled = apply_event(PortfolioState(0, {SEC_A: quantity}, START), entitle("ent", terms))
    splits = [split(f"s{i}", SEC_A, n, o, EX + 1 + i) for i, (n, o) in enumerate(ratios)]
    after = apply_events(entitled, splits)
    assert after.dividends == entitled.dividends
    assert apply_event(after, pay("pay", terms, PAID)).cash == Fraction(quantity) * Fraction(rate)


# -- valuation ----------------------------------------------------------------------------


@given(cash=cash_amounts, quantity=quantities, price=prices, fraction=unit_fractions)
def test_theoretical_ex_dividend_decline_plus_receivable_preserves_nav(
    cash: Decimal, quantity: Fraction, price: Decimal, fraction: Fraction
) -> None:
    rate = Fraction(price) * fraction  # 0 < rate < price
    before = PortfolioState(cash, {SEC_A: quantity}, START)
    after = apply_event(before, entitle("ent", dividend("D1", SEC_A, rate, EX)))
    nav_before = value_portfolio(before, [mark(SEC_A, price, EX - 1)], at(EX - 1)).nav
    nav_after = value_portfolio(after, [mark(SEC_A, Fraction(price) - rate, EX)], at(EX)).nav
    assert nav_before == nav_after


@given(
    cash=cash_amounts,
    quantity=quantities,
    rate=dividend_rates,
    price=prices,
    liquidate=st.booleans(),
)
def test_full_payment_preserves_nav_and_credits_exactly_the_receivable(
    cash: Decimal, quantity: Fraction, rate: Decimal, price: Decimal, liquidate: bool
) -> None:
    terms = dividend("D1", SEC_A, rate, EX)
    state = apply_event(PortfolioState(cash, {SEC_A: quantity}, START), entitle("ent", terms))
    if liquidate:
        state = apply_event(state, sell("s", SEC_A, quantity, price, EX + 1))
    event("paid after liquidation" if liquidate else "paid while held")
    marks = [mark(s, price, PAID) for s in state.positions]
    paid = apply_event(state, pay("pay", terms, PAID))
    before = value_portfolio(state, marks, at(PAID))
    after = value_portfolio(paid, marks, at(PAID))
    assert after.nav == before.nav
    assert paid.cash - state.cash == Fraction(quantity) * Fraction(rate)
    assert after.receivables_value == before.receivables_value - Fraction(quantity) * Fraction(rate)


# -- sequences ----------------------------------------------------------------------------


@st.composite
def lifecycle_sequences(draw: st.DrawFn) -> list[AccountingEvent]:
    """Trades, splits, entitlements and payments at increasing times; some infeasible."""
    events: list[AccountingEvent] = []
    unpaid: list[CashDividend] = []
    for index in range(draw(st.integers(1, 30))):
        minute, name = index + 1, f"e{index:02d}"
        security: SecurityId = draw(st.sampled_from(SECURITIES))
        kinds = ["buy", "buy", "sell", "split", "entitle", "entitle"] + (
            ["pay"] * 2 if unpaid else []
        )
        match draw(st.sampled_from(kinds)):
            case "split":
                new, old = draw(split_ratios)
                events.append(split(name, security, new, old, minute))
            case "entitle":
                terms = dividend(f"D{index:02d}", security, draw(dividend_rates), minute)
                unpaid.append(terms)
                events.append(entitle(name, terms))
            case "pay":
                terms = unpaid.pop(draw(st.integers(0, len(unpaid) - 1)))
                events.append(pay(name, terms, minute))
            case side:
                quantity, price = draw(quantities), draw(prices)
                events.append(trade(name, security, Side(side), quantity, price, minute))
    return events


initial_holdings = st.fixed_dictionaries(dict.fromkeys(SECURITIES, quantities))


@given(cash=cash_amounts, held=initial_holdings, events=lifecycle_sequences(), data=st.data())
def test_replaying_a_dividend_lifecycle_is_deterministic_and_reconciles(
    cash: Decimal,
    held: dict[SecurityId, Fraction],
    events: list[AccountingEvent],
    data: st.DataObject,
) -> None:
    start = PortfolioState(cash, held, START)
    first, _ = apply_feasible(start, events)
    second, _ = apply_feasible(start, list(events))
    assert first == second
    applied = [e for e in events if e.event_id in first.applied_event_ids]
    assert apply_events(start, data.draw(st.permutations(applied))) == first
    statuses = {r.status for r in first.dividends.values()}
    positive = any(r.amount > 0 for r in first.dividends.values())
    event("some positive entitlement" if positive else "no positive entitlement")
    event(
        "has outstanding receivable"
        if DividendStatus.OUTSTANDING in statuses
        else "none outstanding"
    )
    event("has settled dividend" if DividendStatus.SETTLED in statuses else "none settled")
    marks = {s: data.draw(prices) for s in first.positions}
    minute = int((first.as_of - START).total_seconds() // 60)
    valuation = value_portfolio(first, [mark(s, p, minute) for s, p in marks.items()], first.as_of)
    assert valuation.nav == (
        first.cash
        + sum((q * Fraction(marks[s]) for s, q in first.positions.items()), Fraction(0))
        + sum((r.outstanding for r in first.dividends.values()), Fraction(0))
    )


# -- complete simultaneous batches --------------------------------------------------------

T = 600
_trade_prices = st.decimals(min_value=Decimal("0.01"), max_value=Decimal(60), places=2)
_small_money = st.sampled_from([Decimal(0), Decimal(5)]) | st.decimals(
    min_value=Decimal(0), max_value=Decimal(60), places=2
)


@st.composite
def dividend_batches(
    draw: st.DrawFn,
) -> tuple[PortfolioState, list[Build], list[CashDividend], list[CashDividend]]:
    """A state with holdings and outstanding receivables, and a batch at ``T`` mixing
    splits, entitlements (several per security allowed), payments and trades."""
    holdings = {s: draw(st.integers(1, 30)) for s in SECURITIES}
    owed = [
        dividend(f"OLD-{i}", s, draw(dividend_rates), 10)
        for i, s in enumerate(draw(st.lists(st.sampled_from(SECURITIES), max_size=3)))
    ]
    state = apply_events(
        PortfolioState(draw(_small_money), holdings, START),
        [entitle(f"prep-{i}", terms) for i, terms in enumerate(owed)],
    )
    builds: list[Build] = []
    for security in draw(st.lists(st.sampled_from(SECURITIES), max_size=2, unique=True)):
        new, old = draw(st.sampled_from([(2, 1), (1, 2), (3, 2)]))
        builds.append(lambda i, s=security, n=new, o=old: split(i, s, n, o, T))
    new_terms = [
        dividend(f"NEW-{i}", s, draw(dividend_rates), T)
        for i, s in enumerate(draw(st.lists(st.sampled_from(SECURITIES), max_size=3)))
    ]
    builds.extend(lambda i, d=d: entitle(i, d) for d in new_terms)
    paid = draw(st.lists(st.sampled_from(owed), unique=True)) if owed else []
    builds.extend(lambda i, d=d: pay(i, d, T) for d in paid)
    for _ in range(draw(st.integers(0, 3))):
        security, side = draw(st.sampled_from(SECURITIES)), draw(st.sampled_from(list(Side)))
        quantity, price = draw(st.integers(1, 15)), draw(_trade_prices)
        builds.append(lambda i, s=security, d=side, q=quantity, p=price: trade(i, s, d, q, p, T))
    return state, builds, new_terms, paid


def expected_outcome(
    state: PortfolioState,
    events: list[AccountingEvent],
    new: list[CashDividend],
    paid: list[CashDividend],
) -> dict[DividendId, Fraction] | type[AmbiguousCorporateActionError] | None:
    """``None`` if infeasible, the ambiguity error type if ambiguous, else the eligible
    quantity of each new entitlement."""
    split_ratio = {e.security_id: e.ratio for e in events if isinstance(e, StockSplit)}
    if any(d.security_id in split_ratio for d in new):
        return AmbiguousCorporateActionError
    held = {s: state.quantity(s) * split_ratio.get(s, 1) for s in SECURITIES}
    trades = [e for e in events if isinstance(e, Trade)]
    received = sum((state.dividends[d.dividend_id].amount for d in paid), Fraction(0))
    cash = state.cash + received + sum((t.cash_flow for t in trades), Fraction(0))
    sold = {
        s: sum(
            (t.quantity for t in trades if t.security_id == s and t.side is Side.SELL), Fraction(0)
        )
        for s in SECURITIES
    }
    if cash < 0 or any(sold[s] > held[s] for s in SECURITIES):
        return None
    return {d.dividend_id: held[d.security_id] for d in new}


@given(batch=dividend_batches(), data=st.data())
def test_complete_dividend_batches_are_independent_of_order_and_identifiers(
    batch: tuple[PortfolioState, list[Build], list[CashDividend], list[CashDividend]],
    data: st.DataObject,
) -> None:
    state, builds, new, paid = batch
    names = [f"e{i:02d}" for i in range(len(builds))]
    reference = [b(i) for b, i in zip(builds, names, strict=True)]
    relabelled = [b(i) for b, i in zip(builds, data.draw(st.permutations(names)), strict=True)]
    listed = data.draw(st.permutations(relabelled))
    expected = expected_outcome(state, reference, new, paid)
    first, second = outcome(state, reference), outcome(state, listed)
    event(
        "ambiguous"
        if expected is AmbiguousCorporateActionError
        else "infeasible"
        if expected is None
        else "feasible"
    )
    event("pays and entitles" if new and paid else "not both")
    if not isinstance(expected, dict):
        assert first is None
        assert second is None
        return
    assert first is not None
    assert second is not None
    assert economic_view(first) == economic_view(second)
    assert {d: first.dividends[d].eligible_quantity for d in expected} == expected
    assert outcome(state, data.draw(st.permutations(reference))) == first
