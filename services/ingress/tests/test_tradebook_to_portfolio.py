"""From an uploaded tradebook to the portfolio, across services as they are deployed.

A person signs in to the real control service with a password and an authenticator, opens
a paper account and an imported account, and uploads a Zerodha tradebook to the import
service. The control and import services each store their events in their own PostgreSQL
outbox; the shared relay (``aadhi_sdk.outbox``, ADR 0023) delivers them to the ledger with
each service's own token; the ledger books them, and the person reads the portfolio.
Nothing here stands in for a token, a store or the delivery.
"""

from __future__ import annotations

import asyncio
import base64
import io
import itertools
import json
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_control import cli as control_cli
from aadhi_control import security
from aadhi_control.main import create_app as create_control_app
from aadhi_control.main import outbox_relay as control_relay
from aadhi_control.settings import Settings
from aadhi_data.main import create_app as create_data_app
from aadhi_ingress import main as ingress_main
from aadhi_ingress.pg import MIGRATIONS as INGRESS_MIGRATIONS
from aadhi_ingress.pg import PostgresStore as ImportStore
from aadhi_ingress.resolver import DataServiceResolver
from aadhi_ledger import pg as ledger_pg
from aadhi_ledger.main import create_app as create_ledger_app
from aadhi_ledger.ports import DataServiceMarket
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.outbox import ROUTES_ENV, HttpDelivery, OutboxRelay
from aadhi_sdk.tokens import JwksUrlKeySource, JwtTokenVerifier, ServiceTokenClient
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

pytestmark = [
    pytest.mark.req("V3-28.01", "V3-12.01", "V3-13.15", "V3-06.25"),
    pytest.mark.at("AT-21", "AT-07"),
]

D = Decimal
LEDGER_INTAKE = "http://ledger/internal/v1/ledger/events"
PASSWORD = "correct horse battery staple 42"
HEADER = "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id,order_execution_time"
# RELIANCE: buy 10 at 2331.50, buy 5 at 2400.00, sell 12 at 2450.25.
#   FIFO: 10 * (2450.25 - 2331.50) + 2 * (2450.25 - 2400.00) = 1187.50 + 100.50 = 1288.00
#   3 remain at 2400.00, cost 7200.00.
# INFY: buy 7 at 1502.35, cost 10516.45.
TRADEBOOK = f"""{HEADER}
RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,10,2331.5,75123456,1100000012345678,2026-11-03T09:20:15
RELIANCE,INE002A01018,2026-11-05,NSE,EQ,EQ,buy,false,5,2400,75123999,1100000012345999,2026-11-05T10:01:02
INFY,INE009A01021,2026-11-06,NSE,EQ,EQ,buy,false,7,1502.35,3300111,1730707200000000456,2026-11-06T09:45:00
RELIANCE,INE002A01018,2026-11-20,NSE,EQ,EQ,sell,false,12,2450.25,75200001,1100000012399999,2026-11-20T14:15:00
""".encode()
_keys = itertools.count(1)


def key() -> dict[str, str]:
    return {"Idempotency-Key": f"tradebook-run-{next(_keys):012d}"}


def money(value: dict[str, str] | None) -> Decimal:
    assert value is not None
    return D(value["amount"])


