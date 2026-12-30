"""Fixtures for the assistant tests.

The rest of the platform is a small stand-in that serves the read operations from records
the test sets, and keeps every request it receives: a test can then prove what the
assistant asked for and that it only ever read. Tokens are really signed and verified.
Behaviour tests run on the in-memory store and on a real PostgreSQL with the service's
migrations and row-level security.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_assistant.main import create_app
from aadhi_assistant.pg import PostgresStore, migrate
from aadhi_assistant.providers import ModelRequest, ModelResponse, RulesProvider
from aadhi_assistant.settings import ExternalModel, GatewaySettings
from aadhi_assistant.store import MemoryStore
from aadhi_contracts import models
from aadhi_sdk import testing
from aadhi_sdk.db import Database
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

NOW = datetime.now(UTC)
TENANT_A, TENANT_B = new_id("tenant"), new_id("tenant")
ACCOUNT, OTHER_ACCOUNT = new_id("account"), new_id("account")
INSTRUMENT, FUTURE = new_id("instrument"), new_id("instrument")
DECISION = new_id("decision")
R = models.Role


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


class Platform:
    """The other services, as far as the assistant can see them."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.down: set[str] = set()
        self.accounts: dict[str, dict[str, Any]] = {
            ACCOUNT: {
                "account_id": ACCOUNT, "tenant_id": TENANT_A, "name": "Practice", "kind": "PAPER",
                "base_currency": "INR", "mode": "PAPER", "simulated": True, "status": "ACTIVE",
                "created_at": stamp(NOW),
            }
        }  # fmt: skip
        self.policy: dict[str, Any] | None = {
            "policy_id": new_id("risk_policy"), "account_id": ACCOUNT, "version": 3,
            "limits": {
                "max_order_notional": {"amount": "250000.00", "currency": "INR"},
                "max_daily_loss": {"amount": "15000.00", "currency": "INR"},
                "max_leverage": "1", "max_orders_per_minute": 30,
            },
            "effective_from": stamp(NOW), "created_by": new_id("user"),
        }  # fmt: skip
        self.halts: list[dict[str, Any]] = []
        self.risk_events: list[dict[str, Any]] = []
        self.orders: list[dict[str, Any]] = []
        self.portfolio: dict[str, Any] = {
            "account_id": ACCOUNT, "reconciliation_status": "RECONCILED", "open_positions": 2,
            "valuation_complete": True, "cash_tracked": True, "as_of": stamp(NOW), "mode": "PAPER",
            "simulated": True,
        }  # fmt: skip
        self.risk_status: dict[str, Any] = {"account_id": ACCOUNT, "state": "OK"}
        self.paused_until: str | None = None
        self.bots: list[dict[str, Any]] = []
        self.mandates: list[dict[str, Any]] = []
        self.guided: list[dict[str, Any]] = []
        self.candidates: list[dict[str, Any]] = []
        self.instruments: dict[str, dict[str, Any]] = {
            INSTRUMENT: {
                "instrument_id": INSTRUMENT, "symbol": "SIMBANK", "name": "Simulated Bank",
                "venue": "SIM", "asset_class": "EQUITY", "quote_currency": "INR",
                "tick_size": "0.05", "lot_size": "1", "min_quantity": "1",
                "contract_multiplier": "1", "calendar": "XNSE", "status": "ACTIVE",
                "data_source": "SYNTHETIC", "provisional": False,
            },
            FUTURE: {
                "instrument_id": FUTURE, "symbol": "SIMNIFTYFUT", "venue": "SIM",
                "asset_class": "FUTURE", "quote_currency": "INR", "tick_size": "0.05",
                "lot_size": "50", "status": "ACTIVE", "data_source": "SYNTHETIC",
            },
        }  # fmt: skip
        self.timelines: dict[str, dict[str, Any]] = {
            DECISION: {
                "decision_id": DECISION, "complete": True, "simulated": True,
                "events": [
                    self.event(0, "CANDIDATE_ADMITTED", account_scope=ACCOUNT, decision_code="RECEIVED"),
                    self.event(1, "VALIDATION_ATTESTED", result="REJECTED", reason_codes=["COST_EXCEEDS_EDGE"]),
                    self.event(2, "DECISION_MADE", decision_code="NO_TRADE", decision_reason="COST_EXCEEDS_EDGE"),
                ],
            }
        }  # fmt: skip

    @staticmethod
    def event(sequence: int, kind: str, **payload: Any) -> dict[str, Any]:
        at = stamp(NOW + timedelta(seconds=sequence))
        return {
            "decision_id": DECISION, "tenant_id": TENANT_A, "sequence": sequence,
            "event_type": kind, "event_time": at, "knowledge_time": at, "payload": payload,
            "payload_hash": "a" * 64, "previous_hash": None, "event_hash": "b" * 64,
            "schema_version": 1, "signing_key_id": "k", "signature": "s", "simulated": True,
        }  # fmt: skip

    def halt(self, **changes: Any) -> dict[str, Any]:
        halt = {
            "halt_id": new_id("halt"), "scope": "ACCOUNT", "scope_id": ACCOUNT, "status": "ACTIVE",
            "reason": "Daily loss limit reached", "kill_epoch": 4, "created_by": "risk",
            "created_at": stamp(NOW), "open_orders_at_halt": 2, "cancel_requests_sent": 2,
            "unresolved_exposure": False,
        } | changes  # fmt: skip
        self.halts.append(halt)
        return halt

    def refused(self, *codes: str) -> dict[str, Any]:
        decision = {
            "risk_decision_id": new_id("risk_decision"), "account_id": ACCOUNT, "outcome": "REJECTED",
            "reason_codes": list(codes or ("RISK_LIMIT",)), "decided_at": stamp(NOW),
            "policy_version": 3, "mode": "PAPER", "simulated": True,
        }  # fmt: skip
        self.risk_events.append(decision)
        return decision

    def order(self, state: str, **changes: Any) -> dict[str, Any]:
        order = {
            "order_id": new_id("order"), "account_id": ACCOUNT, "state": state,
            "reason_codes": [], "filled_quantity": "0", "remaining_quantity": "10",
            "venue": "PAPER", "created_at": stamp(NOW), "updated_at": stamp(NOW), "mode": "PAPER",
            "intent": {"instrument_id": INSTRUMENT, "side": "BUY", "type": "MARKET",
                       "quantity": "10", "source": "MANUAL"},
            "simulated": True,
        } | changes  # fmt: skip
        self.orders.append(order)
        return order

    def candidate(self, **changes: Any) -> dict[str, Any]:
        candidate = {
            "candidate_id": new_id("candidate"), "decision_id": new_id("decision"),
            "instrument_ids": [INSTRUMENT], "side": "BUY", "decision_code": "APPROVED",
            "decision_reason": "OK", "validator_result": "ATTESTED",
            "eligibility_status": "ELIGIBLE", "observation_time": stamp(NOW),
            "expiry_time": stamp(NOW + timedelta(hours=1)), "mode": "PAPER", "simulated": True,
        } | changes  # fmt: skip
        self.candidates.append(candidate)
        return candidate

    def bot(
        self, state: str = "RUNNING", mandate: str = "APPROVED", **changes: Any
    ) -> dict[str, Any]:
        permission = {"mandate_id": new_id("mandate"), "account_id": ACCOUNT, "status": mandate}
        self.mandates.append(permission)
        bot = {
            "bot_id": new_id("bot"), "name": "Trend on BTC", "account_id": ACCOUNT, "state": state,
            "strategy_version_id": new_id("strategy_version"), "mandate_id": permission["mandate_id"],
            "state_reason": None, "last_decision_at": None, "guided_start_id": None, "simulated": True,
        } | changes  # fmt: skip
        self.bots.append(bot)
        return bot

    def plan(self, **changes: Any) -> dict[str, Any]:
        """A guided start, the newest one."""
        plan = {
            "guided_start_id": new_id("guided_start"), "status": "DONE", "outcome": "NONE_SUITABLE",
            "created_at": stamp(NOW), "finished_at": stamp(NOW),
            "strategy_version_ids": [new_id("strategy_version")], "autopilot_status": None,
            "autopilot_ends_at": None, "autopilot_may_buy": None, "simulated": True,
        } | changes  # fmt: skip
        self.guided.insert(0, plan)
        return plan

    # -- serving -----------------------------------------------------------------------

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        service = request.url.host
        if service in self.down:
            raise httpx.ConnectError(f"{service} cannot be reached")
        if request.method != "GET":
            return httpx.Response(405)
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return httpx.Response(401)
        path, query = request.url.path, dict(request.url.params)
        last = path.rsplit("/", 1)[-1]

        def page(items: list[dict[str, Any]]) -> httpx.Response:
            return httpx.Response(200, json={"items": items, "next_cursor": None})

        def one(found: dict[str, Any] | None) -> httpx.Response:
            return httpx.Response(200, json=found) if found else httpx.Response(404)

        if path.startswith("/v1/accounts/") and path.endswith("/portfolio"):
            return one(self.portfolio if path.split("/")[3] in self.accounts else None)
        if path.startswith("/v1/accounts/"):
            return one(self.accounts.get(last))
        if path.startswith("/v1/risk/policies/"):
            return one(self.policy)
        if path == "/v1/accounts":
            return page(list(self.accounts.values()))
        if path.startswith("/v1/risk/status/"):
            return one(self.risk_status if self.policy else None)
        if path.startswith("/v1/risk/pauses/"):
            paused = {"account_id": last, "paused_until": self.paused_until}
            return one(paused if self.policy else None)
        if path == "/v1/bots":
            return page(
                [
                    b
                    for b in self.bots
                    if query.get("account_id", b["account_id"]) == b["account_id"]
                ]
            )
        if path == "/v1/mandates":
            return page([m for m in self.mandates if m["account_id"] == query["account_id"]])
        if path == "/v1/guided-start/plans":
            return page(self.guided)
        if path == "/v1/risk/halts":
            return page(self.halts)
        if path == "/v1/risk/events":
            assert query.get("outcome") == "REJECTED"
            return page([e for e in self.risk_events if e["account_id"] == query["account_id"]])
        if path == "/v1/orders":
            return page([o for o in self.orders if o["account_id"] == query["account_id"]])
        if path == "/v1/opportunities":
            return page(self.candidates)
        if path.startswith("/v1/markets/instruments/"):
            return one(self.instruments.get(last))
        if path.startswith("/v1/decisions/") and path.endswith("/timeline"):
            return one(self.timelines.get(path.split("/")[3]))
        return httpx.Response(404)

    def clients(self) -> dict[str, httpx.AsyncClient]:
        transport = httpx.MockTransport(self.handle)
        return {
            name: httpx.AsyncClient(transport=transport, base_url=f"http://{name}")
            for name in ("control", "data", "risk", "oms", "ledger", "passport", "research")
        }


