"""Synthetic accounting fixtures. Every security, price and event is invented."""

from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from itertools import permutations
from pathlib import Path

from hypothesis import strategies as st

from equity_research.accounting import (
    AccountingError,
    AccountingEvent,
    Acquisition,
    ActionId,
    CashDividend,
    CashTiming,
    ClaimResolution,
    ConfirmedWorthless,
    Consideration,
    ConsiderationSettlement,
    CorporateAction,
    CorporateActionEvent,
    DividendEntitlement,
    DividendId,
    DividendPayment,
    EventId,
    ExactInput,
    Mark,
    PortfolioState,
    Side,
    Spinoff,
    StockSplit,
    Trade,
    UnresolvedTerminalOutcome,
    apply_events,
    scenario_bps,
)
from equity_research.config import load_phase1_config
from equity_research.security import Provenance, SecurityId, SourceId

BASE_YAML = Path(__file__).resolve().parents[2] / "configs" / "phase1" / "base.yaml"
COST_MODEL = load_phase1_config(BASE_YAML).transaction_costs
BPS = {scenario.role: scenario_bps(scenario) for scenario in COST_MODEL.scenarios}
"""Configured basis points by role: ``diagnostic``, ``base``, ``stress``."""

SEC_A, SEC_B, SEC_C = SecurityId("SEC-A"), SecurityId("SEC-B"), SecurityId("SEC-C")
SECURITIES = (SEC_A, SEC_B, SEC_C)
SEC_D, SEC_E, SEC_F = SecurityId("SEC-D"), SecurityId("SEC-E"), SecurityId("SEC-F")
START = datetime(2026, 9, 1, 13, 30, tzinfo=UTC)
SYNTHETIC_ACTIONS = SourceId("synthetic/corporate-actions")
SYNTHETIC_DIVIDENDS = SourceId("synthetic/dividends")
SYNTHETIC_PAYMENTS = SourceId("synthetic/dividend-payments")
SYNTHETIC_SETTLEMENTS = SourceId("synthetic/consideration-payments")


def at(minutes: int) -> datetime:
    """``START`` plus ``minutes``."""
    return START + timedelta(minutes=minutes)


def initial(cash: ExactInput = Decimal("100000.00")) -> PortfolioState:
    return PortfolioState.initial(cash, START)


def trade(
    event: str,
    security: SecurityId,
    side: Side,
    quantity: ExactInput,
    price: ExactInput,
    minute: int,
    cost: ExactInput = 0,
) -> Trade:
    return Trade(EventId(event), security, side, quantity, price, at(minute), cost)


def buy(
    event: str,
    security: SecurityId,
    quantity: ExactInput,
    price: ExactInput,
    minute: int,
    cost: ExactInput = 0,
) -> Trade:
    return trade(event, security, Side.BUY, quantity, price, minute, cost)


def sell(
    event: str,
    security: SecurityId,
    quantity: ExactInput,
    price: ExactInput,
    minute: int,
    cost: ExactInput = 0,
) -> Trade:
    return trade(event, security, Side.SELL, quantity, price, minute, cost)


def split(
    event: str, security: SecurityId, new: ExactInput, old: ExactInput, minute: int
) -> StockSplit:
    return StockSplit(
        EventId(event),
        security,
        new,
        old,
        at(minute),
        Provenance(SYNTHETIC_ACTIONS, event, "synthetic-snapshot-1"),
    )


def mark(security: SecurityId, price: ExactInput, minute: int) -> Mark:
    return Mark(security, price, at(minute))


def dividend(
    dividend_id: str, security: SecurityId, per_share: ExactInput, minute: int
) -> CashDividend:
    """Normalized USD cash-dividend terms, entitled at ``START + minute``."""
    return CashDividend(
        DividendId(dividend_id),
        security,
        per_share,
        at(minute),
        Provenance(SYNTHETIC_DIVIDENDS, dividend_id, "synthetic-snapshot-1"),
    )


def entitle(event: str, terms: CashDividend) -> DividendEntitlement:
    return DividendEntitlement(EventId(event), terms)


def pay(
    event: str, terms: CashDividend, minute: int, amount: ExactInput | None = None
) -> DividendPayment:
    """An explicitly supplied payment of ``terms`` at ``START + minute``."""
    return DividendPayment(
        EventId(event),
        terms,
        at(minute),
        Provenance(SYNTHETIC_PAYMENTS, event, "synthetic-snapshot-1"),
        amount,
    )


def _action_evidence(action_id: str) -> Provenance:
    return Provenance(SYNTHETIC_ACTIONS, action_id, "synthetic-snapshot-1")


def acquisition(
    action_id: str,
    security: SecurityId,
    minute: int,
    *,
    cash: ExactInput = 0,
    deferred: bool = False,
    successor: SecurityId | None = None,
    shares: ExactInput = 0,
) -> Acquisition:
    """A normalized mandatory acquisition of ``security`` at ``START + minute``: ``cash``
    USD (at the boundary, or ``deferred``) and/or ``shares`` of ``successor`` per share."""
    timing = None if not cash else CashTiming.DEFERRED if deferred else CashTiming.AT_EFFECTIVE
    terms = Consideration(
        cash_per_share=cash, cash_timing=timing, successor_id=successor, shares_per_share=shares
    )
    return Acquisition(
        ActionId(action_id), security, at(minute), terms, _action_evidence(action_id)
    )


