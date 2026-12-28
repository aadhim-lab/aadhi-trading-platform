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
import io
import itertools
import json
import logging
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import psycopg
import yaml
from aadhi_adapter_paper.venue import PaperVenue
from aadhi_contracts import models, operations
from aadhi_control import cli as control_cli
from aadhi_control import security
from aadhi_data.synthetic.faults import FaultyFeed
from aadhi_oms.orders import worker as order_worker
from aadhi_oms.orders.core import Oms
from aadhi_oms.orders.leader import Leadership
from aadhi_risk.testing import limits, make_intent
from aadhi_sdk import canonical, conformance, testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Rounding, quantize_to_step
from aadhi_sdk.outbox import ROUTES_ENV, OutboxRelay
from fastapi import FastAPI

from . import services, walks
from ._exchange import Exchange

log = logging.getLogger("aadhi.acceptance")
REPO = Path(__file__).resolve().parents[2]
SERVICES = services.NAMES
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

    def __init__(self, inner: Any, moved: dict[str, Decimal] | None = None) -> None:
        super().__init__(inner)
        self.silent: set[str] = set()
        self._moved: dict[str, Decimal] = {} if moved is None else moved

    @property
    def moved(self) -> dict[str, Decimal]:
        """The moves in force. Another source given this follows the same market."""
        return self._moved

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
    second_feed: Feed
    exchange: Exchange
    venue: PaperVenue
    oms: Oms
    passport_keys: dict[str, Any]
    restart_passport: Callable[[dict[str, Any]], Awaitable[None]]
    restart_oms: Callable[[], Awaitable[None]]
    another_oms: Callable[..., Any]
    restart_assistant: Callable[..., Awaitable[None]]

    def __init__(self, database: testing.TestDatabase, wall: list[float]) -> None:
        self.database = database
        self.wall = wall
        self.market_shift = timedelta(0)
        self._stopped_at: datetime | None = None
        self.apps: dict[str, FastAPI] = {}
        self.http: dict[str, httpx.AsyncClient] = {}
        self.service_secrets = services.new_secrets()
        self.relays: dict[str, OutboxRelay] = {}
        self.deliveries: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        """What was sent to each service's event intake: the bearer token used, and the body."""
        self.record: list[Sent] | None = None
        self.down: set[str] = set()
        self._delivering = asyncio.Lock()
        self.assistant_requests: list[tuple[str, str, str]] = []
        """Services nobody can reach at the moment."""

    # -- clocks ----------------------------------------------------------------------

    def market_clock(self) -> datetime:
        return self._stopped_at or datetime.now(UTC) + self.market_shift

    @contextmanager
    def market_standing_still(self) -> Iterator[None]:
        """Prices follow this clock, so two reads made inside see the same ones."""
        self._stopped_at = self.market_clock()
        try:
            yield
        finally:
            self._stopped_at = None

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

    async def own_use_prices(self, person: Caller) -> Caller:
        """The operator allows this person a real exchange's prices for their own use."""
        db = Database(self.database.service_dsn("control"), service="control", max_size=2)
        try:
            said, done = await control_cli.set_own_use_prices(db, email=person.email, allowed=True)
        finally:
            await db.close()
        assert done, said
        return await self.sign_in(person)

    async def join(self, invitation_token: str, email: str, **more: Any) -> Caller:
        user = await self.call(
            "acceptInvitation", None,
            json={"invitation_token": invitation_token, "display_name": "Test Person", "password": PASSWORD, **more},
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

    @asynccontextmanager
    async def oms_running(self) -> AsyncIterator[None]:
        """The order manager's own background work, as deployed: it takes the lead, makes sure
        of the orders, and works until the end of the block."""
        oms, running = self.oms, FastAPI()
        assert oms.database is not None
        oms.leader = Leadership(oms.database)
        order_worker.attach_worker(running, oms)
        try:
            async with running.router.lifespan_context(running), asyncio.timeout(None) as limit:
                limit.reschedule(asyncio.get_running_loop().time() + 30)
                while not oms.leader.active:
                    await asyncio.sleep(0.02)
                limit.reschedule(None)
                yield
        finally:
            oms.leader, oms.database.transaction_settings = None, None

    async def deliver(self) -> int:
        """One pass of the order manager's worker and of every relay, as the running
        services make continuously. A relay skips the events another pass holds, so a pass
        waits for the one under way: whatever was stored before the call is delivered after."""
        async with self._delivering:
            return await self._deliver()

    async def _deliver(self) -> int:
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
    kit = services.Kit(p, database, routes, lambda service: _Route(p, service))
    try:
        await kit.start()
        p.http = {service: kit.client(service) for service in p.apps}
        p.relays = kit.relays()
        yield p
    finally:
        await kit.close()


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
        self.own(intent["decision_id"])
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

    def venue_statement(self, fills: list[dict[str, Any]], cash: Decimal) -> dict[str, Any]:
        """What the simulated venue would state about the practice account, which began with
        ``cash``: the trades it reported to the order manager, and the holdings and cash they
        leave. The books of the ledger are not looked at.

        The simulated venue dates a fill a moment ahead, for its latency, and a venue states a
        trade only once it has happened. So this waits until the last of them has: a statement
        made sooner would end before its own trades."""
        held: dict[str, Decimal] = {}
        for fill in fills:
            sign = 1 if fill["side"] == "BUY" else -1
            before = held.get(fill["instrument_id"], Decimal(0))
            held[fill["instrument_id"]] = before + sign * Decimal(fill["quantity"])
            cash -= sign * Decimal(fill["quantity"]) * Decimal(fill["price"]["amount"])
            cash -= Decimal(fill["fees"]["total"])
        happened = max(datetime.fromisoformat(fill["executed_at"]) for fill in fills)
        while (now := self.platform.market_clock()) < happened:
            time.sleep((happened - now).total_seconds())
        return {
            "venue": "PAPER", "origin": "SIMULATED",
            "period_start": (now - timedelta(minutes=30)).isoformat(), "period_end": now.isoformat(),
            "trades": [
                {
                    "venue_execution_id": f["venue_execution_id"], "instrument_id": f["instrument_id"],
                    "side": f["side"], "quantity": f["quantity"], "price": f["price"],
                    "fees": {"amount": f["fees"]["total"], "currency": "INR"},
                    "executed_at": f["executed_at"],
                }
                for f in fills
            ],
            "positions": [{"instrument_id": i, "quantity": str(q)} for i, q in held.items()],
            "cash": [{"amount": str(cash), "currency": "INR"}],
        }  # fmt: skip

    async def resting_order(self) -> dict[str, Any]:
        """An order below the market, which waits at the venue until it is cancelled."""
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
            json=await self.order(type="LIMIT", limit_price=str(price), time_in_force="GTC"),
        )  # fmt: skip
        assert order["state"] == "WORKING", order
        self.own(order["order_id"], order["intent"]["intent_id"], order["intent"]["decision_id"])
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

    def own(self, *ids: str, account: bool = True) -> None:
        self.ids.update(ids)
        if account:
            self.account_ids.update(ids)

    async def exercise(self, *, opened: bool = False) -> Workspace:
        """Every implemented operation that needs a token, once, successfully: the files in
        ``walks``. An operation added to a service is added to one of them, and is then
        covered by the isolation tests."""
        p = self.platform
        if not opened:
            await self.open_accounts()
        p.record = self.sent
        try:
            for step in walks.every():
                await step.run(self)
        finally:
            p.record = None
        await p.deliver()
        return self

    async def strategy_version(self, spec: dict[str, Any], kind: str, name: str) -> str:
        """A saved strategy with one approved version, which a bot can run."""
        p, who = self.platform, self.manager
        made = await p.call("createStrategy", who, json={"name": name, "kind": kind, "spec": spec})
        version = await p.call(
            "createStrategyVersion", who, strategy_id=made["strategy_id"], json={"spec": spec}
        )
        self.own(made["strategy_id"], version["strategy_version_id"], account=False)
        # A bot runs approved versions only, and the approver is a second person.
        await p.call(
            "decideStrategyVersion", self.officer, strategy_version_id=version["strategy_version_id"],
            json={"spec_hash": version["spec_hash"], "decision": "APPROVE"},
        )  # fmt: skip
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
        self.own(made["mandate_id"])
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
        self.own(made["bot_id"])
        return str(made["bot_id"])

    async def halt(self, who: Caller) -> dict[str, Any]:
        halt: dict[str, Any] = await self.platform.call(
            "createHalt", who,
            json={"scope": "ACCOUNT", "scope_id": self.account, "reason": "Acceptance test"},
        )  # fmt: skip
        self.own(halt["halt_id"])
        return halt