class Scripted:
    """A model that says whatever the test tells it to: the worst model there could be."""

    kind = "EXTERNAL"
    model = "scripted-test-model"

    def __init__(self) -> None:
        self.answer: Any = {"statements": []}
        self.error: Exception | None = None
        self.delay = 0.0
        self.tokens = (1200, 300)
        self.requests: list[ModelRequest] = []

    def say(self, *statements: dict[str, Any]) -> None:
        self.answer = {
            "statements": [
                {"kind": "FACT", "source_ids": [], "candidate_id": None, "suggested_agent": None}
                | s
                for s in statements
            ]
        }

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.error is not None:
            raise self.error
        text = self.answer if isinstance(self.answer, str) else json.dumps(self.answer)
        return ModelResponse(text, *self.tokens, request_id="req_test")


def external(budget: str = "50", **changes: Any) -> GatewaySettings:
    model = ExternalModel("anthropic", "scripted-test-model", "not-a-secret-test-key",
                          Decimal(budget), Decimal("4"), Decimal("20"))  # fmt: skip
    return GatewaySettings(model, "A provider key and a monthly budget are set.", **changes)


@pytest.fixture(scope="session")
def assistant_database() -> testing.TestDatabase:
    database = testing.postgres().create_database()
    asyncio.run(migrate(database.service_dsn("assistant")))
    return database


