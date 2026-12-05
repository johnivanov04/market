"""Phase 1C integration: one synthetic position from purchase to settled acquisition.

Calendar sessions supply every timestamp, the canonical configuration supplies the cost,
and the reference store maps tickers to permanent identities. Every expected number below
was calculated by hand, not derived from the code under test. The marks are synthetic
values chosen to show theoretical neutrality. They are not, and need not be, observed
prices.

    start       cash 2,000                                                         NAV 1,999*
    A  buy      100 A at $10, 10 bps cost = $1  cash   999  holdings 1,000          NAV 1,999
    B  entitle  $1/share on 100 A, mark $9      cash   999  holdings   900  div 100 NAV 1,999
    C  split    2-for-1 -> 200 A, mark $4.50    cash   999  holdings   900  div 100 NAV 1,999
    D  acquire  per A: 0.5 B + $1 deferred      cash   999  holdings   700  div 100
                100 B, mark $7                  consideration 200                   NAV 1,999
    E  pay      the dividend                    cash 1,099  holdings   700  cons 200 NAV 1,999
    F  settle   the consideration               cash 1,299  holdings   700           NAV 1,999

    * 2,000 before the purchase; the $1 cost is the only value that leaves the portfolio.
"""

from dataclasses import dataclass
from datetime import date, datetime, time
from fractions import Fraction

import pytest

from equity_research.accounting import (
    AccountingEvent,
    Acquisition,
    ActionId,
    ActionStatus,
    CashDividend,
    CashTiming,
    Consideration,
    ConsiderationSettlement,
    CorporateActionEvent,
    DividendEntitlement,
    DividendId,
    DividendPayment,
    DividendStatus,
    EventId,
    InsufficientCashError,
    Mark,
    PortfolioState,
    Side,
    StockSplit,
    TerminatedSecurityError,
    Trade,
    Valuation,
    apply_event,
    apply_events,
    scenario_bps,
    trade_cost,
    value_portfolio,
)
from equity_research.calendar import ObservationTiming, market_date, weekly_observation_timing
from equity_research.config import load_phase1_config
from equity_research.security import (
    Provenance,
    ReferenceStore,
    SecurityId,
    SourceId,
    SymbolNamespace,
    TickerFact,
    require_identity,
)
from support.synthetic_accounting import BASE_YAML
from support.synthetic_calendars import ny, weekday_calendar
from support.synthetic_references import assertion, ts

CONFIG = load_phase1_config(BASE_YAML)
CALENDAR = weekday_calendar(date(2026, 10, 5), date(2026, 11, 8))
US = SymbolNamespace("US")
SOURCE = SourceId("synthetic/integration")


def evidence(key: str) -> Provenance:
    return Provenance(SOURCE, key, "synthetic-snapshot-1")


def opening(day: date) -> datetime:
    return CALENDAR.session(day).regular_open


def timing() -> ObservationTiming:
    """The weekly observation behind the purchase: signal Fri 10-09, execution Mon 10-12."""
    decision = ny(date(2026, 10, 9), time(18, 30))
    result = weekly_observation_timing(CALENDAR, date(2026, 10, 9), decision, CONFIG.primary_target)
    assert result is not None
    return result


# -- identity: positions are keyed by a permanent SecurityId, never by ticker -------------------
TICKER_CHANGE = date(2026, 10, 15)  # "AAA" becomes "AAZ" between the entitlement and the split
REFERENCE = ReferenceStore(
    [
        assertion(
            "a-1",
            TickerFact(SecurityId("SEC-A"), US, "AAA"),
            date(2020, 1, 1),
            None,
            ts(2020, 1, 2),
        ),
        assertion(
            "a-2",
            TickerFact(SecurityId("SEC-A"), US, "AAA"),
            date(2020, 1, 1),
            TICKER_CHANGE,
            ts(2026, 10, 1),
            supersedes=["a-1"],
        ),
        assertion(
            "a-3", TickerFact(SecurityId("SEC-A"), US, "AAZ"), TICKER_CHANGE, None, ts(2026, 10, 1)
        ),
        assertion(
            "b-1",
            TickerFact(SecurityId("SEC-B"), US, "BBB"),
            date(2020, 1, 1),
            None,
            ts(2020, 1, 2),
        ),
    ]
)


