"""A person who trades the futures and options of the simulated index."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from ._platform import limits

D = Decimal
LOT = D(500)
WIDE = {
    "max_order_notional": "400000", "max_position_notional": "400000",
    "max_gross_exposure": "900000", "max_concentration_pct": "100",
}  # fmt: skip


class Desk:
    """A person who trades the first month of the simulated index's contracts."""

    def __init__(self, ws: Any) -> None:
        self.ws, self.p, self.who = ws, ws.platform, ws.manager

    async def open(self) -> Desk:
        """On a Monday morning in India, weeks before the contracts end."""
        now = self.p.market_clock()
        monday = now.replace(hour=5, minute=0, second=0, microsecond=0) + timedelta(days=7 - now.weekday())  # fmt: skip
        self.p.advance(seconds=(monday - now).total_seconds())
        await self.p.sign_in(self.who)
        found = await self.p.call("listInstruments", self.who, params={"q": "SIMINDEXETF", "venue": "SIM"})  # fmt: skip
        self.under = found["items"][0]["instrument_id"]
        self.account = await self.ws.another_account()
        policy = await self.p.call("getRiskPolicy", self.ws.officer, account_id=self.account)
        await self.p.call(
            "updateRiskPolicy", self.ws.officer, account_id=self.account, json=limits(**WIDE),
            headers={"If-Match": f'"{policy["version"]}"'},
        )  # fmt: skip
        self.chain = await self.p.call("getOptionChain", self.who, instrument_id=self.under)
        self.end = datetime.fromisoformat(self.chain["expiries"][0]["expires_at"])
        return self

    async def quote(self, instrument: str) -> dict[str, Any]:
        page = await self.p.call("getQuotes", self.who, params={"instrument_ids": instrument})
        return page["items"][0]  # type: ignore[no-any-return]

    async def terms(self, side: str, instrument: str) -> dict[str, Any]:
        price = (await self.quote(instrument))["ask" if side == "BUY" else "bid"]
        return await self.ws.order(  # type: ignore[no-any-return]
            account_id=self.account, instrument_id=instrument, side=side, quantity=str(LOT),
            type="LIMIT", limit_price=price,
        )  # fmt: skip

    async def preview(self, side: str, instrument: str) -> dict[str, Any]:
        return await self.p.call("previewOrder", self.who, json=await self.terms(side, instrument))  # type: ignore[no-any-return]

    async def trade(self, side: str, instrument: str) -> dict[str, Any]:
        with self.p.market_standing_still():
            order = await self.p.call("submitOrder", self.who, json=await self.terms(side, instrument))  # fmt: skip
        await self.p.deliver()
        return order  # type: ignore[no-any-return]

    async def books(self) -> dict[str, Any]:
        return await self.p.call("getPortfolio", self.who, account_id=self.account)  # type: ignore[no-any-return]

    async def held(self) -> dict[str, Decimal]:
        page = await self.p.call("listPositions", self.who, account_id=self.account)
        return {x["instrument_id"]: D(x["quantity"]) for x in page["items"] if D(x["quantity"])}

    def seen_by_risk(self) -> dict[str, Decimal]:
        rows = self.p.sql("SELECT instrument_id, quantity FROM risk.positions WHERE account_id = %s AND quantity <> 0", [self.account])  # fmt: skip
        return dict(rows)
