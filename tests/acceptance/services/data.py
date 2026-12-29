"""The data service, with a simulated price feed that tests can move and break."""

from __future__ import annotations

from aadhi_contracts import models
from aadhi_data.corporate_actions import PostgresActionStore
from aadhi_data.derivatives import Listing
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.personal_store import PostgresPersonalStore
from aadhi_data.registry import PostgresRegistry
from aadhi_data.synthetic import SyntheticFeed, SyntheticMarket
from aadhi_sdk.outbox import OutboxTable

from .._exchange import Exchange
from .._platform import Feed
from . import Kit


async def start(kit: Kit) -> None:
    p, master = kit.platform, load_seed()
    listing = Listing(master, SyntheticMarket())  # futures and options come and go, as deployed
    listing.roll(p.market_clock())
    p.feed = Feed(SyntheticFeed(master, clock=p.market_clock))
    # A second source for the same prices. A move of the market (``p.feed.move``) is a
    # move in both; the second source disagrees only when a test moves it by itself.
    p.second_feed = Feed(Feed(SyntheticFeed(master, clock=p.market_clock), moved=p.feed.moved))
    p.exchange = Exchange(p.feed, master)
    database = kit.db("data")
    p.apps["data"] = create_app(
        token_verifier=kit.verifier(), master=master, registry=PostgresRegistry(database),
        personal_store=PostgresPersonalStore(database), action_store=PostgresActionStore(database),
        clock=p.market_clock, feeds={
            models.DataSource.SYNTHETIC: p.feed,
            models.DataSource.EXCHANGE_PUBLIC_INTERNAL: p.exchange.feed(p.market_clock),
        },
        check_feeds={models.DataSource.SYNTHETIC: p.second_feed}, listing=listing,
    )  # fmt: skip
    # Before the ledger's own relay: a corporate action a person recorded reaches the
    # ledger, which applies it to what they hold.
    kit.relay("data", database, OutboxTable(), place=45)