@dataclass
class Platform:
    control: httpx.AsyncClient
    ingress: httpx.AsyncClient
    ledger: httpx.AsyncClient
    relays: dict[str, OutboxRelay]
    database: testing.TestDatabase
    ledger_down: list[bool]
    clock: list[float]

    def code(self, secret: str) -> str:
        """The next authenticator code. Each is for a later 30-second step than the last,
        because the service refuses a step it has already seen."""
        self.clock[0] += security.TOTP_PERIOD_SECONDS
        raw = base64.b32decode(secret + "=" * (-len(secret) % 8))
        return security.totp_code(raw, int(self.clock[0] // security.TOTP_PERIOD_SECONDS))

    async def post(self, client: httpx.AsyncClient, path: str, **kwargs: Any) -> Any:
        response = await client.post(path, **kwargs)
        assert response.status_code in (200, 201), f"{path}: {response.status_code} {response.text}"
        return response.json()

    async def owner(self) -> tuple[str, str, dict[str, str]]:
        """An operator creates a workspace; its owner joins and enrols an authenticator.
        Returns the email, the authenticator secret and the signed-in headers."""
        email = f"owner-{secrets.token_hex(5)}@example.com"
        db = Database(self.database.service_dsn("control"), service="control", max_size=2)
        try:
            issued = await control_cli.create_workspace(
                db, name=f"Tradebook run {secrets.token_hex(4)}", kind="INDIVIDUAL",
                admin_email=email, invitation_ttl_seconds=600,
            )  # fmt: skip
        finally:
            await db.close()
        await self.post(
            self.control, "/v1/auth/invitations/accept",
            json={"invitation_token": issued.invitation_token, "display_name": "Owner", "password": PASSWORD},
        )  # fmt: skip
        first = await self.post(
            self.control, "/v1/auth/sign-in", json={"email": email, "password": PASSWORD}
        )
        enrol = await self.post(
            self.control, "/v1/auth/mfa/totp", json={"mfa_token": first["mfa_token"]}
        )
        confirmed = await self.post(
            self.control, "/v1/auth/mfa/totp/confirm",
            json={"mfa_token": first["mfa_token"], "code": self.code(enrol["secret"])},
        )  # fmt: skip
        token = confirmed["tokens"]["access_token"]
        return email, enrol["secret"], {"Authorization": f"Bearer {token}"}

    async def sign_in(self, email: str, secret: str) -> dict[str, str]:
        first = await self.post(
            self.control, "/v1/auth/sign-in", json={"email": email, "password": PASSWORD}
        )
        second = await self.post(
            self.control, "/v1/auth/mfa/verify",
            json={"mfa_token": first["mfa_token"], "code": self.code(secret)},
        )  # fmt: skip
        return {"Authorization": f"Bearer {second['access_token']}"}

    async def deliver(self) -> dict[str, int]:
        """One pass of every service's relay, as the running services do continuously."""
        return {name: (await relay.drain()).published for name, relay in self.relays.items()}

    async def read(self, me: dict[str, str], path: str, **params: str) -> Any:
        response = await self.ledger.get(path, headers=me, params=params)
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    db = testing.postgres().create_database()
    for service, directory in (
        ("control", control_cli.migrations_directory()),
        ("ingress", INGRESS_MIGRATIONS),
        ("ledger", ledger_pg.MIGRATIONS),
    ):
        asyncio.run(migrate(db.service_dsn(service), service=service, directory=directory))
    return db


@pytest.fixture
async def platform(
    database: testing.TestDatabase, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Platform]:
    import time

    clock = [time.time()]
    monkeypatch.setattr(security, "_clock", lambda: clock[0])
    routes = {
        topic: [LEDGER_INTAKE]
        for topic in ("account.opened/v1", "import.trade/v1", "import.applied/v1")
    }
    monkeypatch.setenv(ROUTES_ENV, json.dumps(routes))

    ingress_secret = secrets.token_urlsafe(32)
    import hashlib

    settings = Settings(
        signing_key=Ed25519PrivateKey.generate(),
        data_key=secrets.token_bytes(32),
        environment="test",
        database_url=database.service_dsn("control"),
        service_secret_hashes={"ingress": hashlib.sha256(ingress_secret.encode()).hexdigest()},
        password_time_cost=1,
        password_memory_kib=64,
    )
    control_app = create_control_app(settings)
    to_control = httpx.ASGITransport(app=control_app)

    def verifier() -> JwtTokenVerifier:
        source = JwksUrlKeySource("http://control/v1/auth/jwks", transport=to_control)
        return JwtTokenVerifier(source, issuer=settings.issuer)

    data_app = create_data_app(token_verifier=verifier())

    def data_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=data_app), base_url="http://data"
        )

    ledger_store = ledger_pg.PostgresStore(database.service_dsn("ledger"))
    ledger_app = create_ledger_app(
        token_verifier=verifier(), store=ledger_store, market=DataServiceMarket(data_client())
    )
    ledger_down = [False]
    to_ledger = httpx.ASGITransport(app=ledger_app)

    async def gate(request: httpx.Request) -> None:
        if ledger_down[0]:
            raise httpx.ConnectError("the ledger is down", request=request)

    def ledger_client() -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=to_ledger, base_url="http://ledger", event_hooks={"request": [gate]}
        )

    import_db = Database(database.service_dsn("ingress"), service="ingress")
    import_store = ImportStore(import_db)
    ingress_app = ingress_main.create_app(
        token_verifier=verifier(), store=import_store, resolver=DataServiceResolver(data_client())
    )
    ingress_tokens = ServiceTokenClient(
        "http://control", service="ingress", secret=ingress_secret, transport=to_control
    )
    delivery = HttpDelivery(routes, ingress_tokens.token_for, ledger_client())
    control_state = control_app.state.control
    from_control = control_relay(control_state, client=ledger_client())
    assert from_control is not None
    relays = {
        "control": from_control,
        "ingress": OutboxRelay(
            import_db, delivery, table=ingress_main.OUTBOX, topics=delivery.topics
        ),
    }
    clients = [
        httpx.AsyncClient(transport=to_control, base_url="http://control"),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=ingress_app), base_url="http://ingress"),
        ledger_client(),
    ]  # fmt: skip
    try:
        yield Platform(*clients, relays, database, ledger_down, clock)
    finally:
        for client in clients:
            await client.aclose()
        await import_store.close()
        await ledger_store.close()
        if control_state.database is not None:
            await control_state.database.close()


