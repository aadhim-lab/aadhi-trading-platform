"""A workspace whose people look after the cost model, for AT-22 and AT-28.

The orders are real orders of the platform. The simulated venue can be told to charge more than
the cost model expects, as a venue does that raises its fees."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from decimal import Decimal
from typing import Any

from aadhi_research.voro.costs import PAPER_SCHEDULE

from ._platform import Caller, Workspace
from .services.research import STAND_IN_SCHEDULE

OLD, NEW = PAPER_SCHEDULE.version, STAND_IN_SCHEDULE.version
ENOUGH = 32  # a holdout and a drift verdict need thirty


def purchase_bps(schedule: Any) -> Decimal:
    """What a schedule expects one purchase to cost, in basis points of its value."""
    costs = schedule.explicit_costs(["BUY"], Decimal(100_000)).values()
    return sum(costs, Decimal(0)) / 10


class Desk:
    """A workspace that trades, and what its people do about the cost model."""

    def __init__(self, ws: Workspace) -> None:
        self.ws, self.p = ws, ws.platform
        self.terms: dict[str, Any] = {}

    async def venue_charges(self, bps: Decimal) -> None:
        """From now on the simulated venue takes this much of every fill."""
        self.p.venue._config = dataclasses.replace(
            self.p.venue._config, brokerage_bps=bps, brokerage_cap=Decimal(10_000),
            exchange_fee_bps=Decimal(0),
        )  # fmt: skip

    async def buys(self, count: int = ENOUGH) -> None:
        for _ in range(count):
            order = await self.p.call("submitOrder", self.ws.manager, json=await self.ws.order())
            assert order["state"] == "FILLED", order
            self.p.advance(seconds=2)
        for _ in range(3):  # to the books, to cost analysis, and from there to research
            await self.p.deliver()
        self.p.advance(minutes=1)

    async def calibrate(self) -> dict[str, Any]:
        """A calibration of the last hour."""
        terms = await self.p.call(
            "getInstrument", self.ws.manager, instrument_id=self.ws.instrument
        )
        now = self.p.market_clock()
        made = await self.p.call(
            "createCostCalibration", self.ws.officer,
            json={"venue_id": "PAPER", "asset_class": terms["asset_class"],
                  "currency": terms["quote_currency"],
                  "from": (now - timedelta(hours=1)).isoformat(), "to": now.isoformat()},
        )  # fmt: skip
        return dict(made["items"][0])

    async def approve(self, calibration: dict[str, Any]) -> None:
        await self.p.call(
            "decideCostCalibration", self.ws.admin, calibration_id=calibration["calibration_id"],
            json={"decision": "APPROVE"},
        )  # fmt: skip

    async def propose(self, calibration: dict[str, Any], who: Caller | None = None) -> Any:
        return await self.p.ask(
            "proposeModelChange", who or self.ws.officer,
            json={"calibration_id": calibration["calibration_id"], "to_version": NEW},
        )  # fmt: skip

    async def step(self, change: dict[str, Any], action: str, who: Caller, **more: Any) -> Any:
        return await self.p.ask(
            "transitionModelChange", who, model_change_id=change["model_change_id"],
            json={"action": action, **more},
        )  # fmt: skip

    async def priced_with(self, count: int = 3) -> set[str]:
        """The version that prices the next ideas."""
        research = await self.p.service("research", self.ws.tenant_id)
        found = set()
        for _ in range(count):
            answer = await self.p.call(
                "submitOpportunity", research, json=await self.ws.opportunity()
            )
            found.add(answer["candidate"]["assumptions_id"])
        return found

    async def ready(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """An approved calibration, and the change proposed on the orders made after it."""
        await self.venue_charges(purchase_bps(STAND_IN_SCHEDULE))
        await self.buys()
        calibration = await self.calibrate()
        await self.approve(calibration)
        await self.buys()
        proposed = await self.propose(calibration)
        assert proposed.status_code == 201, proposed.text
        return calibration, proposed.json()
