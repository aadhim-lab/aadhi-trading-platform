"""Bots on the real order manager, risk service and Passport, with a real PostgreSQL and the
simulated venue. Only the strategy registry and the candles are stand-ins."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms.bots import worker
from aadhi_oms.bots.core import MAX_FAILURES, Bots
from aadhi_oms.main import create_app
from aadhi_oms.orders.ports import Unavailable
from aadhi_oms.testing import OmsHarness
from aadhi_research.strategy.spec import parse_spec
from aadhi_sdk import canonical, testing
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

R = models.Role
pytestmark = [pytest.mark.at("AT-05", "AT-06")]

MINUTE = timedelta(minutes=1)


def spec_of(kind: str, params: dict[str, Any], **more: Any) -> dict[str, Any]:
    """A checked specification on one-minute candles, in its stored form."""
    return parse_spec({"kind": kind, "interval": "1m", "params": params, **more}).to_wire()


DCA = spec_of("DCA", {"amount": "5000", "every_bars": 1, "max_buys": 3})
TREND = spec_of(
    "TREND_FOLLOWING",
    {
        "indicators": {"fast": {"type": "SMA", "period": 2}, "slow": {"type": "SMA", "period": 4}},
        "entry": {"left": {"indicator": "fast"}, "op": "CROSSES_ABOVE", "right": {"indicator": "slow"}},
        "exit": {"left": {"indicator": "fast"}, "op": "CROSSES_BELOW", "right": {"indicator": "slow"}},
        "allocation_pct": "50",
    },
)  # fmt: skip


class Registry:
    """Stands in for the research service's strategy versions."""

    def __init__(self) -> None:
        self.versions: dict[str, dict[str, Any]] = {}
        self.down = False

    def add(self, spec: dict[str, Any]) -> str:
        version_id = new_id("strategy_version")
        self.versions[version_id] = {
            "strategy_id": new_id("strategy"), "name": "Test", "kind": spec["kind"], "status": "DRAFT",
            "version": {
                "strategy_version_id": version_id, "strategy_id": new_id("strategy"), "version": 1,
                "spec": spec, "spec_hash": canonical.sha256_hex(spec), "sdk_version": "strategy-sdk@1.0.0",
                "created_by": new_id("user"), "created_at": datetime.now(UTC),
            },
        }  # fmt: skip
        return version_id

    async def version(self, tenant_id: str, strategy_version_id: str) -> models.StrategyVersionDetail | None:  # fmt: skip
        if self.down:
            raise Unavailable("research")
        found = self.versions.get(strategy_version_id)
        return models.StrategyVersionDetail.model_validate(found) if found else None


class Candles:
    """Stands in for the data service's candles. Instruments come from the harness."""

    def __init__(self, harness: OmsHarness) -> None:
        self.h = harness
        self.series: dict[str, list[models.Candle]] = {}
        self.down = False

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        if self.down:
            raise Unavailable("data")
        return self.h.market.instruments.get(instrument_id)

    async def candles(self, tenant_id: str, instrument_id: str, interval: str, start: datetime, end: datetime) -> list[models.Candle]:  # fmt: skip
        if self.down:
            raise Unavailable("data")
        return [c for c in self.series.get(instrument_id, []) if start <= c.start < end]