def spinoff(
    action_id: str, parent: SecurityId, child: SecurityId, per_share: ExactInput, minute: int
) -> Spinoff:
    return Spinoff(
        ActionId(action_id), parent, child, per_share, at(minute), _action_evidence(action_id)
    )


def worthless(action_id: str, security: SecurityId, minute: int) -> ConfirmedWorthless:
    return ConfirmedWorthless(
        ActionId(action_id), security, at(minute), _action_evidence(action_id)
    )


def unresolved(action_id: str, security: SecurityId, minute: int) -> UnresolvedTerminalOutcome:
    return UnresolvedTerminalOutcome(
        ActionId(action_id), security, at(minute), _action_evidence(action_id)
    )


def act(event: str, action: CorporateAction) -> CorporateActionEvent:
    return CorporateActionEvent(EventId(event), action)


def settle(
    event: str, action: Acquisition, minute: int, amount: ExactInput | None = None
) -> ConsiderationSettlement:
    """An explicitly supplied settlement of ``action``'s deferred cash at ``START + minute``."""
    return ConsiderationSettlement(
        EventId(event),
        action,
        at(minute),
        Provenance(SYNTHETIC_SETTLEMENTS, event, "synthetic-snapshot-1"),
        amount,
    )


def resolve(event: str, claim: str, outcome: Acquisition | ConfirmedWorthless) -> ClaimResolution:
    return ClaimResolution(EventId(event), ActionId(claim), outcome)


# -- simultaneous-batch helpers ------------------------------------------------------------

type Build = Callable[[str], AccountingEvent]
"""An event specification awaiting its identifier."""


def labelled(builds: Sequence[Build], ids: Sequence[str]) -> list[AccountingEvent]:
    return [build(i) for build, i in zip(builds, ids, strict=True)]


def every_labelling(builds: Sequence[Build]) -> list[list[AccountingEvent]]:
    """Each assignment of the identifiers ``e0..en`` to ``builds``, in each listing order."""
    names = [f"e{i}" for i in range(len(builds))]
    out: list[list[AccountingEvent]] = []
    for ids in permutations(names):
        events = labelled(builds, ids)
        out.extend(list(p) for p in permutations(events))
    return out


def outcome(state: PortfolioState, events: Sequence[AccountingEvent]) -> PortfolioState | None:
    try:
        return apply_events(state, events)
    except AccountingError:
        return None


def economic_view(state: PortfolioState) -> tuple[object, ...]:
    """Cash, positions, accounting time and each dividend's lifecycle economics. Excludes
    audit references (which event ID entitled or paid a dividend), which legitimately
    follow the identifiers."""
    lifecycle = {
        d: (r.eligible_quantity, r.amount, r.status, r.paid_at) for d, r in state.dividends.items()
    }
    actions = {
        a: (r.eligible_quantity, r.cash_amount, r.share_amount, r.status, r.settled_at)
        for a, r in state.corporate_actions.items()
    }
    return (state.cash, dict(state.positions), lifecycle, actions, state.as_of, state.last_rank)


def unique_outcome(state: PortfolioState, builds: Sequence[Build]) -> PortfolioState | None:
    """The outcome of the batch (``None`` if rejected), asserting that it is:

    * identical, field for field, under every listing order of one labelling; and
    * economically identical (``economic_view``) under every assignment of identifiers.
    """
    names = [f"e{i}" for i in range(len(builds))]
    per_labelling: list[PortfolioState | None] = []
    for ids in permutations(names):
        events = labelled(builds, ids)
        first, *rest = (outcome(state, list(p)) for p in permutations(events))
        assert all(other == first for other in rest)
        per_labelling.append(first)
    views = [None if r is None else economic_view(r) for r in per_labelling]
    assert all(view == views[0] for view in views)
    return per_labelling[0]


# -- Hypothesis strategies (exact values only) ------------------------------------------------

prices = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("5000"), places=2)
quantities = st.one_of(
    st.integers(1, 5_000),
    st.fractions(min_value=Fraction(1, 1000), max_value=Fraction(5_000), max_denominator=1_000),
)
bps_values = st.sampled_from(sorted(BPS.values())) | st.decimals(
    min_value=Decimal("0"), max_value=Decimal("100"), places=2
)
dividend_rates = st.decimals(min_value=Decimal("0.0001"), max_value=Decimal("25"), places=4)
"""USD per share, exact, strictly positive."""
split_ratios = st.tuples(st.integers(1, 20), st.integers(1, 19)).map(
    lambda pair: (pair[0], (pair[0] + pair[1] - 1) % 20 + 1)
)
"""``(new_shares, old_shares)`` in 1..20 with ``new != old`` by construction (no filtering)."""
