"""The merged services running together, for the acceptance tests.

Every service is its real application on its own PostgreSQL schema and role. The control
service signs every token: people come in through an invitation, a password and an
authenticator, and services with their own secret. The services call each other over HTTP
and deliver their events through the real relay. Only the network is replaced (requests go
straight to the application), the clock of the market can be moved, and the simulated price
feed can be told to misbehave.

``Platform.call`` finds the method, path and service of an operation in the contract, so a
test names operations and never URLs. ``Workspace.exercise`` performs every operation the
services implement once, successfully, and keeps the requests: the isolation and
permission tests send those same requests again as somebody else.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import itertools
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import yaml
from aadhi_adapter_paper.venue import PaperVenue
from aadhi_assistant.evidence import READS as ASSISTANT_READS
from aadhi_assistant.main import create_app as assistant_app
from aadhi_assistant.pg import PostgresStore as RunStore
from aadhi_assistant.providers import Provider, RulesProvider
from aadhi_assistant.settings import GatewaySettings
from aadhi_contracts import models, operations
from aadhi_control import cli as control_cli
from aadhi_control import security
from aadhi_control.main import create_app as control_app
from aadhi_control.main import outbox_relay as control_relay
from aadhi_control.settings import Settings
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app as data_app
from aadhi_data.registry import PostgresRegistry
from aadhi_data.synthetic import SyntheticFeed
from aadhi_data.synthetic.faults import FaultyFeed
from aadhi_ingress import main as ingress_main
from aadhi_ingress.pg import PostgresStore as ImportStore
from aadhi_ingress.resolver import DataServiceResolver
from aadhi_ledger.journal import ControlAudit
from aadhi_ledger.main import create_app as ledger_app
from aadhi_ledger.pg import PostgresStore as BookStore
from aadhi_ledger.ports import DataServiceMarket
from aadhi_ledger.reconcile import PassportDelivery
from aadhi_oms.bots.core import Bots
from aadhi_oms.bots.ports import HttpPrices, HttpStrategies
from aadhi_oms.main import OUTBOX as ORDER_OUTBOX
from aadhi_oms.main import create_app as oms_app
from aadhi_oms.orders import worker as order_worker
from aadhi_oms.orders.core import Oms
from aadhi_oms.orders.ports import HttpMarket, HttpPassport, HttpRisk
from aadhi_passport import keys as passport_keys
from aadhi_passport.keyhistory import reconcile
from aadhi_passport.main import create_app as passport_app
from aadhi_passport.pgstore import PostgresPassportStore
from aadhi_replay.main import create_app as replay_app
from aadhi_replay.pgstore import PostgresReplayStore
from aadhi_replay.ports import HttpPassportReader
from aadhi_replay.service import ReplayService
from aadhi_research.backtest.data import HttpMarketData
from aadhi_research.main import create_app as research_app
from aadhi_research.strategy.pgstore import PostgresResearchStore
from aadhi_research.voro.calibration import CalibrationService, PostgresCalibrationStore
from aadhi_research.voro.pgstore import PostgresCandidateStore
from aadhi_research.voro.ports import HttpMarketPort, HttpPassportPort
from aadhi_research.voro.service import VoroService
from aadhi_risk.context import Risk
from aadhi_risk.main import OUTBOX as RISK_OUTBOX
from aadhi_risk.main import create_app as risk_app
from aadhi_risk.ports import HttpDecisionRecord, HttpMarketView, HttpPortfolioView
from aadhi_risk.signing import HaltSigner
from aadhi_risk.testing import limits, make_intent
from aadhi_sdk import canonical, conformance, testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Rounding, quantize_to_step
from aadhi_sdk.outbox import ROUTES_ENV, HttpDelivery, OutboxRelay, OutboxTable
from aadhi_sdk.tokens import JwksUrlKeySource, JwtTokenVerifier, ServiceTokenClient
from aadhi_tca.main import create_app as tca_app
from aadhi_tca.pg import PostgresStore as CostStore
from aadhi_tca.ports import DataServiceMarket as CostMarket
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI

log = logging.getLogger("aadhi.acceptance")
REPO = Path(__file__).resolve().parents[2]
SERVICES = (
    "assistant", "control", "data", "ingress", "ledger", "oms", "passport", "replay", "research", "risk", "tca",
)  # fmt: skip
SERVER = REPO / "platform/compose/docker-compose.server.yml"


def event_routes() -> dict[str, list[str]]:
    """Which service receives which event: the table the server is deployed with."""
    common = yaml.safe_load(SERVER.read_text(encoding="utf-8"))["x-service-env"]
    routes: dict[str, list[str]] = json.loads(common[ROUTES_ENV])
    return routes


PASSWORD = "correct horse battery staple 42"
R = models.Role

_BY_ID = {operation.operation_id: operation for operation in operations.OPERATIONS}
_numbers = itertools.count(1)


def tradebook(quantity: int = 10, reference: int | None = None) -> bytes:
    """A small Zerodha tradebook with trade numbers no other file has."""
    n = reference or next(_numbers)
    return (
        "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,"
        "trade_id,order_id,order_execution_time\n"
        f"RELIANCE,INE002A01018,2026-11-03,NSE,EQ,EQ,buy,false,{quantity},2331.5,"
        f"7{n:07d},11{n:014d},2026-11-03T09:20:15\n"
    ).encode()


@dataclass
class Caller:
    """Someone with a token: a person, or a platform service acting for one tenant."""

    token: str
    tenant_id: str
    user_id: str = ""
    email: str = ""
    totp_secret: str = ""
    refresh_token: str = ""

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


@dataclass(frozen=True)
class Sent:
    """One request that was accepted, kept so it can be sent again by somebody else."""

    operation: operations.Operation
    path: str
    params: Mapping[str, str] | None
    json: Any
    data: Mapping[str, str] | None
    file: bytes | None
    headers: Mapping[str, str] | None = None

    def with_ids(self, swap: Mapping[str, str]) -> Sent:
        """The same request about other objects."""

        def change(value: Any) -> Any:
            if value is None:
                return None
            text = json.dumps(value)
            for old, new in swap.items():
                text = text.replace(old, new)
            return json.loads(text)

        return replace(
            self, path=change(self.path), params=change(self.params), json=change(self.json),
            data=change(self.data),
        )  # fmt: skip

    def mentions(self, ids: set[str]) -> bool:
        text = json.dumps([self.path, self.params, self.json, self.data])
        return any(i in text for i in ids)


class Feed(FaultyFeed):
    """The simulated price feed, with faults on request: ``then`` scripts whole calls, and
    an instrument in ``silent`` stops being quoted while the others go on."""

    def __init__(self, inner: Any) -> None:
        super().__init__(inner)
        self.silent: set[str] = set()
        self._moved: dict[str, Decimal] = {}

    def move(self, instrument_id: str, factor: Decimal) -> None:
        """From now on the price of an instrument is ``factor`` times what it would be."""
        self._moved[instrument_id] = factor

    async def get_quotes(self, instrument_ids: Sequence[str]) -> Sequence[models.Quote]:
        quotes = await super().get_quotes(instrument_ids)
        return [self._scaled(q) for q in quotes if q.instrument_id not in self.silent]

    def _scaled(self, quote: models.Quote) -> models.Quote:
        factor = self._moved.get(quote.instrument_id)
        if factor is None:
            return quote
        prices = {n: getattr(quote, n) for n in ("bid", "ask", "last")}
        return quote.model_copy(
            update={n: (p * factor).quantize(p) for n, p in prices.items() if p is not None}
        )


class _Route(httpx.AsyncBaseTransport):
    """To whichever application runs as ``service`` when the request is made, so a restarted
    service keeps its callers. Without a service the host name of the request says which."""

    def __init__(self, platform: Platform, service: str | None = None) -> None:
        self._platform, self._service = platform, service

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        service = self._service or request.url.host
        if service in self._platform.down:
            raise httpx.ConnectError(f"{service} cannot be reached")
        app = self._platform.apps[service]
        target = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        return await target.handle_async_request(request)


class Platform:
    feed: Feed
    venue: PaperVenue
    oms: Oms
    passport_keys: dict[str, Any]
    restart_passport: Callable[[dict[str, Any]], Awaitable[None]]
    restart_oms: Callable[[], Awaitable[None]]
    restart_assistant: Callable[..., Awaitable[None]]

    def __init__(self, database: testing.TestDatabase, wall: list[float]) -> None:
        self.database = database
        self.wall = wall
        self.market_shift = timedelta(0)
        self.apps: dict[str, FastAPI] = {}
        self.http: dict[str, httpx.AsyncClient] = {}
        self.service_secrets = {name: secrets.token_urlsafe(32) for name in SERVICES}
        self.relays: dict[str, OutboxRelay] = {}
        self.deliveries: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        """What was sent to each service's event intake: the bearer token used, and the body."""
        self.record: list[Sent] | None = None
        self.down: set[str] = set()
        self.assistant_requests: list[tuple[str, str, str]] = []
        """Services nobody can reach at the moment."""

    # -- clocks ----------------------------------------------------------------------

    def market_clock(self) -> datetime:
        return datetime.now(UTC) + self.market_shift

    def advance(self, **delta: float) -> None:
        self.market_shift += timedelta(**delta)

    def code(self, secret: str) -> str:
        """The next authenticator code, one 30-second step after the last, because the
        control service refuses a step it has already seen."""
        self.wall[0] += security.TOTP_PERIOD_SECONDS
        raw = base64.b32decode(secret + "=" * (-len(secret) % 8))
        return security.totp_code(raw, int(self.wall[0] // security.TOTP_PERIOD_SECONDS))

    # -- requests --------------------------------------------------------------------

    def implemented(self, *, public: bool = False) -> set[str]:
        """The operations the running services serve; without the ones that need no token."""
        return {
            operation.operation_id
            for service, app in self.apps.items()
            for operation in conformance.implemented_operations(app, service)
            if public or not operation.public
        }

    async def send(
        self, sent: Sent, who: Caller | None, headers: Mapping[str, str] | None = None
    ) -> httpx.Response:
        every = {**(sent.headers or {}), **(who.headers if who else {}), **(headers or {})}
        if sent.operation.idempotency_key or sent.operation.internal:
            every.setdefault("Idempotency-Key", f"acceptance-{secrets.token_hex(12)}")
        files = {"file": ("tradebook.csv", io.BytesIO(sent.file))} if sent.file else None
        return await self.http[sent.operation.owner].request(
            sent.operation.method, sent.path, params=sent.params, json=sent.json,
            data=sent.data, files=files, headers=every,
        )  # fmt: skip

    async def ask(
        self,
        operation_id: str,
        who: Caller | None,
        *,
        json: Any = None,
        params: Mapping[str, str] | None = None,
        data: Mapping[str, str] | None = None,
        file: bytes | None = None,
        headers: Mapping[str, str] | None = None,
        **path: str,
    ) -> httpx.Response:
        operation = _BY_ID[operation_id]
        sent = Sent(operation, operation.path.format(**path), params, json, data, file, headers)
        response = await self.send(sent, who)
        if self.record is not None and response.is_success:
            self.record.append(sent)
        return response

    async def call(self, operation_id: str, who: Caller | None, **kwargs: Any) -> Any:
        """``ask``, and it must succeed."""
        response = await self.ask(operation_id, who, **kwargs)
        assert response.is_success, f"{operation_id}: {response.status_code} {response.text}"
        return response.json() if "json" in response.headers.get("content-type", "") else response

    # -- people and services ---------------------------------------------------------

    async def workspace(self, kind: str = "ORGANIZATION") -> Caller:
        """A platform operator creates a workspace; its first person joins and signs in."""
        email = f"{secrets.token_hex(6)}@example.com"
        db = Database(self.database.service_dsn("control"), service="control", max_size=2)
        try:
            issued = await control_cli.create_workspace(
                db, name=f"Workspace {secrets.token_hex(4)}", kind=kind, admin_email=email,
                invitation_ttl_seconds=600,
            )  # fmt: skip
        finally:
            await db.close()
        return await self.join(issued.invitation_token, email)

    async def join(self, invitation_token: str, email: str) -> Caller:
        user = await self.call(
            "acceptInvitation", None,
            json={"invitation_token": invitation_token, "display_name": "Test Person", "password": PASSWORD},
        )  # fmt: skip
        first = await self.call("signIn", None, json={"email": email, "password": PASSWORD})
        assert first["status"] == "MFA_ENROLMENT_REQUIRED"
        mfa = {"mfa_token": first["mfa_token"]}
        enrol = await self.call("startTotpEnrolment", None, json=mfa)
        done = await self.call(
            "confirmTotpEnrolment", None, json={**mfa, "code": self.code(enrol["secret"])}
        )
        tokens = done["tokens"]
        me = await self.call(
            "getMe", Caller(tokens["access_token"], "")
        )  # the tenant is what the token says, never something the test chose
        return Caller(
            tokens["access_token"], me["tenant"]["tenant_id"], user["user_id"], email,
            enrol["secret"], tokens["refresh_token"],
        )  # fmt: skip

    async def sign_in(self, person: Caller) -> Caller:
        """Sign in again. Changed roles and accounts are in the new token."""
        first = await self.call("signIn", None, json={"email": person.email, "password": PASSWORD})
        tokens = await self.call(
            "verifyMfa", None,
            json={"mfa_token": first["mfa_token"], "code": self.code(person.totp_secret)},
        )  # fmt: skip
        person.token, person.refresh_token = tokens["access_token"], tokens["refresh_token"]
        return person

    async def step_up(self, person: Caller) -> Caller:
        await self.call("stepUp", person, json={"code": self.code(person.totp_secret)})
        return person

    async def member(
        self, admin: Caller, *roles: models.Role, accounts: tuple[str, ...] = ()
    ) -> Caller:
        """A colleague: invited, signed in, and given these accounts by the administrator."""
        email = f"{secrets.token_hex(6)}@example.com"
        await self.step_up(admin)
        invited = await self.call(
            "createInvitation", admin, json={"email": email, "roles": [r.value for r in roles]}
        )
        person = await self.join(invited["invitation_token"], email)
        if accounts:
            await self.call(
                "replaceMemberAccounts", admin, user_id=person.user_id,
                json={"account_ids": list(accounts)},
            )  # fmt: skip
            await self.sign_in(person)
        return person

    async def service(self, name: str, tenant_id: str) -> Caller:
        """A platform service with the token the control service gives it for one tenant."""
        issued = await self.call(
            "issueServiceToken", None,
            json={"service": name, "service_secret": self.service_secrets[name], "tenant_id": tenant_id},
        )  # fmt: skip
        return Caller(issued["access_token"], tenant_id)

    # -- events and data -------------------------------------------------------------

    async def work(self) -> None:
        """One pass of the order manager's worker. The running service logs a pass that
        fails and makes the next one."""
        try:
            await order_worker.pump(self.oms)
        except Exception:
            log.exception("order manager worker pass failed")

    async def deliver(self) -> int:
        """One pass of the order manager's worker and of every relay, as the running
        services make continuously."""
        await self.work()
        published = 0
        for name, relay in self.relays.items():
            try:
                published += (await relay.drain()).published
            except Exception:  # the running relay logs it and tries again
                log.exception("a relay pass of %s failed", name)
        return published

    def sql(self, query: str, params: Any = None) -> list[tuple[Any, ...]]:
        """The data as the database owner sees it, past every service."""
        with psycopg.connect(self.database.admin_dsn, autocommit=True) as conn:
            cursor = conn.execute(query, params)  # type: ignore[arg-type]
            return cursor.fetchall() if cursor.description else []

    def tenant_tables(self) -> list[tuple[str, str]]:
        """Every table that has a tenant_id, in every service's schema."""
        return [
            (str(schema), str(table))
            for schema, table in self.sql(
                "SELECT c.table_schema, c.table_name FROM information_schema.columns c "
                "JOIN information_schema.tables t USING (table_schema, table_name) "
                "WHERE c.column_name = 'tenant_id' AND t.table_type = 'BASE TABLE' "
                "AND c.table_schema = ANY(%s) ORDER BY 1, 2",
                [list(SERVICES)],
            )
        ]

    def everything_of(
        self, tenant_id: str, about: set[str] | None = None
    ) -> dict[str, tuple[int, str]]:
        """Row count and hash of a tenant's rows, per table (only the rows that name one of
        ``about``, if given): equal only if none of them changed."""
        words = [f"%{i}%" for i in about] if about is not None else ["%"]
        found = {}
        for schema, table in self.tenant_tables():
            [(count, digest)] = self.sql(
                f"SELECT count(*), coalesce(md5(string_agg(t::text, '|' ORDER BY t::text)), '') "
                f'FROM "{schema}"."{table}" t WHERE tenant_id = %s '
                "AND t::text LIKE ANY(%s)",
                [tenant_id, words],
            )
            found[f"{schema}.{table}"] = (int(count), str(digest))
        return found


@asynccontextmanager
async def running(database: testing.TestDatabase, monkeypatch: Any) -> AsyncIterator[Platform]:
    """Start every service against ``database`` and stop them afterwards."""
    wall = [time.time()]
    monkeypatch.setattr(security, "_clock", lambda: wall[0])
    routes = event_routes()
    monkeypatch.setenv(ROUTES_ENV, json.dumps(routes))
    p = Platform(database, wall)
    hashes = {n: hashlib.sha256(s.encode()).hexdigest() for n, s in p.service_secrets.items()}
    settings = Settings(
        signing_key=Ed25519PrivateKey.generate(), data_key=secrets.token_bytes(32),
        environment="test", database_url=database.service_dsn("control"),
        service_secret_hashes=hashes, password_time_cost=1, password_memory_kib=64,
    )  # fmt: skip
    p.apps["control"] = control_app(settings)
    to_control = _Route(p, "control")
    clients: list[httpx.AsyncClient] = []

    def verifier() -> JwtTokenVerifier:
        source = JwksUrlKeySource("http://control/v1/auth/jwks", transport=to_control)
        return JwtTokenVerifier(source, issuer=settings.issuer)

    def client(service: str, **options: Any) -> httpx.AsyncClient:
        made = httpx.AsyncClient(
            transport=_Route(p, service),
            base_url=f"http://{service}", **options,
        )  # fmt: skip
        clients.append(made)
        return made

    def tokens(service: str) -> ServiceTokenClient:
        return ServiceTokenClient(
            "http://control", service=service, secret=p.service_secrets[service],
            transport=to_control,
        )  # fmt: skip

    def db(service: str) -> Database:
        return Database(database.service_dsn(service), service=service, max_size=4)

    master = load_seed()
    p.feed = Feed(SyntheticFeed(master, clock=p.market_clock))
    registry = PostgresRegistry(db("data"))
    p.apps["data"] = data_app(
        token_verifier=verifier(), master=master, registry=registry, clock=p.market_clock,
        feeds={models.DataSource.SYNTHETIC: p.feed},
    )  # fmt: skip

    import_db = db("ingress")
    imports = ImportStore(import_db)
    p.apps["ingress"] = ingress_main.create_app(
        token_verifier=verifier(), store=imports, resolver=DataServiceResolver(client("data"))
    )
    book = BookStore(database.service_dsn("ledger"))
    p.apps["ledger"] = ledger_app(
        token_verifier=verifier(),
        store=book,
        market=DataServiceMarket(client("data")),
        audit=ControlAudit(tokens("ledger"), client("control")),
    )
    evidence = PostgresPassportStore(db("passport"))

    async def start_passport(key_file: dict[str, Any]) -> None:
        signing_key, ring = passport_keys.parse_key_file(key_file)
        await reconcile(evidence.database, ring, clock=p.market_clock)
        p.passport_keys = key_file
        p.apps["passport"] = passport_app(
            store=evidence,
            signing_key=signing_key,
            keys=ring,
            token_verifier=verifier(),
            clock=p.market_clock,
        )

    p.restart_passport = start_passport
    await p.restart_passport(passport_keys.new_key_file())
    candidates = PostgresCandidateStore(db("research"))
    p.apps["research"] = research_app(
        voro=VoroService(
            candidates,
            HttpPassportPort(client("passport"), tokens("research").token_for),
            market=HttpMarketPort(client("data"), tokens("research").token_for),
            clock=p.market_clock,
        ),
        calibrations=CalibrationService(
            PostgresCalibrationStore(candidates.database),
            HttpMarketPort(client("data"), tokens("research").token_for),
            clock=p.market_clock,
        ),
        store=PostgresResearchStore(candidates.database),
        market=HttpMarketData("http://data", transport=_Route(p, "data")),
        token_verifier=verifier(),
    )
    jobs = PostgresReplayStore(db("replay"))
    p.apps["replay"] = replay_app(
        replay=ReplayService(
            jobs, HttpPassportReader(client("passport"), tokens("replay").token_for)
        ),
        token_verifier=verifier(),
    )
    risk_db = db("risk")
    p.apps["risk"] = risk_app(
        Risk(
            database=risk_db,
            market=HttpMarketView(
                "http://data", tokens("risk"), transport=_Route(p, "data")
            ),
            portfolio=HttpPortfolioView(
                "http://ledger", tokens("risk"), transport=_Route(p, "ledger")
            ),
            signer=HaltSigner.ephemeral(), verifier=verifier(), clock=p.market_clock,
            record=HttpDecisionRecord(
                "http://passport", tokens("risk"), transport=_Route(p, "passport")
            ),
        )
    )  # fmt: skip
    costs = CostStore(database.service_dsn("tca"))
    p.apps["tca"] = tca_app(
        token_verifier=verifier(), store=costs, market=CostMarket(client("data"))
    )
    order_db = db("oms")
    quotes = HttpMarket("http://data", tokens("oms"), transport=_Route(p, "data"))
    p.venue = PaperVenue(quotes.quote, clock=p.market_clock)

    async def start_oms() -> None:
        """A new process: nothing but its database, and the venue, which runs elsewhere."""
        p.oms = Oms(
            database=order_db, venue=p.venue, verifier=verifier(), clock=p.market_clock,
            risk=HttpRisk("http://risk", tokens("oms"), transport=_Route(p, "risk")),
            passport=HttpPassport("http://passport", tokens("oms"), transport=_Route(p, "passport")),
        )  # fmt: skip
        bots = Bots(
            p.oms,
            strategies=HttpStrategies("http://research", tokens("oms"), transport=_Route(p, "research")),
            prices=HttpPrices("http://data", tokens("oms"), transport=_Route(p, "data")),
        )  # fmt: skip
        p.apps["oms"] = oms_app(p.oms, bots)
        await order_worker.recover(p.oms)

    p.restart_oms = start_oms
    await p.restart_oms()
    runs = RunStore(db("assistant"))
    read_by_assistant = sorted({_BY_ID[name].owner for name in ASSISTANT_READS})

    async def seen_from_assistant(request: httpx.Request) -> None:
        p.assistant_requests.append(
            (request.method, request.url.host, request.headers.get("authorization", ""))
        )

    reads = {
        owner: client(owner, event_hooks={"request": [seen_from_assistant]})
        for owner in read_by_assistant
    }

    async def start_assistant(
        provider: Provider | None = None, settings: GatewaySettings | None = None
    ) -> None:
        """The assistant as it is deployed without a provider account, unless a test gives
        it a model of its own. It is handed no service token and no way to get one."""
        p.apps["assistant"] = assistant_app(
            store=runs, provider=provider or RulesProvider(), clients=reads,
            settings=settings or GatewaySettings(None, "No outside model is configured."),
            token_verifier=verifier(),
        )  # fmt: skip

    p.restart_assistant = start_assistant
    await p.restart_assistant()
    p.http = {service: client(service) for service in p.apps}

    async def seen(request: httpx.Request) -> None:
        token = request.headers["authorization"].removeprefix("Bearer ")
        received = p.deliveries.setdefault(request.url.host, [])
        received.append((token, json.loads(request.content)))

    intakes = httpx.AsyncClient(transport=_Route(p), event_hooks={"request": [seen]})
    clients.append(intakes)
    from_control = control_relay(p.apps["control"].state.control, client=intakes)
    assert from_control is not None

    def relay(service: str, store: Database, table: OutboxTable) -> OutboxRelay:
        delivery = HttpDelivery(routes, tokens(service).token_for, intakes)
        return OutboxRelay(store, delivery, table=table, topics=delivery.topics)

    to_passport = PassportDelivery(
        HttpDelivery(routes, tokens("ledger").token_for, intakes),
        tokens("ledger").token_for, client("passport"),
    )  # fmt: skip
    p.relays = {
        "control": from_control,
        "ingress": relay("ingress", import_db, ingress_main.OUTBOX),
        "oms": relay("oms", order_db, ORDER_OUTBOX),
        "risk": relay("risk", risk_db, RISK_OUTBOX),
        # After the order manager's, as on the server: the ledger compares an order with
        # its books once it has the order's state and fills, and tells the Passport.
        "ledger": OutboxRelay(
            book.database,
            to_passport,
            table=OutboxTable(order_by="seq"),
            topics=to_passport.topics,
        ),
        # Cost analysis tells VORO's cost learning what each fill cost.
        "tca": relay("tca", costs.database, OutboxTable(order_by="seq")),
    }
    try:
        yield p
    finally:
        for made in clients:
            await made.aclose()
        for store in (
            registry,
            imports,
            book,
            evidence,
            candidates,
            jobs,
            risk_db,
            order_db,
            costs,
            runs,
        ):
            await store.close()
        control_db = p.apps["control"].state.control.database
        if control_db is not None:
            await control_db.close()


async def migrated(database: testing.TestDatabase) -> testing.TestDatabase:
    """Every service's tables, each made by the service's own role."""
    for service in SERVICES:
        directory = REPO / "services" / service / "migrations"
        await migrate(database.service_dsn(service), service=service, directory=directory)
    return database


@dataclass
class Workspace:
    """One organisation in full use."""

    platform: Platform
    admin: Caller
    officer: Caller
    manager: Caller
    account: str = ""
    imported: str = ""
    instrument: str = ""
    ids: set[str] = field(default_factory=set)
    """Every ID that belongs to this workspace."""
    account_ids: set[str] = field(default_factory=set)
    """The IDs that belong to the manager's accounts, the accounts themselves included."""
    sent: list[Sent] = field(default_factory=list)
    twins: dict[str, str] = field(default_factory=dict)
    """For each object ``exercise`` used up, a second one that can still be changed."""

    @classmethod
    async def create(cls, platform: Platform) -> Workspace:
        admin = await platform.workspace()
        officer = await platform.member(admin, R.RISK_OFFICER)
        manager = await platform.member(admin, R.PORTFOLIO_MANAGER)
        me = cls(platform, admin, officer, manager)
        me.ids |= {admin.tenant_id, admin.user_id, officer.user_id, manager.user_id}
        return me

    @property
    def tenant_id(self) -> str:
        return self.admin.tenant_id

    async def open_accounts(self) -> Workspace:
        """A paper account with simulated cash and limits, and an account for imports."""
        p = self.platform
        paper = await p.call(
            "createAccount", self.manager,
            json={"name": "Practice", "kind": "PAPER", "base_currency": "INR",
                  "starting_cash": {"amount": "500000.00", "currency": "INR"}},
        )  # fmt: skip
        history = await p.call(
            "createAccount",
            self.manager,
            json={"name": "My broker history", "kind": "IMPORTED", "base_currency": "INR"},
        )
        self.account, self.imported = paper["account_id"], history["account_id"]
        self.account_ids |= {self.account, self.imported}
        self.ids |= self.account_ids
        await p.sign_in(self.manager)
        await p.deliver()
        found = await p.call(
            "listInstruments", self.manager, params={"q": "BTCINR", "venue": "SIM"}
        )
        self.instrument = found["items"][0]["instrument_id"]  # its market never closes
        await self.set_limits(self.account)
        return self

    async def set_limits(self, account: str, **changes: Any) -> None:
        await self.platform.call(
            "updateRiskPolicy", self.officer, account_id=account, json=limits(**changes),
            headers={"If-Match": '"0"'},
        )  # fmt: skip

    async def another_account(self) -> str:
        """One more funded paper account with limits."""
        p = self.platform
        made = await p.call(
            "createAccount", self.manager,
            json={"name": f"Practice {secrets.token_hex(3)}", "kind": "PAPER", "base_currency": "INR",
                  "starting_cash": {"amount": "500000.00", "currency": "INR"}},
        )  # fmt: skip
        await p.sign_in(self.manager)
        await p.deliver()
        await self.set_limits(made["account_id"])
        return str(made["account_id"])

    async def intent(self, **fields: Any) -> dict[str, Any]:
        """A small order the limits allow, priced at the current simulated quote."""
        p = self.platform
        quote = await p.call("getQuotes", self.manager, params={"instrument_ids": self.instrument})
        price = quote["items"][0]["ask"]
        terms = await p.call("getInstrument", self.manager, instrument_id=self.instrument)
        wanted = {
            "tenant_id": self.tenant_id, "account_id": self.account, "instrument_id": self.instrument,
            "now": p.market_clock(), "limit_price": price, "quantity": str(10 * Decimal(terms["min_quantity"])),
        }  # fmt: skip
        return make_intent(**{**wanted, **fields}).to_wire()

    async def reserve(self, **fields: Any) -> dict[str, Any]:
        """Ask risk about one order, as the order manager does: the record of the decision
        is started first."""
        oms = await self.platform.service("oms", self.tenant_id)
        intent = await self.intent(**fields)
        await self.platform.call("appendPassportEvent", oms, json=self.candidate(intent))
        decision: dict[str, Any] = await self.platform.call("reserveRisk", oms, json=intent)
        self._own(intent["decision_id"])
        return decision

    @staticmethod
    def candidate(intent: dict[str, Any]) -> dict[str, Any]:
        """The first event of the record of an order placed by hand."""
        now = intent["decision_time"]
        body = {
            "candidate_id": new_id("candidate"), "decision_id": intent["decision_id"],
            "tenant_id": intent["tenant_id"], "account_scope": intent["account_id"],
            "strategy_version": "manual-order@1", "instrument_ids": [intent["instrument_id"]],
            "venue_ids": ["PAPER"], "side": intent["side"], "observation_time": now,
            "expiry_time": intent["expires_at"], "quantity": intent["quantity"],
            "policy_version": "manual-order", "eligibility_status": "UNKNOWN",
            "decision_code": "RECEIVED", "decision_reason": "MANUAL_OVERRIDE",
            "candidate_hash": "0" * 64, "trace_id": intent["intent_id"], "mode": "PAPER",
            "simulated": True,
        }  # fmt: skip
        draft = models.OpportunityCandidate.model_validate(body)
        digest = canonical.hash_excluding(draft, "candidate_hash")
        return {
            "decision_id": intent["decision_id"], "event_type": "CANDIDATE_ADMITTED",
            "event_time": now, "payload": draft.model_copy(update={"candidate_hash": digest}).to_wire(),
        }  # fmt: skip

    async def order(self, **fields: Any) -> dict[str, Any]:
        """What the manager's app sends for a small order: at the market, unless told."""
        terms = await self.platform.call(
            "getInstrument", self.manager, instrument_id=self.instrument
        )
        return {
            "account_id": self.account, "instrument_id": self.instrument, "side": "BUY",
            "type": "MARKET", "quantity": str(10 * Decimal(terms["min_quantity"])),
            "time_in_force": "DAY", "client_order_id": f"acceptance-{secrets.token_hex(8)}",
            **fields,
        }  # fmt: skip

    async def resting_order(self) -> dict[str, Any]:
        """An order below the market, which waits at the venue."""
        found = await self.platform.call(
            "getQuotes", self.manager, params={"instrument_ids": self.instrument}
        )
        quote = found["items"][0]
        terms = await self.platform.call(
            "getInstrument", self.manager, instrument_id=self.instrument
        )
        price = quantize_to_step(
            Decimal(quote["bid"]) * Decimal("0.99"), Decimal(terms["tick_size"]), Rounding.FLOOR
        )
        order: dict[str, Any] = await self.platform.call(
            "submitOrder", self.manager,
            json=await self.order(type="LIMIT", limit_price=str(price)),
        )  # fmt: skip
        assert order["state"] == "WORKING", order
        self._own(order["order_id"], order["intent"]["intent_id"], order["intent"]["decision_id"])
        return order

    async def opportunity(
        self, forecast: tuple[str, str, str] = ("0.995", "1.03", "1.05"), **fields: Any
    ) -> dict[str, Any]:
        """What the strategy runtime submits: a small buy at the current simulated price,
        with a forecast (low, expected, high, as multiples of it) that clears the costs."""
        p = self.platform
        now = p.market_clock()
        found = await p.call("getQuotes", self.manager, params={"instrument_ids": self.instrument})
        ask = Decimal(found["items"][0]["ask"])
        terms = await p.call("getInstrument", self.manager, instrument_id=self.instrument)

        def stamp(moment: datetime) -> str:
            return moment.isoformat().replace("+00:00", "Z")

        low, expected, high = (str((ask * Decimal(f)).quantize(Decimal("0.01"))) for f in forecast)
        return {
            "account_id": self.account, "strategy_version": "momentum@3",
            "instrument_id": self.instrument, "venue_id": "PAPER", "asset_class": "EQUITY",
            "side": "BUY", "quantity": str(10 * Decimal(terms["min_quantity"])), "currency": "INR",
            "forecast_range": {"low": low, "expected": expected, "high": high, "horizon_seconds": 3600},
            "confidence": "0.70", "eligibility_status": "ELIGIBLE", "observation_time": stamp(now),
            "expiry_time": stamp(now + timedelta(minutes=5)), "mode": "PAPER", **fields,
        }  # fmt: skip

    def _own(self, *ids: str, account: bool = True) -> None:
        self.ids.update(ids)
        if account:
            self.account_ids.update(ids)

    async def exercise(self, *, opened: bool = False) -> Workspace:
        """Every implemented operation that needs a token, once, successfully. An operation
        added to a service is added here, and is then covered by the isolation tests."""
        p = self.platform
        if not opened:
            await self.open_accounts()
        p.record = self.sent
        try:
            await self._administer()
            await self._look_at_markets()
            await self._keep_watch()
            await self._import_history()
            await self._research()
            await self._decide()
            await self._trade()
            await self._run_bots()
            await self._control_risk()  # ends with the account halted
            await self._see_alerts()
            await self._ask_the_assistant()
        finally:
            p.record = None
        await p.deliver()
        return self

    async def _administer(self) -> None:
        p, admin = self.platform, self.admin
        for name in (
            "getMe",
            "getTenant",
            "getEligibility",
            "listMembers",
            "listSessions",
            "listAccounts",
        ):
            await p.call(name, admin)
        extra = await p.call(
            "createAccount", self.manager,
            json={"name": "Second practice", "kind": "PAPER", "base_currency": "INR"},
        )  # fmt: skip
        self._own(extra["account_id"], account=False)
        await p.call("getAccount", self.manager, account_id=self.account)

        await p.step_up(admin)
        temporary = [
            await p.member(admin, R.TRADER_OPERATOR, accounts=(self.account,)) for _ in range(2)
        ]
        self.twins[temporary[0].user_id] = temporary[1].user_id
        self._own(*(t.user_id for t in temporary), account=False)
        invited = [
            await p.call(
                "createInvitation", admin,
                json={"email": f"{secrets.token_hex(6)}@example.com", "roles": ["RESEARCHER"]},
            )
            for _ in range(2)
        ]  # fmt: skip
        first, second = (i["invitation"]["invitation_id"] for i in invited)
        self.twins[first] = second
        self._own(first, second, account=False)
        await p.call("listInvitations", admin)
        await p.call("revokeInvitation", admin, invitation_id=first)
        await p.call(
            "replaceMemberRoles", admin, user_id=temporary[0].user_id,
            json={"roles": ["RESEARCHER"]},
        )  # fmt: skip
        await p.call("removeMember", admin, user_id=temporary[0].user_id)

        # A person with two sessions ends one of them. The twin is the administrator's own.
        old = {s["session_id"] for s in (await p.call("listSessions", self.officer))["items"]}
        await p.sign_in(self.officer)
        mine = (await p.call("listSessions", self.officer))["items"]
        current = next(s["session_id"] for s in mine if s["current"])
        ended = next(iter(old - {current}))
        self.twins[ended] = current
        self._own(ended, current, account=False)
        await p.call("revokeSession", self.officer, session_id=ended)
        someone = await p.member(admin, R.RESEARCHER)
        self._own(someone.user_id, account=False)
        await p.step_up(someone)
        await p.call(
            "changePassword", someone,
            json={"current_password": PASSWORD, "new_password": f"{PASSWORD} changed"},
        )  # fmt: skip

        risk = await p.service("risk", self.tenant_id)
        await p.call(
            "recordAuditEvent", risk,
            json={"actor_id": self.officer.user_id, "actor_type": "USER", "action": "risk.reviewed",
                  "resource_type": "account", "resource_id": self.account, "correlation_id": "acceptance"},
        )  # fmt: skip
        await p.call("listAuditEvents", admin)
        assert (await p.call("verifyAuditTrail", admin))["intact"] is True

    async def _look_at_markets(self) -> None:
        p, who = self.platform, self.manager
        await p.call("listConnectors", who)
        await p.call("listInstruments", who)
        await p.call("getInstrument", who, instrument_id=self.instrument)
        await p.call("getQuotes", who, params={"instrument_ids": self.instrument})
        until = p.market_clock().replace(microsecond=0)
        await p.call(
            "getCandles", who,
            params={"instrument_id": self.instrument, "interval": "1m",
                    "from": (until - timedelta(minutes=30)).isoformat(), "to": until.isoformat()},
        )  # fmt: skip
        await p.call(
            "getCandleSeries", who,
            params={"instrument_ids": self.instrument, "interval": "1m",
                    "from": (until - timedelta(minutes=30)).isoformat(), "to": until.isoformat()},
        )  # fmt: skip
        await p.call("listNews", who, params={"instrument_id": self.instrument})

    async def _keep_watch(self) -> None:
        """Watchlists and price alerts. One of each is kept, so there is something for the
        isolation tests to fail to reach. The alert's level is far from the market: it must
        not fire while those tests compare what is stored."""
        p, who = self.platform, self.manager
        for name in ("Morning", "Spare"):
            watchlist = await p.call(
                "createWatchlist", who, json={"name": name, "instrument_ids": [self.instrument]}
            )
        self._own(watchlist["watchlist_id"], account=False)
        await p.call("deleteWatchlist", who, watchlist_id=watchlist["watchlist_id"])
        kept = (await p.call("listWatchlists", who))["items"][0]["watchlist_id"]
        self._own(kept, account=False)
        await p.call("getWatchlist", who, watchlist_id=kept)
        await p.call(
            "replaceWatchlist", who, watchlist_id=kept,
            json={"name": "Evening", "instrument_ids": []}, headers={"If-Match": '"1"'},
        )  # fmt: skip
        level = {"instrument_id": self.instrument, "condition": "ABOVE", "price": "900000000000"}
        for _ in range(2):
            alert = await p.call("createPriceAlert", who, json=level)
        self._own(alert["price_alert_id"], account=False)
        await p.call("deletePriceAlert", who, price_alert_id=alert["price_alert_id"])
        kept = (await p.call("listPriceAlerts", who))["items"][0]["price_alert_id"]
        self._own(kept, account=False)
        await p.call("getPriceAlert", who, price_alert_id=kept)
        await p.call("rearmPriceAlert", who, price_alert_id=kept)

    async def _import_history(self) -> None:
        p, who = self.platform, self.manager
        done = await p.call(
            "registerInstruments", who,
            json={"items": [{"venue": "NSE", "symbol": "DMART", "isin": "INE192R01011"}]},
        )  # fmt: skip
        assert done["items"][0]["instrument"]["provisional"] is True, "not on the common list"
        own = done["items"][0]["instrument"]["instrument_id"]
        self._own(own, account=False)
        await p.call("getInstrument", who, instrument_id=own)
        # What the statement says happened to that security. One is kept, one removed.
        for ex_date in ("2020-03-02", "2021-03-01"):
            action = await p.call(
                "recordCorporateAction", who,
                json={"instrument_id": own, "type": "SPLIT", "ex_date": ex_date,
                      "ratio_new": 2, "ratio_old": 1},
            )  # fmt: skip
            self._own(action["corporate_action_id"], account=False)
        await p.call(
            "removeCorporateAction", who, corporate_action_id=action["corporate_action_id"]
        )
        await p.call("listCorporateActions", who, params={"instrument_id": own})
        jobs = []
        for quantity in (10, 20):
            job = await p.call(
                "createImport", who, file=tradebook(quantity),
                data={"account_id": self.imported, "source": "ZERODHA_TRADEBOOK_CSV"},
            )  # fmt: skip
            jobs.append(job["import_id"])
        self.twins[jobs[0]] = jobs[1]
        self._own(*jobs)
        await p.call("getImport", who, import_id=jobs[0])
        await p.call("confirmImport", who, import_id=jobs[0])
        await p.deliver()

        control = await p.service("control", self.tenant_id)
        opened = next(
            body for _, body in p.deliveries["ledger"]
            if body["events"][0]["tenant_id"] == self.tenant_id
            and body["events"][0]["event_type"] == "account.opened/v1"
        )  # fmt: skip
        again = await p.call("applyLedgerEvents", control, json=opened)
        assert again["duplicates"] == 1 and again["applied"] == 0
        for account in (self.account, self.imported):
            for name in (
                "getPortfolio", "listPositions", "listLedgerEntries", "listOrderReconciliations",
            ):  # fmt: skip
                await p.call(name, who, account_id=account)
        report = await p.call(
            "createReport", who,
            json={"kind": "LEDGER", "format": "JSON", "account_id": self.imported},
        )  # fmt: skip
        self._own(report["report_id"])
        await p.call("listReports", who)
        await p.call("getReport", who, report_id=report["report_id"])
        await p.call("downloadReport", who, report_id=report["report_id"])
        note = await p.call(
            "createJournalNote", who,
            json={"account_id": self.imported, "text": "Why I took this trade.", "tags": ["plan"]},
        )  # fmt: skip
        self._own(note["note_id"])
        current = {"If-Match": '"1"'}
        await p.call("listJournalNotes", who, params={"account_id": self.imported})
        await p.call("getJournalNote", who, note_id=note["note_id"])
        await p.call(
            "updateJournalNote", who, note_id=note["note_id"], headers=current,
            json={"tags": ["plan", "review"]},
        )  # fmt: skip
        spare = await p.call(
            "createJournalNote", who, json={"account_id": self.imported, "text": "A slip."}
        )
        self._own(spare["note_id"])
        await p.call("deleteJournalNote", who, note_id=spare["note_id"], headers=current)

    async def _research(self) -> None:
        p, who = self.platform, self.manager
        templates = await p.call("listStrategyTemplates", who)
        template = next(t for t in templates["items"] if t["kind"] == "TREND_FOLLOWING")
        terms = await p.call("getInstrument", who, instrument_id=self.instrument)
        costs = await p.call("listCostModels", who)
        cost_model = next(
            c["version"] for c in costs["items"] if terms["asset_class"] in c["asset_classes"]
        )
        spec = template["spec"]
        checked = await p.call(
            "previewStrategy", who, json={"kind": template["kind"], "spec": spec}
        )
        assert checked["valid"] is True, checked
        strategies = []
        for name in ("Trend", "Trend, second"):
            made = await p.call(
                "createStrategy", who, json={"name": name, "kind": template["kind"], "spec": spec}
            )
            strategies.append(made["strategy_id"])
        self.twins[strategies[0]] = strategies[1]
        self._own(*strategies, account=False)
        version = await p.call(
            "createStrategyVersion", who, strategy_id=strategies[0], json={"spec": spec}
        )
        queued = await p.call(
            "createBacktest", who,
            json={"strategy_version_id": version["strategy_version_id"],
                  "instrument_ids": [self.instrument], "from": "2025-01-02T00:00:00Z",
                  "to": "2025-06-20T00:00:00Z", "mode": "SINGLE",
                  "initial_capital": {"amount": "1000000", "currency": "INR"},
                  "cost_model_version": cost_model},
        )  # fmt: skip
        self._own(version["strategy_version_id"], queued["backtest_id"], account=False)
        await p.call("getStrategyVersion", who, strategy_version_id=version["strategy_version_id"])
        done = queued
        for _ in range(100):
            done = await p.call("getBacktest", who, backtest_id=queued["backtest_id"])
            if done["status"] not in {"QUEUED", "RUNNING"}:
                break
            await asyncio.sleep(0.05)
        assert done["status"] == "SUCCEEDED", done
        await p.call("getBacktestEquityCurve", who, backtest_id=queued["backtest_id"])
        await p.call("getBacktestTrades", who, backtest_id=queued["backtest_id"])
        # Two locked evaluations of the version, on months no backtest has read.
        plan = {
            "strategy_version_id": version["strategy_version_id"], "baseline": "BUY_AND_HOLD",
            "primary_metric": "NET_RETURN", "holdout_from": "2025-06-20T00:00:00Z",
            "holdout_to": "2025-09-20T00:00:00Z", "min_days": 30,
        }  # fmt: skip
        judged = [(await p.call("createEvaluation", who, json=plan))["evaluation_id"] for _ in range(2)]  # fmt: skip
        self.twins[judged[0]] = judged[1]
        self._own(*judged, account=False)
        for evaluation_id in judged:
            for _ in range(100):
                seen = await p.call("getEvaluation", who, evaluation_id=evaluation_id)
                if seen["status"] not in {"REGISTERED", "RUNNING"}:
                    break
                await asyncio.sleep(0.05)
            assert seen["status"] in {"FAILED", "AWAITING_SIGN_OFF"}, seen
        await p.call("listEvaluations", who)
        for name in ("listStrategies", "listBacktests"):
            await p.call(name, who)
        await p.call("getStrategy", who, strategy_id=strategies[0])
        await p.call("suspendStrategy", who, strategy_id=strategies[0])

    async def _decide(self) -> None:
        p, who = self.platform, self.manager
        research = await p.service("research", self.tenant_id)
        evidence = await p.call("submitOpportunity", research, json=await self.opportunity())
        candidate = evidence["candidate"]
        decision = candidate["decision_id"]
        self._own(candidate["candidate_id"], decision)
        await p.call("listOpportunities", who)
        await p.call("getOpportunityEvidence", who, candidate_id=candidate["candidate_id"])
        passport = await p.call("getDecisionPassport", who, decision_id=decision)
        assert passport["simulated"] is True
        await p.call("getDecisionTimeline", who, decision_id=decision)
        export = await p.call(
            "createPassportExport", who, decision_id=decision, json={"formats": ["JSON_MANIFEST"]}
        )
        self._own(export["export_id"])
        await p.call("getPassportExport", who, export_id=export["export_id"])
        manifest = await p.call(
            "downloadPassportExportFile", who, export_id=export["export_id"],
            export_format="JSON_MANIFEST",
        )  # fmt: skip
        assert (await p.call("verifyPassportManifest", who, json=manifest))["valid"] is True
        replayed = await p.call(
            "createReplay", who, json={"decision_id": decision, "replay_type": "EVIDENCE"}
        )
        self._own(replayed["replay_id"])
        await p.call("getReplay", who, replay_id=replayed["replay_id"])

    async def _trade(self) -> None:
        p, who = self.platform, self.manager
        assert (await p.call("previewOrder", who, json=await self.order()))["would_be_accepted"]
        filled = await p.call("submitOrder", who, json=await self.order())
        assert filled["state"] == "FILLED", filled
        self._own(
            filled["order_id"], filled["risk_decision_id"], filled["intent"]["intent_id"],
            filled["intent"]["decision_id"], *(f["fill_id"] for f in filled["fills"]),
        )  # fmt: skip
        await p.call("listOrders", who)
        await p.call("getOrder", who, order_id=filled["order_id"])
        await p.deliver()
        await p.call("getOrderTca", who, order_id=filled["order_id"])
        for name in ("listOrderTca", "getTcaSummary"):
            await p.call(name, who, params={"account_id": self.account})
        await self._learn_costs()
        oms = await p.service("oms", self.tenant_id)
        heard = next(
            body for _, body in p.deliveries["tca"]
            if body["events"][0]["tenant_id"] == self.tenant_id
            and body["events"][0]["event_type"] == "trade.fill/v1"
        )  # fmt: skip
        again = await p.call("applyTcaEvents", oms, json=heard)
        assert again["applied"] == 0, again
        old, cancelled, still = [await self.resting_order() for _ in range(3)]
        changed = await p.call(
            "replaceOrder", who, order_id=old["order_id"],
            json={"quantity": str(2 * Decimal(old["intent"]["quantity"]))},
        )  # fmt: skip
        self._own(
            changed["order_id"], changed["intent"]["intent_id"], changed["intent"]["decision_id"]
        )
        await p.call("cancelOrder", who, order_id=cancelled["order_id"])
        self.twins |= {old["order_id"]: still["order_id"], cancelled["order_id"]: still["order_id"]}

    async def _ask_the_assistant(self) -> None:
        """Runs about an account and about a decision. Both belong to an account, so the
        isolation tests can ask for them as people who may not see it."""
        p, who = self.platform, self.manager
        await p.call("listAssistantAgents", who)
        about_account = await p.call(
            "createAssistantRun", who,
            json={"agent_id": "RISK_ASSISTANT", "account_id": self.account},
        )  # fmt: skip
        orders = await p.call("listOrders", who)
        decision = next(o["intent"]["decision_id"] for o in orders["items"])
        about_decision = await p.call(
            "createAssistantRun", who,
            json={"agent_id": "SUPPORT_EXPLAINER", "decision_id": decision},
        )  # fmt: skip
        for run in (about_account, about_decision):
            assert run["status"] == "COMPLETED" and run["simulated"] is True, run
            assert run["statements"] and run["sources"], run
            self._own(run["run_id"])
        await p.call("getAssistantRun", who, run_id=about_account["run_id"])
        await p.call("getAssistantUsage", self.admin)

    async def _learn_costs(self) -> None:
        """Cost analysis has told VORO what the fill cost; a person reviews the comparison."""
        p, officer = self.platform, self.officer
        analysed = next(
            body for _, body in p.deliveries["research"]
            if body["events"][0]["tenant_id"] == self.tenant_id
            and body["events"][0]["event_type"] == "tca.calculated/v1"
        )  # fmt: skip
        tca = await p.service("tca", self.tenant_id)
        again = await p.call("applyCostObservations", tca, json=analysed)
        assert again["applied"] == 0 and again["duplicates"] == again["received"], again
        terms = await p.call("getInstrument", self.manager, instrument_id=self.instrument)
        # The simulated venue stamps a fill a moment ahead (its latency). A window cannot
        # end in the future, so the fill is in it only once that moment has passed.
        p.advance(seconds=1)
        now = p.market_clock()
        made = await p.call(
            "createCostCalibration", officer,
            json={
                "venue_id": "PAPER", "asset_class": terms["asset_class"],
                "currency": terms["quote_currency"],
                "from": (now - timedelta(days=1)).isoformat(), "to": now.isoformat(),
            },
        )  # fmt: skip
        assert made["simulated"] is True, made
        calibration = made["items"][0]["calibration_id"]
        self._own(calibration, account=False)  # a calibration belongs to the workspace
        assert calibration in str(await p.call("listCostCalibrations", self.manager))
        decided = await p.call(
            "decideCostCalibration", officer, calibration_id=calibration,
            json={"decision": "APPROVE"},
        )  # fmt: skip
        assert decided["status"] == "APPROVED", decided

    async def _control_risk(self) -> None:
        p, who, officer = self.platform, self.manager, self.officer
        oms = await p.service("oms", self.tenant_id)
        await p.call("getRiskPolicy", who, account_id=self.account)
        standing = await p.call("getRiskStatus", who, account_id=self.account)
        assert standing["simulated"] is True and standing["state"] in ("OK", "NEAR_LIMIT", "REACHED", "UNKNOWN")  # fmt: skip
        await p.call(
            "updateRiskPolicy", officer, account_id=self.account, headers={"If-Match": '"1"'},
            json=limits(),
        )  # fmt: skip
        assert (await p.call("previewRisk", oms, json=await self.intent()))["would_be_accepted"]
        held = [await self.reserve() for _ in range(6)]
        assert {d["outcome"] for d in held} == {"APPROVED"}, held
        spare = [d["reservation"]["reservation_id"] for d in held]
        self._own(*spare, *(d["risk_decision_id"] for d in held))
        self.twins |= dict(zip(spare[:3], spare[3:], strict=True))
        await p.call(
            "confirmRiskReservation", oms, reservation_id=spare[0],
            json={"intent_hash": held[0]["intent_hash"]},
        )  # fmt: skip
        await p.call(
            "releaseRiskReservation", oms, reservation_id=spare[1], json={"reason": "CANCELED"}
        )
        await p.call(
            "markRiskReservationUnknown", oms, reservation_id=spare[2],
            json={"evidence_ref": "acceptance"},
        )  # fmt: skip
        await p.call(
            "releaseRiskReservation", oms, reservation_id=spare[2],
            json={"reason": "CANCELED", "evidence_ref": "reconciled"},
        )  # fmt: skip
        await p.call("listRiskEvents", who)

        terms = {
            "account_id": self.account, "strategy_version_ids": [new_id("strategy_version")],
            "instrument_ids": [self.instrument], "mode": "PAPER",
            "max_capital": {"amount": "50000", "currency": "INR"},
            "max_loss": {"amount": "5000", "currency": "INR"},
            "expires_at": (p.market_clock() + timedelta(days=5)).isoformat(),
        }  # fmt: skip
        mandates = [
            (await p.call("createMandate", who, json=terms))["mandate_id"] for _ in range(2)
        ]
        self.twins[mandates[0]] = mandates[1]
        self._own(*mandates)
        await p.call("approveMandate", officer, mandate_id=mandates[0])
        await p.call("revokeMandate", who, mandate_id=mandates[0])
        await p.call("listMandates", who)

        lifted = await self.halt(who)
        await p.call("listHalts", who)
        await p.call(
            "resumeHalt", officer, halt_id=lifted["halt_id"],
            json={"approval_note": "Checked and reconciled.", "reconciliation_confirmed": True},
        )  # fmt: skip
        still = await self.halt(who)
        self.twins[lifted["halt_id"]] = still["halt_id"]

    async def strategy_version(self, spec: dict[str, Any], kind: str, name: str) -> str:
        """A saved strategy with one version, which a bot can run."""
        p, who = self.platform, self.manager
        made = await p.call("createStrategy", who, json={"name": name, "kind": kind, "spec": spec})
        version = await p.call(
            "createStrategyVersion", who, strategy_id=made["strategy_id"], json={"spec": spec}
        )
        self._own(made["strategy_id"], version["strategy_version_id"], account=False)
        return str(version["strategy_version_id"])

    async def mandate(self, version: str, **terms: Any) -> str:
        """Permission for one strategy version to trade the account, approved by the officer."""
        p = self.platform
        wanted = {
            "account_id": self.account, "strategy_version_ids": [version],
            "instrument_ids": [self.instrument], "mode": "PAPER",
            "max_capital": {"amount": "50000", "currency": "INR"},
            "max_loss": {"amount": "5000", "currency": "INR"},
            "expires_at": (p.market_clock() + timedelta(days=5)).isoformat(), **terms,
        }  # fmt: skip
        made = await p.call("createMandate", self.manager, json=wanted)
        self._own(made["mandate_id"])
        await p.call("approveMandate", self.officer, mandate_id=made["mandate_id"])
        return str(made["mandate_id"])

    async def bot(self, version: str, mandate: str, name: str = "Bot", **fields: Any) -> str:
        """A bot of the manager. It does nothing until somebody starts it."""
        made = await self.platform.call(
            "createBot", self.manager,
            json={"name": name, "account_id": self.account, "strategy_version_id": version,
                  "mandate_id": mandate, "instrument_ids": [self.instrument],
                  "schedule": {"kind": "CONTINUOUS"},
                  "parameters": {"capital": {"amount": "20000", "currency": "INR"}}, **fields},
        )  # fmt: skip
        self._own(made["bot_id"])
        return str(made["bot_id"])

    async def _run_bots(self) -> None:
        """Two bots on a strategy version of their own, under an approved mandate. One is
        started and stopped; no candle closes meanwhile, so neither sends an order."""
        p, who = self.platform, self.manager
        templates = await p.call("listStrategyTemplates", who)
        template = next(t for t in templates["items"] if t["kind"] == "TREND_FOLLOWING")
        version = await self.strategy_version(template["spec"], template["kind"], "Trend for a bot")
        mandate = await self.mandate(version)
        bots = [
            await self.bot(version, mandate, name) for name in ("Trend bot", "Trend bot, second")
        ]
        self.twins[bots[0]] = bots[1]
        await p.call("listBots", who)
        await p.call("getBot", who, bot_id=bots[0])
        for action in ("start", "stop"):
            await p.call("controlBot", who, bot_id=bots[0], action=action)

    async def _see_alerts(self) -> None:
        """The halts of the step before reached the alert list through the real relay."""
        p, who = self.platform, self.manager
        await p.deliver()
        # What an open app is told about: every result this workspace produced so far.
        assert {
            body["events"][0]["event_type"] for _, body in p.deliveries["control"]
            if body["events"][0]["tenant_id"] == self.tenant_id
        } >= {"order.state/v1", "trade.fill/v1", "ledger.posted/v1", "risk.decision/v1", "risk.halt/v1"}  # fmt: skip
        await p.call("createStreamTicket", who)
        today = datetime.now(UTC).date()
        used = await p.call(
            "getUsage",
            self.admin,
            params={"from": str(today - timedelta(days=1)), "to": str(today + timedelta(days=1))},
        )
        assert {t["meter"] for t in used["totals"] if t["quantity"]} >= {
            "ORDER_CHECKS",
            "FILLS",
            "IMPORTS",
        }, used
        found = (await p.call("listAlerts", who))["items"]
        halts = {a["status"]: a["alert_id"] for a in found if a["kind"] == "HALT"}
        assert set(halts) == {"OPEN", "RESOLVED"}, found
        self._own(*(a["alert_id"] for a in found))
        self.twins[halts["RESOLVED"]] = halts["OPEN"]
        await p.call("acknowledgeAlert", who, alert_id=halts["RESOLVED"])
        await self._see_price_notices()
        risk = await p.service("risk", self.tenant_id)
        heard = next(
            body for _, body in p.deliveries["control"]
            if body["events"][0]["tenant_id"] == self.tenant_id
            and body["events"][0]["event_type"] == "risk.halt/v1"
        )  # fmt: skip
        again = await p.call("applyAlertEvents", risk, json=heard)
        assert again["ignored"] == 1, again

    async def _see_price_notices(self) -> None:
        """Two prices this person asked to watch were reached, as the data service reports it."""
        p, who = self.platform, self.manager
        now = datetime.now(UTC)
        events = []
        for _ in range(2):
            reached = models.PriceAlert.model_validate(
                {
                    "price_alert_id": new_id("price_alert"), "user_id": who.user_id,
                    "instrument_id": new_id("instrument"), "symbol": "SIMBANK", "venue": "SIM",
                    "condition": "ABOVE", "price": "120.00", "currency": "INR",
                    "status": "TRIGGERED", "created_at": now, "triggered_at": now,
                    "triggered_price": "120.35", "data_source": "SYNTHETIC", "simulated": True,
                }
            )  # fmt: skip
            events.append(
                new_event(
                    "market.alert.triggered/v1", reached, producer="data", correlation_id="t",
                    sequence=0, tenant_id=self.tenant_id,
                ).to_wire()
            )  # fmt: skip
        data = await p.service("data", self.tenant_id)
        await p.call("applyAlertEvents", data, json={"events": events})
        seen, kept = (n["notice_id"] for n in (await p.call("listPriceNotices", who))["items"])
        self._own(seen, kept, account=False)
        self.twins[seen] = kept
        await p.call("acknowledgePriceNotice", who, notice_id=seen)

    async def halt(self, who: Caller) -> dict[str, Any]:
        halt: dict[str, Any] = await self.platform.call(
            "createHalt", who,
            json={"scope": "ACCOUNT", "scope_id": self.account, "reason": "Acceptance test"},
        )  # fmt: skip
        self._own(halt["halt_id"])
        return halt