class BotWorld:
    """One tenant with a funded account, an approved mandate and a bot runtime."""

    def __init__(self, harness: OmsHarness) -> None:
        self.h = harness
        self.tenant, self.account, self.instrument = harness.open()
        self.trader = harness.user(self.tenant, account=self.account)
        self.officer = harness.user(self.tenant, R.RISK_OFFICER, account=self.account)
        self.registry, self.prices = Registry(), Candles(harness)
        self.bots = Bots(harness.oms, strategies=self.registry, prices=self.prices)
        self.client = TestClient(create_app(harness.oms, self.bots))

    # -- setting up ----------------------------------------------------------------------

    def mandate(self, version_id: str, *instruments: str, approve: bool = True, **changes: Any) -> str:  # fmt: skip
        terms: dict[str, Any] = {
            "account_id": self.account,
            "strategy_version_ids": [version_id],
            "instrument_ids": list(instruments) or [self.instrument],
            "venue_ids": ["PAPER"],
            "mode": "PAPER",
            "max_capital": {"amount": "200000", "currency": "INR"},
            "max_loss": {"amount": "20000", "currency": "INR"},
            "time_windows": [],
            "expires_at": (self.h.clock() + timedelta(days=30)).isoformat(),
        } | changes
        made = self.h.risk_client.post("/v1/mandates", headers=self.trader | self.h.key(), json=terms)  # fmt: skip
        assert made.status_code == 201, made.text
        mandate_id = str(made.json()["mandate_id"])
        if approve:
            done = self.h.risk_client.post(f"/v1/mandates/{mandate_id}/approve", headers=self.officer | self.h.key())  # fmt: skip
            assert done.status_code == 200, done.text
        return mandate_id

    def body(self, version_id: str, mandate_id: str, **changes: Any) -> dict[str, Any]:
        return {
            "name": "Test bot",
            "account_id": self.account,
            "strategy_version_id": version_id,
            "mandate_id": mandate_id,
            "instrument_ids": [self.instrument],
            "schedule": {"kind": "CONTINUOUS"},
            "parameters": {"capital": {"amount": "100000", "currency": "INR"}},
        } | changes

    def create(self, spec: dict[str, Any], *, expect: int = 201, **changes: Any) -> dict[str, Any]:
        version_id = changes.pop("version_id", None) or self.registry.add(spec)
        mandate_id = changes.pop("mandate_id", None) or self.mandate(version_id, *changes.get("instrument_ids", []))  # fmt: skip
        response = self.client.post("/v1/bots", headers=self.trader | self.h.key(), json=self.body(version_id, mandate_id, **changes))  # fmt: skip
        assert response.status_code == expect, response.text
        bot: dict[str, Any] = response.json()
        return bot

    def started(self, spec: dict[str, Any], **changes: Any) -> dict[str, Any]:
        return self.act(self.create(spec, **changes)["bot_id"], "start")

    # -- driving -------------------------------------------------------------------------

    def act(self, bot_id: str, action: str, *, expect: int = 200, headers: dict[str, str] | None = None) -> dict[str, Any]:  # fmt: skip
        response = self.client.post(f"/v1/bots/{bot_id}/{action}", headers=(headers or self.trader) | self.h.key())  # fmt: skip
        assert response.status_code == expect, response.text
        bot: dict[str, Any] = response.json()
        return bot

    def get(self, bot_id: str) -> dict[str, Any]:
        response = self.client.get(f"/v1/bots/{bot_id}", headers=self.trader)
        assert response.status_code == 200, response.text
        bot: dict[str, Any] = response.json()
        return bot

    def bar(self, close: str, instrument: str | None = None, *, advance: bool = True) -> None:
        """One more closed one-minute candle at ``close``, with the quote moved to it."""
        instrument = instrument or self.instrument
        if advance:
            self.h.clock.advance(minutes=1)
        now = self.h.clock()
        start = now.replace(second=0, microsecond=0) - MINUTE
        price = Decimal(close)
        series = self.prices.series.setdefault(instrument, [])
        if series and series[-1].start >= start:
            start = series[-1].start + MINUTE
        series.append(
            models.Candle.model_validate(
                {"start": start, "open": price, "high": price + 1, "low": price - 1, "close": price, "volume": "100000"}
            )
        )  # fmt: skip
        self.h.market.set_price(instrument, str(price - Decimal("0.05")), str(price + Decimal("0.05")))  # fmt: skip

    def history(self, *closes: str, instrument: str | None = None) -> None:
        """Candles that closed before now, oldest first, ending one minute ago."""
        instrument = instrument or self.instrument
        end = self.h.clock().replace(second=0, microsecond=0) - MINUTE
        self.prices.series[instrument] = [
            models.Candle.model_validate(
                {"start": end - MINUTE * (len(closes) - n), "open": c, "high": Decimal(c) + 1,
                 "low": Decimal(c) - 1, "close": c, "volume": "100000"}
            )
            for n, c in enumerate(closes)
        ]  # fmt: skip
        last = Decimal(closes[-1])
        self.h.market.set_price(
            instrument, str(last - Decimal("0.05")), str(last + Decimal("0.05"))
        )

    def tick(self, bot_id: str) -> str:
        """One pass now, whatever the schedule says, then the order manager's own pass."""

        async def run() -> str:
            async with self.h.db.tenant(self.tenant) as conn:
                await conn.execute("UPDATE bots SET next_run_at = %s WHERE bot_id = %s", [self.h.clock(), bot_id])  # fmt: skip
            return await self.bots.tick(self.tenant, bot_id)

        result: str = asyncio.run(run())
        self.h.pump()
        return result

    def step(self, bot_id: str, close: str) -> str:
        self.bar(close)
        return self.tick(bot_id)

    def orders(self, bot_id: str) -> list[dict[str, Any]]:
        return self.h.rows(self.tenant, "SELECT * FROM orders WHERE intent ->> 'bot_id' = %s ORDER BY order_id", bot_id)  # fmt: skip

    def runs(self, bot_id: str) -> list[dict[str, Any]]:
        return self.h.rows(self.tenant, "SELECT * FROM bot_runs WHERE bot_id = %s ORDER BY run_id", bot_id)  # fmt: skip