@dataclass
class World:
    client: TestClient
    platform: Platform
    tokens: testing.TokenFactory
    store: Any
    model: Scripted | None
    kind: str
    _key: int = 0
    people: dict[str, str] = field(default_factory=dict)

    def who(
        self, name: str = "trader", *, roles: tuple[R, ...] = (R.RETAIL_TRADER,),
        tenant: str = TENANT_A, accounts: tuple[str, ...] = (ACCOUNT,), **claims: Any,
    ) -> dict[str, str]:  # fmt: skip
        subject = self.people.setdefault(name, new_id("user"))
        token = self.tokens.token(
            tenant_id=tenant, roles=list(roles), account_ids=list(accounts), subject=subject,
            **claims,
        )  # fmt: skip
        return {"Authorization": f"Bearer {token}"}

    def key(self) -> dict[str, str]:
        self._key += 1
        return {"Idempotency-Key": f"assistant-test-{self._key:08d}"}

    def ask(self, agent: str, headers: dict[str, str] | None = None, **body: Any) -> Any:
        return self.client.post(
            "/v1/assistant/runs",
            json={"agent_id": agent, **body},
            headers=(headers or self.who()) | self.key(),
        )

    def run(self, agent: str, **body: Any) -> dict[str, Any]:
        response = self.ask(agent, **body)
        assert response.status_code == 201, response.text
        models.AssistantRun.model_validate(response.json())
        return response.json()  # type: ignore[no-any-return]

    def usage(self) -> dict[str, Any]:
        response = self.client.get(
            "/v1/assistant/usage", headers=self.who("admin", roles=(R.TENANT_ADMIN,), accounts=())
        )
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]


