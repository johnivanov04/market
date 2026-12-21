"""The available probes, by id."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from equity_research.vendors.intrinio.probes import (
    corporate_actions,
    exchange_prices,
    fundamentals,
    identity,
    listing,
    merger,
    prices,
    usage,
)
from equity_research.vendors.intrinio.probes.framework import Probe

PROBES: Final[Mapping[str, Probe]] = {
    probe.probe_id: probe
    for probe in (
        usage.PROBE,
        identity.PROBE,
        merger.PROBE,
        listing.PROBE,
        prices.PROBE,
        corporate_actions.PROBE,
        fundamentals.PROBE,
        exchange_prices.PROBE,
    )
}


def get_probe(probe_id: str) -> Probe:
    try:
        return PROBES[probe_id]
    except KeyError:
        raise KeyError(f"unknown probe {probe_id!r}; available: {sorted(PROBES)}") from None