@pytest.fixture
def world(database: testing.TestDatabase) -> Iterator[BotWorld]:
    harness = OmsHarness(database)
    yield BotWorld(harness)
    harness.close()


# -- a bot from creation to its first orders ----------------------------------------------


@pytest.mark.req("V3-01.05")
def test_a_bot_is_created_stopped_and_does_nothing_until_started(world: BotWorld) -> None:
    bot = world.create(DCA)
    assert bot["state"] == "STOPPED" and bot["simulated"] is True and bot["mode"] == "PAPER"
    assert bot["kind"] == "DCA" and bot["open_orders"] == 0
    assert bot["capital"] == bot["cash"] == {"amount": "100000", "currency": "INR"}
    world.history("100", "100")
    assert bot["bot_id"] not in asyncio.run(worker.pump(world.bots))
    assert world.orders(bot["bot_id"]) == []


@pytest.mark.req("V3-01.05", "V3-11.02")
def test_a_started_bot_orders_through_risk_and_the_signed_record(world: BotWorld) -> None:
    """Every order a bot places names the bot, its strategy version and its mandate, is
    approved by the risk service and has a signed record that starts with a rule-bot
    candidate carrying no forecast."""
    world.history("100", "100", "100")
    bot = world.started(DCA)
    assert bot["state"] == "RUNNING"
    assert world.tick(bot["bot_id"]) == "ORDERED"

    (order,) = world.orders(bot["bot_id"])
    intent = order["intent"]
    assert intent["source"] == "BOT" and intent["bot_id"] == bot["bot_id"]
    assert intent["strategy_version_id"] == bot["strategy_version_id"]
    assert intent["mandate_id"] == bot["mandate_id"] and intent["mode"] == "PAPER"
    assert order["state"] == "FILLED" and order["risk_decision_id"]

    timeline = world.h.timeline(world.tenant, order["decision_id"])
    kinds = [kind for kind, _ in timeline]
    assert kinds[0] == "CANDIDATE_ADMITTED" and "RISK_DECIDED" in kinds and "FILL" in kinds
    candidate = timeline[0][1]
    assert candidate["policy_version"] == "bot-rules@1"
    assert candidate["strategy_version"] == bot["strategy_version_id"]
    assert candidate["simulated"] is True
    for claim in ("confidence", "net_edge", "gross_edge", "model_version", "forecast_range"):
        assert candidate.get(claim) is None

    after = world.get(bot["bot_id"])
    (holding,) = after["holdings"]
    # 5,000 at a reference of 100.5 a unit is 49 units, bought at the offer.
    assert holding["quantity"] == "49" and holding["simulated"] is True
    spent = Decimal("100000") - Decimal(after["cash"]["amount"])
    assert spent == 49 * Decimal("100.05") + Decimal(after["fees_paid"]["amount"])
    assert Decimal(after["fees_paid"]["amount"]) > 0
    assert after["recent_activity"][0]["outcome"] == "ORDERED"
    assert after["recent_activity"][0]["order_ids"] == [order["order_id"]]