def build_world(
    kind: str, database: testing.TestDatabase | None, *, model: bool = False,
    settings: GatewaySettings | None = None,
) -> Iterator[World]:  # fmt: skip
    store: Any
    if kind == "postgres":
        assert database is not None
        with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
            conn.execute(
                "TRUNCATE assistant.runs, assistant.tenant_usage, assistant.platform_spend"
            )
        store = PostgresStore(Database(database.service_dsn("assistant"), service="assistant"))
    else:
        store = MemoryStore()
    platform, tokens = Platform(), testing.TokenFactory()
    scripted = Scripted() if model else None
    app = create_app(
        store=store,
        provider=scripted or RulesProvider(),
        clients=platform.clients(),
        settings=settings or (external() if model else GatewaySettings(None, "No outside model.")),
        token_verifier=tokens.verifier(),
    )
    with TestClient(app) as client:
        yield World(client, platform, tokens, store, scripted, kind)
        if kind == "postgres":
            client.portal.call(store.close)  # type: ignore[union-attr]


@pytest.fixture(params=["memory", "postgres"])
def world(request: pytest.FixtureRequest) -> Iterator[World]:
    """The service answering from the records by rules: no outside model."""
    database = (
        request.getfixturevalue("assistant_database") if request.param == "postgres" else None
    )
    yield from build_world(request.param, database)


@pytest.fixture(params=["memory", "postgres"])
def modelled(request: pytest.FixtureRequest) -> Iterator[World]:
    """The service with an outside model that the test scripts."""
    database = (
        request.getfixturevalue("assistant_database") if request.param == "postgres" else None
    )
    yield from build_world(request.param, database, model=True)
