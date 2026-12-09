"""The available probes, by id."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from equity_research.vendors.intrinio.probes import (
    corporate_actions,
    fundamentals,
    identity,
    prices,
)
from equity_research.vendors.intrinio.probes.framework import Probe

PROBES: Final[Mapping[str, Probe]] = {
    probe.probe_id: probe
    for probe in (identity.PROBE, prices.PROBE, corporate_actions.PROBE, fundamentals.PROBE)
}


def get_probe(probe_id: str) -> Probe:
    try:
        return PROBES[probe_id]
    except KeyError:
        raise KeyError(f"unknown probe {probe_id!r}; available: {sorted(PROBES)}") from None
