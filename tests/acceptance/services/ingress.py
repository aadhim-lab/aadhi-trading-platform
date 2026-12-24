"""The import service."""

from __future__ import annotations

from aadhi_ingress.main import OUTBOX, create_app
from aadhi_ingress.pg import PostgresStore
from aadhi_ingress.resolver import DataServiceResolver

from . import Kit


async def start(kit: Kit) -> None:
    database = kit.db("ingress")
    kit.platform.apps["ingress"] = create_app(
        token_verifier=kit.verifier(),
        store=PostgresStore(database),
        resolver=DataServiceResolver(kit.client("data")),
    )
    kit.relay("ingress", database, OUTBOX, place=20)
