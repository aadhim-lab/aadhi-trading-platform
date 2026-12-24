"""The arbitrage estimate between two instruments (VORO, WP-10). It places nothing."""

from __future__ import annotations

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p = ws.platform
    listed = await p.call("listInstruments", ws.manager)
    other = next(i["instrument_id"] for i in listed["items"] if i["instrument_id"] != ws.instrument)
    answer = await p.call(
        "estimateArbitrage", ws.manager,
        json={"buy_instrument_id": ws.instrument, "sell_instrument_id": other, "quantity": "1"},
    )  # fmt: skip
    assert answer["simulated"] is True and len(answer["legs"]) == 2, answer
    # Two unrelated instruments: whatever the gap, the answer carries its reasons or its costs.
    assert answer["reasons"] or answer["net_edge"], answer


WALK = Walk(
    order=22,
    run=walk,
    # An estimate from market data the person may already see.
    everyone={"estimateArbitrage"},
)