@pytest.mark.req("V3-01.05")
def test_a_trend_bot_buys_on_its_entry_sells_on_its_exit_and_reports_after_costs(world: BotWorld) -> None:  # fmt: skip
    world.history("100", "100", "100", "100", "100")
    bot = world.started(TREND)
    bot_id = bot["bot_id"]
    assert world.tick(bot_id) == "NO_ACTION"  # flat averages: the rules ask for nothing
    assert world.step(bot_id, "104") == "ORDERED"  # the fast average crosses above the slow
    held = world.get(bot_id)
    (holding,) = held["holdings"]
    # Half of the bot's 100,000 at a reference of 104 x 1.005.
    assert holding["quantity"] == "478"
    assert world.step(bot_id, "106") == "NO_ACTION"
    assert world.step(bot_id, "107") == "NO_ACTION"
    assert world.step(bot_id, "90") == "ORDERED"  # the fast average crosses below: sell all
    done = world.get(bot_id)
    assert done["holdings"] == [] and done["open_orders"] == 0
    buy, sell = world.orders(bot_id)
    assert (buy["intent"]["side"], sell["intent"]["side"]) == ("BUY", "SELL")
    assert sell["intent"]["quantity"] == "478" and sell["state"] == "FILLED"
    # Bought at the offer of 104.05, sold at the bid of 89.95, every fee taken off.
    fees = Decimal(done["fees_paid"]["amount"])
    expected = 478 * (Decimal("89.95") - Decimal("104.05")) - fees
    assert Decimal(done["realized_pnl"]["amount"]) == expected < 0
    assert Decimal(done["cash"]["amount"]) == Decimal("100000") + expected
    # Every candle the bot decided on is on record, the ones without an order too.
    outcomes = [r["outcome"] for r in world.runs(bot_id) if r["bar_at"] is not None]
    assert outcomes == ["NO_ACTION", "ORDERED", "NO_ACTION", "NO_ACTION", "ORDERED"]


def test_a_bot_decides_once_on_a_candle(world: BotWorld) -> None:
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    assert world.tick(bot_id) == "IDLE"
    assert world.tick(bot_id) == "IDLE"
    assert len(world.orders(bot_id)) == 1
    assert world.step(bot_id, "100") == "ORDERED"
    assert len(world.orders(bot_id)) == 2


