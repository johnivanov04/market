"""Systematic U.S. equity research.

* ``equity_research.config`` (Phase 1A): the typed, validated representation of the
  frozen research contracts documented under ``docs/``.
* ``equity_research.calendar`` (Phase 1C.1): a vendor-independent exchange calendar and
  causal signal / execution / label timing, built from explicitly supplied sessions.
* ``equity_research.security`` (Phase 1C.2): security / issuer identity and bitemporal,
  point-in-time reference records (tickers, vendor IDs, listing, venue, classification).
* ``equity_research.accounting`` (Phases 1C.3A-C): exact portfolio accounting (cash,
  long positions, simulated fills, explicit costs, valuation, stock splits, ordinary USD
  cash dividends, mandatory acquisitions, spinoffs and terminal outcomes).

There is no market data, feature, label value, model, backtest, or broker code yet.
"""