def identity(symbol: str, day: date) -> SecurityId:
    decision = ny(day, time(8))
    return require_identity(
        REFERENCE.resolve_ticker_identity(US, symbol, on=day, decision=decision)
    )


A = identity("AAA", date(2026, 10, 9))
B = identity("BBB", date(2026, 10, 20))

# -- the event sequence, on distinct session opens ----------------------------------------------
EXECUTED = timing().execution_timestamp  # Mon 2026-10-12 open
EX_DATE, SPLIT_AT = opening(date(2026, 10, 14)), opening(date(2026, 10, 16))
MERGER_AT, PAID_AT, SETTLED_AT = (
    opening(date(2026, 10, 20)),
    opening(date(2026, 10, 22)),
    opening(date(2026, 10, 27)),
)
BASE_BPS = scenario_bps(next(s for s in CONFIG.transaction_costs.scenarios if s.role == "base"))

DIVIDEND = CashDividend(DividendId("DIV-A-1"), A, 1, EX_DATE, evidence("DIV-A-1"))
MERGER = Acquisition(
    ActionId("MA-A-B"),
    A,
    MERGER_AT,
    Consideration(
        cash_per_share=1,
        cash_timing=CashTiming.DEFERRED,
        successor_id=B,
        shares_per_share=Fraction(1, 2),
    ),
    evidence("MA-A-B"),
)
FILL = Trade(EventId("fill-1"), A, Side.BUY, 100, 10, EXECUTED, trade_cost(100, 10, BASE_BPS))
EVENTS: tuple[AccountingEvent, ...] = (
    FILL,
    DividendEntitlement(EventId("entitle-1"), DIVIDEND),
    StockSplit(EventId("split-1"), A, 2, 1, SPLIT_AT, evidence("split-1")),
    CorporateActionEvent(EventId("merger-1"), MERGER),
    DividendPayment(EventId("pay-1"), DIVIDEND, PAID_AT, evidence("pay-1")),
    ConsiderationSettlement(EventId("settle-1"), MERGER, SETTLED_AT, evidence("settle-1")),
)
START = PortfolioState.initial(2000, timing().decision_timestamp)


@dataclass(frozen=True)
class Expected:
    """Hand-calculated accounting state and valuation after one step."""

    cash: int
    positions: dict[SecurityId, int]
    dividend_receivable: int
    consideration_receivable: int
    marks: dict[SecurityId, Fraction]
    holdings_value: int
    nav: int


EXPECTED = (
    Expected(999, {A: 100}, 0, 0, {A: Fraction(10)}, 1000, 1999),
    Expected(999, {A: 100}, 100, 0, {A: Fraction(9)}, 900, 1999),
    Expected(999, {A: 200}, 100, 0, {A: Fraction(9, 2)}, 900, 1999),
    Expected(999, {B: 100}, 100, 200, {B: Fraction(7)}, 700, 1999),
    Expected(1099, {B: 100}, 0, 200, {B: Fraction(7)}, 700, 1999),
    Expected(1299, {B: 100}, 0, 0, {B: Fraction(7)}, 700, 1999),
)


def states() -> list[PortfolioState]:
    """START followed by the state after each event, applied one at a time."""
    result = [START]
    for event in EVENTS:
        result.append(apply_event(result[-1], event))
    return result


def valuation(state: PortfolioState, prices: dict[SecurityId, Fraction]) -> Valuation:
    return value_portfolio(state, [Mark(s, p, state.as_of) for s, p in prices.items()], state.as_of)


def test_identities_and_timestamps_are_consistent_across_layers() -> None:
    assert A == SecurityId("SEC-A") == identity("AAZ", date(2026, 10, 16))  # renamed, same id
    assert SecurityId("SEC-B") == B
    assert A != B
    assert ny(date(2026, 10, 12), time(9, 30)) == EXECUTED
    assert timing().decision_timestamp < EXECUTED  # the purchase follows the decision
    times = [event.timestamp for event in EVENTS]
    assert times == sorted(times)
    assert len(set(times)) == len(times)
    assert all(CALENDAR.is_session(market_date(t)) for t in times)  # all on real sessions


