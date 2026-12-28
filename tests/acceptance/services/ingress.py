"""The import service."""

from __future__ import annotations

from aadhi_ingress.main import OUTBOX, create_app
from aadhi_ingress.pg import PostgresStore
from aadhi_ingress.resolver import DataServiceResolver
from aadhi_ingress.signals.ports import HttpGatewayPorts
from aadhi_ingress.signals.service import SignalGateway

from . import Kit


async def start(kit: Kit) -> None:
    database = kit.db("ingress")
    ports = HttpGatewayPorts(
        kit.tokens("ingress"),
        data=kit.client("data"),
        research=kit.client("research"),
        control=kit.client("control"),
    )
    kit.platform.apps["ingress"] = create_app(
        token_verifier=kit.verifier(),
        store=PostgresStore(database),
        resolver=DataServiceResolver(kit.client("data")),
        signals=SignalGateway(database, ports),
    )
    kit.relay("ingress", database, OUTBOX, place=20)