def test_a_pass_cut_off_after_planning_is_finished_from_the_same_plan(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    """The plan is stored before any order is created. If the service stops there, or half
    way through sending, the next pass sends exactly the stored orders and no others."""
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    real = world.h.oms.process
    calls = 0

    async def dies(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        raise RuntimeError("the process stopped here")

    monkeypatch.setattr(world.h.oms, "process", dies)
    assert world.tick(bot_id) == "FAILED"
    (stuck,) = world.orders(bot_id)
    assert stuck["state"] == "CREATED" and calls == 1
    (run,) = [r for r in world.runs(bot_id) if r["plan"] is not None]
    assert run["outcome"] == "PLANNED"

    monkeypatch.setattr(world.h.oms, "process", real)
    assert world.tick(bot_id) == "ORDERED"
    (order,) = world.orders(bot_id)
    assert order["order_id"] == stuck["order_id"] and order["state"] == "FILLED"
    assert order["client_order_id"] == run["plan"]["orders"][0]["client_order_id"]
    (run,) = [r for r in world.runs(bot_id) if r["plan"] is not None]
    assert run["outcome"] == "ORDERED" and run["order_ids"] == [order["order_id"]]
    assert world.get(bot_id)["holdings"][0]["quantity"] == "49"


# -- pause, resume, stop -------------------------------------------------------------------


@pytest.mark.req("V3-01.05")
def test_pause_resume_and_stop(world: BotWorld) -> None:
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    assert world.tick(bot_id) == "ORDERED"

    paused = world.act(bot_id, "pause")
    assert paused["state"] == "PAUSED" and paused["next_run_at"] is None
    world.bar("100")
    assert world.tick(bot_id) == "SETTLED"
    assert bot_id not in asyncio.run(worker.pump(world.bots))  # nothing out: it is left alone
    assert len(world.orders(bot_id)) == 1
    assert world.act(bot_id, "pause")["state"] == "PAUSED"  # asking twice changes nothing
    world.act(bot_id, "start", expect=409)

    assert world.act(bot_id, "resume")["state"] == "RUNNING"
    assert world.tick(bot_id) == "ORDERED"
    assert len(world.orders(bot_id)) == 2

    stopped = world.act(bot_id, "stop")
    assert stopped["state"] == "STOPPED" and "kept" in stopped["state_reason"]
    assert len(stopped["holdings"]) == 1  # stopping sells nothing
    world.act(bot_id, "resume", expect=409)
    assert world.act(bot_id, "start")["state"] == "RUNNING"
    states = [r["summary"] for r in world.runs(bot_id) if r["outcome"] == "CONTROL"]
    assert len(states) == 6  # created, started, paused, resumed, stopped, started


@pytest.mark.req("V3-11.10")
def test_a_halt_stops_the_bot_until_a_person_resumes_it_after_the_halt_is_lifted(world: BotWorld) -> None:  # fmt: skip
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    halt = world.h.risk_client.post(
        "/v1/risk/halts", headers=world.officer | world.h.key(),
        json={"scope": "BOT", "scope_id": bot_id, "reason": "test"},
    )  # fmt: skip
    assert halt.status_code == 201, halt.text
    world.bar("100")
    assert world.tick(bot_id) == "HALTED"
    halted = world.get(bot_id)
    assert halted["state"] == "HALTED" and "halted" in halted["state_reason"]
    assert halted["recent_activity"][0]["alert"] is True
    assert len(world.orders(bot_id)) == 1
    # It does not come back by itself, and not while the halt stands.
    world.bar("100")
    assert world.tick(bot_id) == "SETTLED"
    assert world.act(bot_id, "resume", expect=409)["code"] == "CONFLICT"
    assert world.get(bot_id)["state"] == "HALTED"

    lifted = world.h.risk_client.post(
        f"/v1/risk/halts/{halt.json()['halt_id']}/resume", headers=world.officer | world.h.key(),
        json={"approval_note": "checked", "reconciliation_confirmed": True},
    )  # fmt: skip
    assert lifted.status_code == 200, lifted.text
    assert world.get(bot_id)["state"] == "HALTED"
    assert world.act(bot_id, "resume")["state"] == "RUNNING"
    assert world.tick(bot_id) == "ORDERED"


# -- when something is wrong, the bot does less, never more -------------------------------


@pytest.mark.req("V3-11.02")
def test_without_an_approved_mandate_no_order_leaves_and_the_bot_stops(world: BotWorld) -> None:
    world.history("100", "100")
    version_id = world.registry.add(DCA)
    proposed_only = world.mandate(version_id, approve=False)
    bot_id = world.started(DCA, version_id=version_id, mandate_id=proposed_only)["bot_id"]
    assert world.tick(bot_id) == "HALTED"
    (order,) = world.orders(bot_id)
    assert order["state"] == "RISK_REJECTED" and "INELIGIBLE" in order["reason_codes"]
    assert order["venue_order_id"] is None
    bot = world.get(bot_id)
    assert bot["state"] == "HALTED" and "mandate" in bot["state_reason"]
    assert bot["holdings"] == [] and bot["cash"] == bot["capital"]
    assert bot["recent_activity"][0]["alert"] is True


@pytest.mark.req("V3-11.02")
def test_a_mandate_for_another_strategy_version_or_instrument_does_not_cover_the_bot(world: BotWorld) -> None:  # fmt: skip
    world.history("100", "100")
    other_version = world.registry.add(DCA)
    wrong = world.mandate(other_version)
    bot_id = world.started(DCA, mandate_id=wrong)["bot_id"]
    assert world.tick(bot_id) == "HALTED"
    assert [o["state"] for o in world.orders(bot_id)] == ["RISK_REJECTED"]


@pytest.mark.req("V3-11.01")
@pytest.mark.parametrize("broken", ["risk", "prices", "registry"])
def test_when_a_service_does_not_answer_the_bot_decides_nothing(world: BotWorld, broken: str) -> None:  # fmt: skip
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    if broken == "risk":
        saved, world.h.oms.risk = world.h.oms.risk, None
    elif broken == "prices":
        world.prices.down = True
    else:
        world.registry.down = True
    for _ in range(MAX_FAILURES + 2):
        assert world.tick(bot_id) == "SKIPPED"
    assert world.orders(bot_id) == []
    bot = world.get(bot_id)
    assert bot["state"] == "RUNNING" and "did not answer" in bot["state_reason"]
    # Said once, not on every look.
    assert len([r for r in world.runs(bot_id) if r["outcome"] == "SKIPPED"]) == 1

    if broken == "risk":
        world.h.oms.risk = saved
    world.prices.down = world.registry.down = False
    assert world.tick(bot_id) == "ORDERED"
    assert world.get(bot_id)["state_reason"] is None


def test_a_bot_that_keeps_failing_stops_with_an_alert(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("a defect")

    monkeypatch.setattr(world.bots, "_plan", broken)
    results = [world.tick(bot_id) for _ in range(MAX_FAILURES)]
    assert results == ["FAILED"] * (MAX_FAILURES - 1) + ["ERROR"]
    bot = world.get(bot_id)
    assert bot["state"] == "ERROR" and bot["recent_activity"][0]["alert"] is True
    assert "a defect" not in bot["state_reason"]  # the detail is in the log, not shown to the user
    assert world.orders(bot_id) == []
    monkeypatch.undo()
    assert world.tick(bot_id) == "SETTLED"  # it stays stopped until a person starts it
    assert world.act(bot_id, "start")["state"] == "RUNNING"
    assert world.tick(bot_id) == "ORDERED"


@pytest.mark.req("V3-13.18")
def test_a_suspended_strategy_stops_its_bots(world: BotWorld) -> None:
    world.history("100", "100")
    bot = world.started(DCA)
    world.registry.versions[bot["strategy_version_id"]]["status"] = "SUSPENDED"
    assert world.tick(bot["bot_id"]) == "HALTED"
    assert "suspended" in world.get(bot["bot_id"])["state_reason"]
    assert world.orders(bot["bot_id"]) == []
    world.create(DCA, version_id=bot["strategy_version_id"], expect=409)


def test_a_bot_never_acts_on_an_old_candle_or_one_still_forming(world: BotWorld) -> None:
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    world.h.clock.advance(minutes=30)  # the newest candle is now half an hour old
    assert world.tick(bot_id) == "SKIPPED"
    assert world.orders(bot_id) == []
    assert "too old" in world.get(bot_id)["recent_activity"][0]["summary"]
    assert world.tick(bot_id) == "IDLE"  # said once
    # A candle that has not closed yet is not there for the bot.
    forming = world.h.clock().replace(second=0, microsecond=0)
    world.prices.series[world.instrument].append(
        models.Candle.model_validate({"start": forming, "open": "50", "high": "51", "low": "49", "close": "50", "volume": "1"})
    )  # fmt: skip
    assert world.tick(bot_id) == "IDLE"
    assert world.orders(bot_id) == []


def test_a_bot_spends_only_what_it_was_given_and_sells_only_what_it_bought(world: BotWorld) -> None:  # fmt: skip
    """The account is worth a million and holds other positions. The bot has 12,000."""
    world.history("100", "100")
    by_hand = world.h.client.post(
        "/v1/orders", headers=world.trader | world.h.key(),
        json=world.h.request(world.account, world.instrument, type="MARKET", quantity="500"),
    )  # fmt: skip
    assert by_hand.status_code == 202 and by_hand.json()["state"] == "FILLED"
    spec = spec_of("DCA", {"amount": "5000", "every_bars": 1, "take_profit_pct": "3"})
    bot_id = world.started(spec, parameters={"capital": {"amount": "12000", "currency": "INR"}})["bot_id"]  # fmt: skip
    assert world.tick(bot_id) == "ORDERED"
    assert world.step(bot_id, "100") == "ORDERED"
    # 2,000 and a bit is left: the third buy is cut to what the bot still has.
    assert world.step(bot_id, "100") == "ORDERED"
    quantities = [o["intent"]["quantity"] for o in world.orders(bot_id)]
    assert quantities == ["49", "49", "21"]
    assert world.step(bot_id, "100") == "NO_ACTION"
    bot = world.get(bot_id)
    assert "below the smallest order" in bot["recent_activity"][0]["summary"]
    assert Decimal(bot["cash"]["amount"]) >= 0
    assert bot["holdings"][0]["quantity"] == "119"
    # Take profit: it sells its own 119 units, not the 500 bought by hand.
    assert world.step(bot_id, "110") == "ORDERED"
    sell = world.orders(bot_id)[-1]
    assert sell["intent"]["side"] == "SELL" and sell["intent"]["quantity"] == "119"
    assert world.get(bot_id)["holdings"] == []


# -- who may do what -----------------------------------------------------------------------


@pytest.mark.req("V3-03.04")
def test_only_someone_who_may_trade_the_account_creates_and_controls_its_bots(world: BotWorld) -> None:  # fmt: skip
    bot = world.create(DCA)
    bot_id = bot["bot_id"]
    version_id, mandate_id = bot["strategy_version_id"], bot["mandate_id"]
    h = world.h
    researcher = h.user(world.tenant, R.RESEARCHER, account=world.account)
    elsewhere = h.user(world.tenant, account=new_id("account"))
    other_tenant = h.user(new_id("tenant"), account=world.account)
    body = world.body(version_id, mandate_id)

    assert world.client.post("/v1/bots", headers=h.key(), json=body).status_code == 401
    assert world.client.post("/v1/bots", headers=researcher | h.key(), json=body).status_code == 403
    assert world.client.post("/v1/bots", headers=elsewhere | h.key(), json=body).status_code == 403
    world.act(bot_id, "start", headers=researcher, expect=403)
    world.act(bot_id, "start", headers=elsewhere, expect=404)
    world.act(bot_id, "start", headers=other_tenant, expect=404)
    assert world.client.get(f"/v1/bots/{bot_id}", headers=elsewhere).status_code == 404
    assert world.client.get(f"/v1/bots/{bot_id}", headers=other_tenant).status_code == 404
    assert world.client.get("/v1/bots", headers=other_tenant).json()["items"] == []
    assert world.client.get("/v1/bots", headers=elsewhere).json()["items"] == []
    # The risk officer sees every bot of the tenant and cannot run one.
    listed = world.client.get("/v1/bots", headers=world.officer).json()["items"]
    assert [b["bot_id"] for b in listed] == [bot_id]
    world.act(bot_id, "start", headers=world.officer, expect=403)
    assert world.get(bot_id)["state"] == "STOPPED"
    # The tenant never comes from the request.
    assert world.client.post("/v1/bots", headers=world.trader | h.key(), json=body | {"tenant_id": new_id("tenant")}).status_code == 422  # fmt: skip


def test_the_database_keeps_one_tenants_bots_from_another(world: BotWorld) -> None:
    bot_id = world.create(DCA)["bot_id"]

    async def read(tenant: str | None) -> tuple[int, int]:
        scope = world.h.db.tenant(tenant) if tenant else world.h.db.no_tenant()
        async with scope as conn:
            bots = await (await conn.execute("SELECT 1 FROM bots WHERE bot_id = %s", [bot_id])).fetchall()  # fmt: skip
            runs = await (await conn.execute("SELECT 1 FROM bot_runs WHERE bot_id = %s", [bot_id])).fetchall()  # fmt: skip
            return len(bots), len(runs)

    assert asyncio.run(read(world.tenant)) == (1, 1)
    assert asyncio.run(read(new_id("tenant"))) == (0, 0)
    assert asyncio.run(read(None)) == (0, 0)


@pytest.mark.req("V3-13.01")
def test_creating_a_bot_twice_with_one_key_makes_one_bot(world: BotWorld) -> None:
    version_id = world.registry.add(DCA)
    body = world.body(version_id, world.mandate(version_id))
    key = world.h.key()
    first = world.client.post("/v1/bots", headers=world.trader | key, json=body)
    again = world.client.post("/v1/bots", headers=world.trader | key, json=body)
    assert first.status_code == again.status_code == 201
    assert first.json()["bot_id"] == again.json()["bot_id"]
    other = world.client.post("/v1/bots", headers=world.trader | key, json=body | {"name": "Another"})  # fmt: skip
    assert other.status_code == 409
    assert len(world.client.get("/v1/bots", headers=world.trader).json()["items"]) == 1


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"schedule": {"kind": "INTERVAL"}}, "interval_seconds"),
        ({"schedule": {"kind": "CRON", "cron": "61 * * * *"}}, "outside"),
        ({"schedule": {"kind": "CONTINUOUS", "timezone": "Mars/Olympus"}}, "time zone"),
        ({"parameters": {}}, "capital"),
        ({"parameters": {"capital": {"amount": "0", "currency": "INR"}}}, "above zero"),
        ({"parameters": {"capital": {"amount": "1000", "currency": "USD"}}}, "priced in INR"),
        ({"parameters": {"capital": {"amount": "1000", "currency": "INR"}, "leverage": 5}}, "Unknown parameter"),
        ({"parameters": {"capital": {"amount": "1000", "currency": "INR"}, "tunable": {"params.amount": "999999"}}}, "tunable"),
    ],
)  # fmt: skip
def test_a_bot_that_could_not_be_run_safely_is_refused(world: BotWorld, change: dict[str, Any], message: str) -> None:  # fmt: skip
    refused = world.create(DCA, expect=422, **change)
    assert message in refused["detail"]