async def test_an_uploaded_tradebook_reaches_the_portfolio(platform: Platform) -> None:
    email, secret, me = await platform.owner()
    paper = await platform.post(
        platform.control, "/v1/accounts", headers=me | key(),
        json={"name": "Practice", "kind": "PAPER", "base_currency": "INR",
              "starting_cash": {"amount": "500000.00", "currency": "INR"}},
    )  # fmt: skip
    imported = await platform.post(
        platform.control, "/v1/accounts", headers=me | key(),
        json={"name": "My Zerodha history", "kind": "IMPORTED", "base_currency": "INR"},
    )  # fmt: skip
    # New accounts are in the token from the next sign-in.
    me = await platform.sign_in(email, secret)

    uploaded = await platform.post(
        platform.ingress, "/v1/imports", headers=me | key(),
        data={"account_id": imported["account_id"], "source": "ZERODHA_TRADEBOOK_CSV"},
        files={"file": ("tradebook.csv", io.BytesIO(TRADEBOOK))},
    )  # fmt: skip
    assert uploaded["counts"]["rows_new"] == 4, uploaded
    await platform.post(
        platform.ingress, f"/v1/imports/{uploaded['import_id']}/confirm", headers=me | key()
    )

    # Nothing has been delivered yet, so the ledger knows nothing.
    empty = await platform.ledger.get(f"/v1/accounts/{paper['account_id']}/portfolio", headers=me)
    assert empty.status_code == 404 or money(empty.json()["equity"]) == 0

    # The ledger is down for the first attempt: nothing is lost, everything waits.
    platform.ledger_down[0] = True
    assert await platform.deliver() == {"control": 0, "ingress": 0}
    platform.ledger_down[0] = False
    sent = await platform.deliver()
    assert sent == {"control": 2, "ingress": 5}, "two accounts; four trades and the import"
    assert await platform.deliver() == {"control": 0, "ingress": 0}, "nothing is sent twice"

    practice = await platform.read(me, f"/v1/accounts/{paper['account_id']}/portfolio")
    assert [(c["amount"], c["currency"]) for c in practice["cash"]] == [("500000.00", "INR")]
    assert money(practice["equity"]) == D("500000.00") and practice["simulated"] is True

    history = await platform.read(me, f"/v1/accounts/{imported['account_id']}/portfolio")
    assert money(history["realized_pnl"]) == D("1288.00")
    assert money(history["positions_cost"]) == D("17716.45")
    assert history["open_positions"] == 2
    assert history["simulated"] is False and history["source_confidence"] == "USER_IMPORTED"
    assert history["cash_tracked"] is False, "a broker's cash balance is never inferred"

    positions = await platform.read(
        me, f"/v1/accounts/{imported['account_id']}/positions", include_closed="true"
    )
    held = sorted((p["quantity"], money(p["cost_basis"])) for p in positions["items"])
    assert held == [("3", D("7200")), ("7", D("10516.45"))]

    # Uploading the same file again books nothing more.
    again = await platform.post(
        platform.ingress, "/v1/imports", headers=me | key(),
        data={"account_id": imported["account_id"], "source": "ZERODHA_TRADEBOOK_CSV"},
        files={"file": ("tradebook.csv", io.BytesIO(TRADEBOOK))},
    )  # fmt: skip
    assert again["counts"]["rows_new"] == 0 and again["counts"]["rows_duplicate"] == 4
    await platform.deliver()
    after = await platform.read(me, f"/v1/accounts/{imported['account_id']}/portfolio")
    assert {**after, "as_of": None} == {**history, "as_of": None}

    # Another workspace sees none of it.
    _, _, stranger = await platform.owner()
    theirs = await platform.ledger.get(
        f"/v1/accounts/{imported['account_id']}/portfolio", headers=stranger
    )
    assert theirs.status_code == 404
    with psycopg.connect(platform.database.admin_dsn) as conn:
        owed = conn.execute(
            "SELECT (SELECT count(*) FROM control.outbox WHERE published_at IS NULL "
            "AND topic = 'account.opened/v1'), "
            "(SELECT count(*) FROM ingress.outbox WHERE published_at IS NULL)"
        ).fetchone()
    assert owed == (0, 0), "every routed event was delivered and marked"
