"""The ledger: books, positions, reports, notes, and what it tells the Passport."""

from __future__ import annotations

from aadhi_ledger.journal import ControlAudit
from aadhi_ledger.main import create_app
from aadhi_ledger.pg import PostgresStore
from aadhi_ledger.ports import CostAnalysisCharges, DataServiceMarket
from aadhi_ledger.reconcile import PassportDelivery
from aadhi_ledger.service import LedgerService
from aadhi_sdk.outbox import HttpDelivery, OutboxRelay, OutboxTable

from . import Kit


async def start(kit: Kit) -> None:
    book, tokens = (
        kit.closes(PostgresStore(kit.database.service_dsn("ledger"))),
        kit.tokens("ledger"),
    )
    market = DataServiceMarket(kit.client("data"))
    # The clock of the market: a contract ends in the books when it ends at the exchange.
    service = LedgerService(
        book, market, charges=CostAnalysisCharges(kit.client("tca")),
        clock=kit.platform.market_clock,
    )  # fmt: skip
    kit.platform.apps["ledger"] = create_app(
        token_verifier=kit.verifier(), store=book, market=market, service=service,
        audit=ControlAudit(tokens, kit.client("control")),
    )  # fmt: skip
    to_passport = PassportDelivery(
        HttpDelivery(kit.routes, tokens.token_for, kit.intakes),
        tokens.token_for, kit.client("passport"),
    )  # fmt: skip
    relay = OutboxRelay(
        book.database, to_passport, table=OutboxTable(order_by="seq"), topics=to_passport.topics
    )
    # After the order manager's, as on the server: the ledger compares an order with its
    # books once it has the order's state and fills, and tells the Passport.
    kit.add_relay("ledger", relay, place=50)
