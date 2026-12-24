"""The data service, with a simulated price feed that tests can move and break."""

from __future__ import annotations

from aadhi_contracts import models
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.registry import PostgresRegistry
from aadhi_data.synthetic import SyntheticFeed

from .._platform import Feed
from . import Kit


async def start(kit: Kit) -> None:
    p, master = kit.platform, load_seed()
    p.feed = Feed(SyntheticFeed(master, clock=p.market_clock))
    p.apps["data"] = create_app(
        token_verifier=kit.verifier(), master=master, registry=PostgresRegistry(kit.db("data")),
        clock=p.market_clock, feeds={models.DataSource.SYNTHETIC: p.feed},
    )  # fmt: skip