def test_configured_cost_is_exactly_one_dollar() -> None:
    assert BASE_BPS == 10
    assert FILL.cost == 1
    assert FILL.price == 10  # the price is never cost-adjusted
    assert trade_cost(100, 10, BASE_BPS) == Fraction(100 * 10 * 10, 10_000)


@pytest.mark.parametrize("step", range(len(EVENTS)))
def test_every_intermediate_state_matches_the_hand_calculation(step: int) -> None:
    state, expected = states()[step + 1], EXPECTED[step]
    assert state.cash == expected.cash
    assert dict(state.positions) == expected.positions
    assert state.receivables_total == expected.dividend_receivable
    assert state.consideration_receivables_total == expected.consideration_receivable
    valued = valuation(state, expected.marks)
    assert valued.cash == expected.cash
    assert valued.holdings_value == expected.holdings_value
    assert valued.receivables_value == expected.dividend_receivable
    assert valued.consideration_value == expected.consideration_receivable
    assert valued.nav == expected.nav
    assert all(isinstance(x, Fraction) for x in (state.cash, valued.nav))


def test_lifecycle_records_survive_the_split_and_the_acquisition() -> None:
    entitled, split, merged, paid, settled = states()[2:]
    for state in (entitled, split, merged):
        record = state.dividends[DIVIDEND.dividend_id]
        assert (record.eligible_quantity, record.amount, record.status) == (
            100,
            100,
            DividendStatus.OUTSTANDING,
        )  # earned on 100 pre-split shares; never re-derived from later holdings
    assert paid.dividends[DIVIDEND.dividend_id].status is DividendStatus.SETTLED
    deal = merged.corporate_actions[MERGER.action_id]
    assert (deal.eligible_quantity, deal.cash_amount, deal.share_amount) == (200, 200, 100)
    assert deal.status is ActionStatus.CONSIDERATION_PENDING
    assert settled.corporate_actions[MERGER.action_id].status is ActionStatus.CONSIDERATION_SETTLED
    assert merged.terminated_securities == {A} == settled.terminated_securities


def test_costs_are_charged_once_and_never_by_mandatory_events() -> None:
    sequence = states()
    assert START.cash - sequence[1].cash == 100 * 10 + 1  # notional plus the one cost
    assert sequence[1].cash == sequence[2].cash == sequence[3].cash == sequence[4].cash
    assert sequence[5].cash - sequence[4].cash == 100  # the dividend, nothing deducted
    assert sequence[6].cash - sequence[5].cash == 200  # the consideration, nothing deducted
    assert valuation(START, {}).nav - EXPECTED[-1].nav == 1  # only the cost left


def test_extinguished_security_cannot_be_repurchased() -> None:
    merged = states()[4]
    with pytest.raises(TerminatedSecurityError):
        apply_event(merged, Trade(EventId("rebuy"), A, Side.BUY, 1, 1, PAID_AT, 0))


def test_unpaid_receivables_cannot_fund_purchases() -> None:
    paid = states()[5]  # cash 1,099, consideration 200 still owed
    cost = trade_cost(170, 7, BASE_BPS)  # 1,190 + 1.19 needs the unpaid consideration
    purchase = Trade(EventId("fill-2"), B, Side.BUY, 170, 7, opening(date(2026, 10, 23)), cost)
    with pytest.raises(InsufficientCashError):
        apply_event(paid, purchase)
    later = Trade(EventId("fill-2"), B, Side.BUY, 170, 7, opening(date(2026, 10, 28)), cost)
    funded = apply_event(states()[6], later)  # after settlement the cash exists
    assert funded.cash == 1299 - 1190 - Fraction(119, 100)


def test_earlier_states_are_immutable_and_replay_is_deterministic() -> None:
    first = states()
    snapshots = [(s.cash, dict(s.positions), s.as_of, dict(s.dividends)) for s in first]
    final = apply_events(START, EVENTS)
    assert final == first[-1]
    assert apply_events(START, reversed(EVENTS)) == final  # applied in order_key order
    assert states() == first  # an identical, independent replay
    assert [(s.cash, dict(s.positions), s.as_of, dict(s.dividends)) for s in first] == snapshots
    # Each earlier state still values exactly as before the later events existed.
    for state, expected in zip(first[1:], EXPECTED, strict=True):
        assert valuation(state, expected.marks).nav == expected.nav
