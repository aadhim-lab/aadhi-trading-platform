"""The order manager with its bots and rebalancing proposals, and the simulated venue."""

from __future__ import annotations

from typing import Any

from aadhi_adapter_paper.venue import PaperVenue
from aadhi_oms.bots.core import Bots
from aadhi_oms.bots.ports import HttpPrices, HttpSignals, HttpStrategies
from aadhi_oms.main import OUTBOX, create_app
from aadhi_oms.orders import worker
from aadhi_oms.orders.core import Oms
from aadhi_oms.orders.leader import Leadership
from aadhi_oms.orders.ports import HttpMarket, HttpPassport, HttpRisk
from aadhi_oms.rebalance.core import Rebalancer
from aadhi_oms.rebalance.ports import HttpBooks, HttpMandates, HttpTerms
from aadhi_sdk.db import Database

from . import Kit


async def start(kit: Kit) -> None:
    p, database, tokens = kit.platform, kit.db("oms"), kit.tokens("oms")
    quotes = HttpMarket("http://data", tokens, transport=kit.route("data"))
    p.venue = PaperVenue(quotes.quote, calendar_of=quotes.calendar, terms=quotes.terms,
        clock=p.market_clock,
    )  # fmt: skip

    def build(database: Database, venue: PaperVenue, leader: Leadership | None = None) -> Oms:
        """An order manager as its own process has it."""
        own = kit.tokens("oms")
        return Oms(
            database=database, venue=venue, leader=leader, verifier=kit.verifier(), clock=p.market_clock,
            risk=HttpRisk("http://risk", own, transport=kit.route("risk")),
            passport=HttpPassport("http://passport", own, transport=kit.route("passport")),
            market=HttpMarket("http://data", own, transport=kit.route("data")),
        )  # fmt: skip

    def another(venue: PaperVenue, **how: Any) -> Oms:
        """One more process as deployed: its own connections, and its own claim to the lead."""
        own_database = kit.db("oms")
        return build(own_database, venue, Leadership(own_database, **how))

    p.another_oms = another

    async def start_oms() -> None:
        """A new process: nothing but its database, and the venue, which runs elsewhere."""
        own = kit.tokens("oms")
        p.oms = build(database, p.venue)
        bots = Bots(
            p.oms,
            strategies=HttpStrategies("http://research", own, transport=kit.route("research")),
            prices=HttpPrices("http://data", own, transport=kit.route("data")),
            signals=HttpSignals("http://research", own, transport=kit.route("research")),
            mandates=HttpMandates("http://risk", own, transport=kit.route("risk")),
        )
        proposals = Rebalancer(
            p.oms, market=quotes,
            mandates=HttpMandates("http://risk", own, transport=kit.route("risk")),
            books=HttpBooks("http://ledger", transport=kit.route("ledger")),
            terms=HttpTerms("http://data", own, transport=kit.route("data")),
        )  # fmt: skip
        p.apps["oms"] = create_app(p.oms, bots, rebalancer=proposals)
        await worker.recover(p.oms)

    p.restart_oms = start_oms
    kit.relay("oms", database, OUTBOX, place=30)


async def begin(kit: Kit) -> None:
    await kit.platform.restart_oms()