def test_a_bot_needs_a_real_version_real_instruments_and_a_strategy_that_fits(world: BotWorld) -> None:  # fmt: skip
    version_id = world.registry.add(DCA)
    mandate_id = world.mandate(version_id)
    post = lambda body: world.client.post(
        "/v1/bots", headers=world.trader | world.h.key(), json=body
    )  # noqa: E731
    assert post(world.body(new_id("strategy_version"), mandate_id)).status_code == 404
    assert post(world.body(version_id, mandate_id, instrument_ids=[new_id("instrument")])).status_code == 404  # fmt: skip
    second = world.h.market.add("OTHER")
    grid = spec_of("GRID", {"lower": "90", "upper": "110", "levels": 5, "order_amount": "5000"})
    refused = world.create(grid, expect=422, instrument_ids=[world.instrument, second])
    assert "exactly one instrument" in refused["detail"]
    # A version whose stored rules no longer match their hash is never run.
    tampered = world.registry.add(DCA)
    world.registry.versions[tampered]["version"]["spec"] = DCA | {"interval": "5m"}
    assert post(world.body(tampered, world.mandate(tampered))).status_code == 409
    world.registry.down = True
    assert post(world.body(version_id, mandate_id)).status_code == 503


@pytest.mark.req("V3-07.03")
def test_every_change_of_a_bot_is_published_as_a_simulated_event(world: BotWorld) -> None:
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    world.tick(bot_id)
    world.act(bot_id, "stop")
    rows = world.h.rows(
        world.tenant, "SELECT envelope FROM outbox WHERE topic = 'bot.state/v1' AND envelope ->> 'correlation_id' = %s ORDER BY outbox_id", bot_id,
    )  # fmt: skip
    envelopes = [row["envelope"] for row in rows]
    assert [e["payload"]["state"] for e in envelopes] == [
        "STOPPED",
        "RUNNING",
        "RUNNING",
        "STOPPED",
    ]
    assert all(e["simulated"] is True and e["payload"]["simulated"] is True for e in envelopes)
    assert all(e["tenant_id"] == world.tenant and e["producer"] == "oms" for e in envelopes)
    assert [e["sequence"] for e in envelopes] == sorted(e["sequence"] for e in envelopes)
    assert envelopes[2]["payload"]["holdings"][0]["quantity"] == "49"


