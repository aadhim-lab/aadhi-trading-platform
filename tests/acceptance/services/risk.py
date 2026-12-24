"""The risk service."""

from __future__ import annotations

from aadhi_risk.context import Risk
from aadhi_risk.main import OUTBOX, create_app
from aadhi_risk.ports import HttpDecisionRecord, HttpMarketView, HttpPortfolioView
from aadhi_risk.signing import HaltSigner

from . import Kit


async def start(kit: Kit) -> None:
    p, database, tokens = kit.platform, kit.db("risk"), kit.tokens("risk")
    p.apps["risk"] = create_app(
        Risk(
            database=database,
            market=HttpMarketView("http://data", tokens, transport=kit.route("data")),
            portfolio=HttpPortfolioView("http://ledger", tokens, transport=kit.route("ledger")),
            record=HttpDecisionRecord("http://passport", tokens, transport=kit.route("passport")),
            signer=HaltSigner.ephemeral(), verifier=kit.verifier(), clock=p.market_clock,
        )
    )  # fmt: skip
    kit.relay("risk", database, OUTBOX, place=40)
