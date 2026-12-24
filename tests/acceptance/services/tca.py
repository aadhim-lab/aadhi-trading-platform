"""Cost analysis. Its events tell VORO's cost learning what each fill cost."""

from __future__ import annotations

from aadhi_sdk.outbox import OutboxTable
from aadhi_tca.main import create_app
from aadhi_tca.pg import PostgresStore
from aadhi_tca.ports import DataServiceMarket

from . import Kit


async def start(kit: Kit) -> None:
    costs = kit.closes(PostgresStore(kit.database.service_dsn("tca")))
    kit.platform.apps["tca"] = create_app(
        token_verifier=kit.verifier(), store=costs, market=DataServiceMarket(kit.client("data"))
    )
    kit.relay("tca", costs.database, OutboxTable(order_by="seq"), place=60)