# -- the scheduler -------------------------------------------------------------------------


def test_the_scheduler_runs_due_bots_of_every_tenant_and_leaves_the_rest(database: testing.TestDatabase) -> None:  # fmt: skip
    harness = OmsHarness(database)
    try:
        first = BotWorld(harness)
        second = BotWorld(harness)
        # One runtime serves both tenants: it reads the same registry and the same candles.
        second.registry.versions = first.registry.versions
        second.prices.series = first.prices.series
        first.history("100", "100")
        second.history("100", "100")
        a = first.started(DCA)["bot_id"]
        b = second.started(DCA, schedule={"kind": "INTERVAL", "interval_seconds": 3600})["bot_id"]
        stopped = first.create(DCA)["bot_id"]

        round_one = asyncio.run(worker.pump(first.bots))
        assert round_one[a] == round_one[b] == "ORDERED" and stopped not in round_one
        harness.pump()
        round_two = asyncio.run(worker.pump(first.bots))
        assert a not in round_two and b not in round_two  # neither is due again yet
        harness.clock.advance(seconds=20)
        assert asyncio.run(worker.pump(first.bots)).get(a) == "IDLE"
        assert b not in asyncio.run(worker.pump(first.bots))  # the hourly one waits
        assert first.get(a)["last_heartbeat_at"] is not None
        assert len(first.orders(a)) == len(second.orders(b)) == 1
    finally:
        harness.close()
