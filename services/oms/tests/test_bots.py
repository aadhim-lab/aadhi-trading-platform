"""Bots on the real order manager, risk service and Passport, with a real PostgreSQL and the
simulated venue. Only the strategy registry and the candles are stand-ins."""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms.bots import worker
from aadhi_oms.bots.core import MAX_FAILURES, Bots, _no_new_candle_yet
from aadhi_oms.main import create_app
from aadhi_oms.orders.ports import Unavailable
from aadhi_oms.testing import OmsHarness
from aadhi_research.strategy.spec import parse_spec
from aadhi_sdk import canonical, testing
from aadhi_sdk.ids import new_id
from fastapi import FastAPI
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
        self.autopilot: models.GuidedSelection | None = None
        self.autopilot_down = False

    def add(self, spec: dict[str, Any], *, approved: bool = True) -> str:
        version_id = new_id("strategy_version")
        digest, author = canonical.sha256_hex(spec), new_id("user")
        review = {
            "status": "APPROVED", "spec_hash": digest, "decided_by": new_id("user"),
            "decided_at": datetime.now(UTC), "independent": True,
        }  # fmt: skip
        self.versions[version_id] = {
            "strategy_id": new_id("strategy"), "name": "Test", "kind": spec["kind"], "status": "DRAFT",
            "version": {
                "strategy_version_id": version_id, "strategy_id": new_id("strategy"), "version": 1,
                "spec": spec, "spec_hash": digest, "sdk_version": "strategy-sdk@1.0.0",
                "created_by": author, "created_at": datetime.now(UTC),
                "review": review if approved else None,
            },
        }  # fmt: skip
        return version_id

    async def version(self, tenant_id: str, strategy_version_id: str) -> models.StrategyVersionDetail | None:  # fmt: skip
        if self.down:
            raise Unavailable("research")
        found = self.versions.get(strategy_version_id)
        return models.StrategyVersionDetail.model_validate(found) if found else None

    async def selection(self, tenant_id: str, guided_start_id: str) -> models.GuidedSelection | None:  # fmt: skip
        if self.down or self.autopilot_down:
            raise Unavailable("research")
        pilot = self.autopilot
        return pilot if pilot is not None and pilot.guided_start_id == guided_start_id else None


class Candles:
    """Stands in for the data service's candles. Instruments come from the harness."""

    def __init__(self, harness: OmsHarness) -> None:
        self.h = harness
        self.series: dict[str, list[models.Candle]] = {}
        self.down = False
        self.asked: list[tuple[datetime, datetime]] = []
        # Splits and bonus issues on record: instrument -> [(first candle in the new shares, factor)].
        # ``series`` holds prices as they traded.
        self.splits: dict[str, list[tuple[datetime, Decimal]]] = {}

    async def adjusted_candles(self, tenant_id: str, instrument_id: str, interval: str, start: datetime, end: datetime) -> tuple[list[models.Candle], str]:  # fmt: skip
        """As the data service does it: every candle before an ex-date in the later shares."""
        if self.down:
            raise Unavailable("data")
        self.asked.append((start, end))
        found = [c for c in self.series.get(instrument_id, []) if start <= c.start < end]
        if len(found) > 10_000:  # the real reader gives up after 20 pages of 500
            raise Unavailable("candles: too many pages")
        actions = sorted(self.splits.get(instrument_id, []))
        restated = []
        for candle in found:
            factor = Decimal(1)
            for ex_start, by in actions:
                if candle.start < ex_start:
                    factor *= by
            restated.append(candle.model_copy(update={
                "open": candle.open / factor, "high": candle.high / factor, "low": candle.low / factor,
                "close": candle.close / factor, "volume": candle.volume * factor,
            }) if factor != 1 else candle)  # fmt: skip
        return restated, canonical.sha256_hex([[at.isoformat(), str(by)] for at, by in actions])

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        if self.down:
            raise Unavailable("data")
        return self.h.market.instruments.get(instrument_id)

    async def quote(self, tenant_id: str, instrument_id: str) -> models.Quote | None:
        return (await self.h.market.quotes(tenant_id, [instrument_id])).get(instrument_id)

    async def quotes(self, tenant_id: str, instrument_ids: list[str]) -> dict[str, models.Quote]:
        if self.down:
            raise Unavailable("data")
        return await self.h.market.quotes(tenant_id, instrument_ids)

    async def candles(self, tenant_id: str, instrument_id: str, interval: str, start: datetime, end: datetime) -> list[models.Candle]:  # fmt: skip
        if self.down:
            raise Unavailable("data")
        return [c for c in self.series.get(instrument_id, []) if start <= c.start < end]


class Signals:
    """Stands in for research's signal endpoint and records what it was told."""

    def __init__(self) -> None:
        self.told: list[tuple[dict[str, Any], str]] = []
        self.known = True
        self.down = False

    async def submit(self, tenant_id: str, signal: dict[str, Any], key: str) -> bool:
        if self.down:
            raise Unavailable("research")
        self.told.append((signal, key))
        return self.known


class BotWorld:
    """One tenant with a funded account, an approved mandate and a bot runtime."""

    def __init__(self, harness: OmsHarness) -> None:
        self.h = harness
        self.tenant, self.account, self.instrument = harness.open()
        self.trader = harness.user(self.tenant, account=self.account)
        self.officer = harness.user(self.tenant, R.RISK_OFFICER, account=self.account)
        self.registry, self.prices = Registry(), Candles(harness)
        self.signals = Signals()
        self.bots = Bots(harness.oms, strategies=self.registry, prices=self.prices, signals=self.signals, mandates=harness.rebalancer.mandates)  # fmt: skip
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
            result = await self.bots.tick(self.tenant, bot_id)
            await self.bots.told()  # the loop ends here; in the service it keeps running
            return result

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


def _early_in_the_minute(harness: OmsHarness, second: float = 5) -> None:
    """Moves the test clock forward to just after the next minute begins.

    The clock runs on real time, and these tests lay candles out by the minute and then
    act. A minute that turned in between made the candles one minute older than the test
    meant, which once failed a test that counts reads. A test now has 55 seconds.
    """
    now = harness.clock()
    harness.clock.advance(seconds=60 - now.second - now.microsecond / 1e6 + second)


@pytest.fixture
def world(database: testing.TestDatabase) -> Iterator[BotWorld]:
    harness = OmsHarness(database)
    _early_in_the_minute(harness)
    made = BotWorld(harness)
    yield made
    # The tests share one database, and the scheduler visits every tenant's bots. A bot left
    # behind with orders out would be visited by a later test, whose venue never saw them.
    made.h.rows(made.tenant, "UPDATE bots SET state = 'STOPPED', book = jsonb_set(book, '{working}', '{}') RETURNING bot_id")  # fmt: skip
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


@pytest.mark.req("V3-04.12")
def test_a_bot_reads_its_history_only_when_a_candle_can_be_new(world: BotWorld) -> None:
    """A server full of bots on daily candles kept the data service busy all day with the same
    long answer. Between two candles a bot asks only whether the shares changed."""
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    assert world.step(bot_id, "100") == "ORDERED"
    minute = timedelta(minutes=1)
    world.prices.asked.clear()
    assert world.tick(bot_id) == "IDLE"
    assert [end - start for start, end in world.prices.asked] == [minute]
    assert world.step(bot_id, "100") == "ORDERED", "the next candle is decided on at once"
    assert max(end - start for start, end in world.prices.asked) > 10 * minute


@pytest.mark.parametrize(
    ("instruments", "interval", "after", "waits"),
    [
        (1, timedelta(minutes=1), timedelta(seconds=119), True),
        (1, timedelta(minutes=1), timedelta(seconds=120), False),
        (1, timedelta(days=1), timedelta(hours=46, minutes=59), True),
        # The night the clocks go forward a day of trading starts after 23 hours.
        (1, timedelta(days=1), timedelta(hours=47), False),
        # Another instrument's candle can start between two of the first.
        (2, timedelta(hours=1), timedelta(minutes=61), False),
    ],
)
def test_the_wait_for_a_new_candle_never_outlasts_it(
    instruments: int, interval: timedelta, after: timedelta, waits: bool
) -> None:
    last = datetime(2026, 12, 28, tzinfo=UTC)
    row = {"last_bar_at": last, "instrument_ids": ["ins"] * instruments}
    assert _no_new_candle_yet(row, interval, last + after) is waits
    assert _no_new_candle_yet(row | {"last_bar_at": None}, interval, last + after) is False


def test_a_bot_decides_once_on_a_candle(world: BotWorld) -> None:
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    assert world.tick(bot_id) == "IDLE"
    assert world.tick(bot_id) == "IDLE"
    assert len(world.orders(bot_id)) == 1
    assert world.step(bot_id, "100") == "ORDERED"
    assert len(world.orders(bot_id)) == 2


@pytest.mark.req("V3-04.12")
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

    def post(body: dict[str, Any]) -> Any:
        return world.client.post("/v1/bots", headers=world.trader | world.h.key(), json=body)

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


@pytest.mark.req("V3-04.12")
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


# -- the five bots (WP-16) -----------------------------------------------------------------


@pytest.mark.req("V3-02.12")
def test_a_grid_bot_rests_buys_below_the_price_and_sells_one_level_up(world: BotWorld) -> None:
    grid = spec_of("GRID", {"lower": "90", "upper": "110", "levels": 5, "order_amount": "5000"})
    world.history("101", "101")
    bot_id = world.started(grid)["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    resting = {int(Decimal(o["intent"]["limit_price"])): o for o in world.orders(bot_id)}
    # Levels at 90, 95, 100, 105, 110: a buy rests at every level below 101.
    assert sorted(resting) == [90, 95, 100]
    assert all(o["state"] in ("ACKNOWLEDGED", "WORKING") and o["intent"]["time_in_force"] == "GTC" for o in resting.values())  # fmt: skip
    assert [o["intent"]["quantity"] for o in (resting[90], resting[95], resting[100])] == ["55", "52", "50"]  # fmt: skip
    bot = world.get(bot_id)
    assert bot["open_orders"] == 3 and bot["holdings"] == []
    assert world.step(bot_id, "101") == "NO_ACTION"  # the grid is already as the rules want it
    assert len(world.orders(bot_id)) == 3

    # The price falls through 100: the venue fills that buy, and the bot rests a sell at 105.
    world.bar("99")
    world.h.pump()
    assert world.tick(bot_id) == "ORDERED"
    bot = world.get(bot_id)
    assert bot["holdings"][0]["quantity"] == "50"
    sell = world.orders(bot_id)[-1]
    assert (sell["intent"]["side"], Decimal(sell["intent"]["limit_price"]), sell["intent"]["quantity"]) == ("SELL", 105, "50")  # fmt: skip

    # The price rises through 105: the sell fills and the level is bought again lower down.
    world.bar("106")
    world.h.pump()
    assert world.tick(bot_id) == "ORDERED"
    bot = world.get(bot_id)
    assert bot["holdings"] == []
    fees = Decimal(bot["fees_paid"]["amount"])
    # The market had moved past both limits, so the venue filled at the quotes it had:
    # bought at the offer of 99.05 and sold at the bid of 105.95.
    assert Decimal(bot["realized_pnl"]["amount"]) == 50 * (Decimal("105.95") - Decimal("99.05")) - fees  # fmt: skip
    again = [(o["intent"]["side"], int(Decimal(o["intent"]["limit_price"]))) for o in world.orders(bot_id)[-2:]]  # fmt: skip
    assert again == [("BUY", 100), ("BUY", 105)]  # both levels are below 106 and free again

    # Stopping takes every resting order out of the market.
    stopped = world.act(bot_id, "stop")
    world.h.pump()
    world.tick(bot_id)
    assert stopped["state"] == "STOPPED" and world.get(bot_id)["open_orders"] == 0
    open_now = [o for o in world.orders(bot_id) if o["state"] not in ("FILLED", "CANCELED")]
    assert open_now == []


@pytest.mark.req("V3-04.12")
def test_a_grid_bot_continues_after_a_restart_of_the_service(world: BotWorld) -> None:
    """A new runtime holds nothing but the database. It knows which levels are held."""
    grid = spec_of("GRID", {"lower": "90", "upper": "110", "levels": 5, "order_amount": "5000"})
    world.history("101", "101")
    bot_id = world.started(grid)["bot_id"]
    world.tick(bot_id)
    world.bar("99")
    world.h.pump()  # the buy at 100 fills while no bot runtime is looking

    restarted = Bots(world.h.oms, strategies=world.registry, prices=world.prices)
    world.bots = restarted
    assert world.tick(bot_id) == "ORDERED"
    sell = world.orders(bot_id)[-1]
    assert (sell["intent"]["side"], Decimal(sell["intent"]["limit_price"])) == ("SELL", 105)
    assert world.get(bot_id)["holdings"][0]["quantity"] == "50"
    assert len(world.orders(bot_id)) == 4  # three buys and one sell, none twice


@pytest.mark.req("V3-02.12")
def test_a_momentum_bot_with_a_stop_keeps_a_protective_order_in_the_market(world: BotWorld) -> None:  # fmt: skip
    momentum = spec_of(
        "MOMENTUM",
        {
            "indicators": {"change": {"type": "ROC", "period": 2}},
            "entry": {"left": {"indicator": "change"}, "op": "GT", "right": {"value": "3"}},
            "allocation_pct": "40",
        },
        risk={"stop_loss_pct": "5"},
    )  # fmt: skip
    world.history("100", "100", "100")
    bot_id = world.started(momentum)["bot_id"]
    assert world.tick(bot_id) == "NO_ACTION"
    assert world.step(bot_id, "104") == "ORDERED"  # up 4% over two candles
    quantity = world.get(bot_id)["holdings"][0]["quantity"]
    assert world.step(bot_id, "104") == "ORDERED"  # now it holds: the stop goes in
    stop = world.orders(bot_id)[-1]
    assert (stop["intent"]["side"], stop["intent"]["type"], stop["intent"]["quantity"]) == ("SELL", "STOP", quantity)  # fmt: skip
    average = Decimal(world.get(bot_id)["holdings"][0]["average_cost"]["amount"])
    assert Decimal(stop["intent"]["stop_price"]) <= average * Decimal("0.95")
    assert world.step(bot_id, "104") == "NO_ACTION"  # the same stop stays; it is not sent again
    assert world.get(bot_id)["open_orders"] == 1

    # The price drops through the stop: the venue sells, the bot is flat.
    world.bar("95")
    world.h.pump()
    world.tick(bot_id)
    bot = world.get(bot_id)
    assert bot["holdings"] == [] and Decimal(bot["realized_pnl"]["amount"]) < 0


@pytest.mark.req("V3-02.12", "V3-09.07")
def test_a_rebalancing_bot_trades_back_to_its_weights_inside_its_mandate(world: BotWorld) -> None:
    second = world.h.market.add("OTHER")
    weights = spec_of("REBALANCING", {"weights": {world.instrument: "60", second: "40"}, "threshold_pct": "5"})  # fmt: skip
    world.history("100", "100")
    world.history("200", "200", instrument=second)
    bot_id = world.started(weights, instrument_ids=[world.instrument, second])["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    first_orders = world.orders(bot_id)
    assert {o["intent"]["source"] for o in first_orders} == {"REBALANCE"}
    held = {h["instrument_id"]: Decimal(h["quantity"]) for h in world.get(bot_id)["holdings"]}
    # 60,000 and 40,000 of 100,000, sized half a percent above the last close.
    assert held == {world.instrument: Decimal(597), second: Decimal(199)}

    # Nothing drifted: nothing to do.
    world.bar("100")
    world.bar("200", second, advance=False)
    assert world.tick(bot_id) == "NO_ACTION"

    # The first instrument rises by a third. Its share is now far above 60%: sell some of
    # it and buy the other.
    world.bar("134")
    world.bar("200", second, advance=False)
    assert world.tick(bot_id) == "ORDERED"
    sides = [(o["intent"]["instrument_id"], o["intent"]["side"]) for o in world.orders(bot_id)[len(first_orders):]]  # fmt: skip
    assert sides == [(world.instrument, "SELL"), (second, "BUY")]
    bot = world.get(bot_id)
    held = {h["instrument_id"]: Decimal(h["quantity"]) for h in bot["holdings"]}
    value = {world.instrument: held[world.instrument] * 134, second: held[second] * 200}
    share = value[world.instrument] / (sum(value.values()) + Decimal(bot["cash"]["amount"]))
    assert Decimal("0.57") < share < Decimal("0.63")


@pytest.mark.req("V3-02.12")
def test_a_dca_bot_stops_buying_at_its_limit(world: BotWorld) -> None:
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]  # three buys at most
    results = [world.tick(bot_id)] + [world.step(bot_id, "100") for _ in range(4)]
    assert results == ["ORDERED", "ORDERED", "ORDERED", "NO_ACTION", "NO_ACTION"]
    assert world.get(bot_id)["holdings"][0]["quantity"] == "147"


def test_risk_limits_bind_a_bot_like_anyone_else(database: testing.TestDatabase) -> None:
    """The bot's own capital is not a licence: an order above the account's limit is refused
    by risk, recorded, and nothing reaches the venue."""
    harness = OmsHarness(database)
    try:
        world = BotWorld(harness)
        officer_policy = harness.risk_client.get(f"/v1/risk/policies/{world.account}", headers=world.officer)  # fmt: skip
        assert officer_policy.status_code == 200
        big = spec_of("DCA", {"amount": "150000", "every_bars": 1})
        world.history("100", "100")
        bot_id = world.started(big, parameters={"capital": {"amount": "180000", "currency": "INR"}})["bot_id"]  # fmt: skip
        assert world.tick(bot_id) == "NO_ACTION"
        (order,) = world.orders(bot_id)
        assert order["state"] == "RISK_REJECTED" and "RISK_LIMIT" in order["reason_codes"]
        bot = world.get(bot_id)
        assert bot["state"] == "RUNNING" and bot["holdings"] == []
        assert "refused" in bot["recent_activity"][0]["summary"]
        kinds = [kind for kind, _ in harness.timeline(world.tenant, order["decision_id"])]
        assert kinds[:2] == ["CANDIDATE_ADMITTED", "RISK_DECIDED"] and "FILL" not in kinds
    finally:
        harness.close()


# -- a stored plan is never sent late ------------------------------------------------------


def cut_off(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> str:
    """A running DCA bot whose pass stopped after the plan was stored and its order created,
    before risk or the venue saw anything."""
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]

    async def dies(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the process stopped here")

    with monkeypatch.context() as patch:
        patch.setattr(world.h.oms, "process", dies)
        assert world.tick(bot_id) == "FAILED"
    assert [o["state"] for o in world.orders(bot_id)] == ["CREATED"]
    return bot_id


def nothing_was_sent(world: BotWorld, bot_id: str) -> None:
    (order,) = world.orders(bot_id)
    # Cancelled before risk or the venue ever saw it; the order manager then lets it expire.
    assert order["state"] in ("CREATED", "EXPIRED") and order["cancel_requested"] is True
    assert order["venue_order_id"] is None and order["risk_decision_id"] is None
    (run,) = [r for r in world.runs(bot_id) if r["plan"] is not None]
    assert run["outcome"] == "NO_ACTION" and run["alert"] is True and "dropped" in run["summary"]
    bot = world.get(bot_id)
    assert bot["holdings"] == [] and bot["cash"] == bot["capital"]


@pytest.mark.req("V3-04.12")
@pytest.mark.parametrize("action", ["pause", "stop"])
def test_a_plan_left_unfinished_is_dropped_when_the_bot_is_paused_or_stopped(world: BotWorld, monkeypatch: pytest.MonkeyPatch, action: str) -> None:  # fmt: skip
    bot_id = cut_off(world, monkeypatch)
    world.act(bot_id, action)
    nothing_was_sent(world, bot_id)
    # Back on, it decides afresh on the next candle; the old plan is gone for good.
    world.act(bot_id, "resume" if action == "pause" else "start")
    assert world.tick(bot_id) == "IDLE"
    nothing_was_sent(world, bot_id)
    assert world.step(bot_id, "100") == "ORDERED"
    assert [o["state"] for o in world.orders(bot_id)] == ["EXPIRED", "FILLED"]


@pytest.mark.req("V3-04.12")
def test_a_plan_that_has_grown_old_is_dropped_not_sent(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = cut_off(world, monkeypatch)
    world.h.clock.advance(minutes=30)  # an outage; the plan's candle is long past
    assert world.tick(bot_id) == "DROPPED"
    nothing_was_sent(world, bot_id)
    assert world.get(bot_id)["state"] == "RUNNING"


@pytest.mark.req("V3-11.10")
def test_a_halt_or_a_suspension_comes_before_a_stored_plan(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = cut_off(world, monkeypatch)
    halt = world.h.risk_client.post(
        "/v1/risk/halts", headers=world.officer | world.h.key(),
        json={"scope": "TENANT", "reason": "test"},
    )  # fmt: skip
    assert halt.status_code == 201, halt.text
    assert world.tick(bot_id) == "HALTED"
    nothing_was_sent(world, bot_id)


@pytest.mark.req("V3-13.18")
def test_a_suspension_comes_before_a_stored_plan(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = cut_off(world, monkeypatch)
    version_id = world.get(bot_id)["strategy_version_id"]
    world.registry.versions[version_id]["status"] = "SUSPENDED"
    assert world.tick(bot_id) == "HALTED"
    nothing_was_sent(world, bot_id)


@pytest.mark.req("V3-11.10", "V3-04.12")
def test_a_bot_halted_by_the_kill_switch_is_still_halted_after_a_restart(world: BotWorld) -> None:
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    halt = world.h.risk_client.post(
        "/v1/risk/halts", headers=world.officer | world.h.key(),
        json={"scope": "ACCOUNT", "scope_id": world.account, "reason": "kill switch"},
    )  # fmt: skip
    assert halt.status_code == 201, halt.text
    world.bar("100")
    assert world.tick(bot_id) == "HALTED"

    # The service restarts with the halt still active: a new runtime, the same database.
    world.bots = Bots(world.h.oms, strategies=world.registry, prices=world.prices)
    world.client = TestClient(create_app(world.h.oms, world.bots))
    for _ in range(3):
        world.bar("100")
        assert world.tick(bot_id) == "SETTLED"
        assert bot_id not in asyncio.run(worker.pump(world.bots))
    assert world.get(bot_id)["state"] == "HALTED"
    assert len(world.orders(bot_id)) == 1
    world.act(bot_id, "resume", expect=409)
    world.act(bot_id, "start", expect=409)


@pytest.mark.req("V3-04.12")
def test_a_bot_on_one_minute_candles_of_a_market_open_all_day_reads_only_what_it_needs(world: BotWorld) -> None:  # fmt: skip
    # Start with a new minute: if one ends while the long history is made, its newest candle is a
    # minute older than the bot expects and the bot rightly reads once more.
    world.h.clock.advance(seconds=60 - world.h.clock().second)
    world.history(*["100"] * (60 * 24 * 30))  # thirty days, every minute
    bot_id = world.started(DCA)["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    asked = world.prices.asked
    assert len(asked) == 1 and asked[0][1] - asked[0][0] < timedelta(hours=2)


@pytest.mark.req("V3-04.12")
def test_a_bot_reads_further_back_when_the_market_was_closed(world: BotWorld) -> None:
    world.history(*["100"] * 80)
    recent = world.prices.series[world.instrument]
    # The first fifty candles belong to a session three days earlier.
    world.prices.series[world.instrument] = [
        c.model_copy(update={"start": c.start - timedelta(days=3)}) for c in recent[:50]
    ] + recent[50:]
    bot_id = world.started(DCA)["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    asked = world.prices.asked
    assert len(asked) > 1 and asked[-1][0] <= recent[0].start - timedelta(days=3)
    assert all(later[1] == earlier[0] for earlier, later in itertools.pairwise(asked))


@pytest.mark.req("V3-09.16")
def test_research_is_told_what_the_rules_decided_after_the_bot_has_finished(world: BotWorld) -> None:  # fmt: skip
    world.history("100", "100")
    bot = world.started(DCA)
    assert world.tick(bot["bot_id"]) == "ORDERED"
    [order] = world.orders(bot["bot_id"])
    [(signal, key)] = world.signals.told
    closed = world.prices.series[world.instrument][-1].start + MINUTE
    assert signal == {
        "account_id": world.account, "strategy_version_id": bot["strategy_version_id"],
        "instrument_id": world.instrument, "venue_id": "PAPER",
        "asset_class": world.h.market.instruments[world.instrument].asset_class.value,
        "side": "BUY", "quantity": order["intent"]["quantity"],
        "currency": world.h.market.instruments[world.instrument].quote_currency,
        "bar_time": closed.isoformat(), "expiry_time": (closed + MINUTE).isoformat(),
        "mode": "PAPER",
    }  # fmt: skip
    # No forecast, confidence or price is sent: research works those out from its own tests.
    assert not {"forecast", "confidence", "expected_return", "price", "signal_id"} & set(signal)
    assert key == f"{order['intent']['client_order_id']}-signal"
    # Nothing is told when the rules ask for nothing.
    world.act(bot["bot_id"], "pause")
    assert len(world.signals.told) == 1


@pytest.mark.req("V3-09.16", "V3-05.08")
@pytest.mark.req("V3-09.12")
def test_a_sale_tells_research_what_the_bot_held_when_it_decided(world: BotWorld) -> None:
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(TREND)["bot_id"]
    world.tick(bot_id)
    assert world.step(bot_id, "104") == "ORDERED"
    world.step(bot_id, "106")
    world.step(bot_id, "107")
    assert world.step(bot_id, "90") == "ORDERED"
    bought, sold = (signal for signal, _ in world.signals.told)
    assert (bought["side"], sold["side"]) == ("BUY", "SELL")
    # The holding as it was before the sale, not what is left once the sale has filled.
    assert world.get(bot_id)["holdings"] == []
    assert sold["available_quantity"] == sold["quantity"] == "478"
    assert "available_quantity" not in bought and "short_sale" not in sold
    # It goes to research only: the order and its signed candidate are as they were.
    _, sale = world.orders(bot_id)
    assert "available_quantity" not in sale["intent"] and "held" not in sale["intent"]


def test_telling_research_never_changes_what_the_bot_does(world: BotWorld) -> None:
    world.history("100", "100")
    world.signals.down = True
    bot_id = world.started(DCA)["bot_id"]
    assert [world.tick(bot_id), world.step(bot_id, "100")] == ["ORDERED", "ORDERED"]
    assert [o["state"] for o in world.orders(bot_id)] == ["FILLED", "FILLED"]
    assert world.signals.told == [] and world.get(bot_id)["state"] == "RUNNING"
    quiet = BotWorld(world.h)
    quiet.bots.signals = None
    quiet.history("100", "100")
    assert quiet.tick(quiet.started(DCA)["bot_id"]) == "ORDERED"


@pytest.mark.req("V3-09.16")
def test_a_version_without_a_tested_forecast_is_not_asked_about_again_for_an_hour(world: BotWorld) -> None:  # fmt: skip
    world.history("100", "100")
    world.signals.known = False
    bot_id = world.started(DCA)["bot_id"]
    assert [world.tick(bot_id), world.step(bot_id, "100")] == ["ORDERED", "ORDERED"]
    assert len(world.signals.told) == 1
    assert len(world.bots._untested) == 1
    world.h.clock.advance(minutes=61)
    world.history("100", "100")
    world.signals.known = True
    assert world.tick(bot_id) == "ORDERED"
    assert len(world.signals.told) == 2
    assert world.bots._untested == {}  # the passed hour is forgotten, not kept for ever


class TestedPurchases(Signals):
    """Research as it answers today: tested trades are purchases, so a sale has no forecast."""

    async def submit(self, tenant_id: str, signal: dict[str, Any], key: str) -> bool:
        self.known = signal["side"] == "BUY"
        return await super().submit(tenant_id, signal, key)


@pytest.mark.req("V3-09.17", "V3-09.16")
def test_a_sale_without_a_forecast_does_not_silence_the_purchase_that_follows(world: BotWorld) -> None:  # fmt: skip
    world.bots.signals = world.signals = TestedPurchases()
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(TREND)["bot_id"]
    world.tick(bot_id)
    for price in ("104", "106", "107", "90"):
        world.step(bot_id, price)
    assert [signal["side"] for signal, _ in world.signals.told] == ["BUY", "SELL"]
    assert world.bots._untested == {}, "a sale says nothing about the version's tests"
    # Minutes later, well inside the hour: the next purchase is told as well.
    for price in ("104", "112", "120"):
        world.step(bot_id, price)
        if len(world.signals.told) > 2:
            break
    orders = world.orders(bot_id)
    assert [o["intent"]["side"] for o in orders] == ["BUY", "SELL", "BUY"]
    assert [(s["side"], s["quantity"]) for s, _ in world.signals.told] == [
        (o["intent"]["side"], o["intent"]["quantity"]) for o in orders
    ]


@pytest.mark.req("V3-09.17", "V3-09.16")
def test_a_sale_told_first_does_not_stop_the_purchase_of_the_same_candle(world: BotWorld) -> None:
    world.bots.signals = world.signals = TestedPurchases()
    second = world.h.market.add("OTHER")
    weights = spec_of("REBALANCING", {"weights": {world.instrument: "60", second: "40"}, "threshold_pct": "5"})  # fmt: skip
    world.history("100", "100")
    world.history("200", "200", instrument=second)
    bot_id = world.started(weights, instrument_ids=[world.instrument, second])["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    before = len(world.signals.told)
    world.bar("134")
    world.bar("200", second, advance=False)
    assert world.tick(bot_id) == "ORDERED"
    assert [(s["instrument_id"], s["side"]) for s, _ in world.signals.told[before:]] == [
        (world.instrument, "SELL"), (second, "BUY"),
    ]  # fmt: skip


@pytest.mark.req("V3-09.16")
def test_shutdown_lets_a_signal_on_its_way_arrive(world: BotWorld) -> None:
    class Slow(Signals):
        async def submit(self, tenant_id: str, signal: dict[str, Any], key: str) -> bool:
            await asyncio.sleep(0.05)
            return await super().submit(tenant_id, signal, key)

    world.bots.signals = world.signals = Slow()
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    app = FastAPI()
    worker.attach_scheduler(app, world.bots, interval_seconds=3600)

    async def run() -> None:
        async with world.h.db.tenant(world.tenant) as conn:
            await conn.execute("UPDATE bots SET next_run_at = %s WHERE bot_id = %s", [world.h.clock(), bot_id])  # fmt: skip
        assert await world.bots.tick(world.tenant, bot_id) == "ORDERED"
        assert world.signals.told == []  # the pass did not wait for research
        for stop in app.router.on_shutdown:
            await stop()

    asyncio.run(run())
    assert len(world.signals.told) == 1


# -- splits and bonus issues: decide on restated history, order at the traded price --------


def _split_from_the_newest_candle(world: BotWorld, factor: int = 2) -> None:
    """Put a split on record that took effect with the newest candle."""
    newest = world.prices.series[world.instrument][-1].start
    world.prices.splits.setdefault(world.instrument, []).append((newest, Decimal(factor)))


@pytest.mark.req("V3-04.12")
def test_a_split_in_the_history_is_not_a_fall_and_the_order_is_sized_on_the_traded_price(world: BotWorld) -> None:  # fmt: skip
    """The share traded at 200 and split two for one. Read as traded, the averages would
    still be far above the price and the rules would see no entry."""
    world.history("200", "200", "200", "200", "100")
    _split_from_the_newest_candle(world)
    bot_id = world.started(TREND)["bot_id"]
    assert world.tick(bot_id) == "NO_ACTION"  # in today's shares the price never moved
    assert world.step(bot_id, "104") == "ORDERED"  # the fast average crosses above the slow
    (holding,) = world.get(bot_id)["holdings"]
    # Half of the bot's 100,000 at the price as it trades now, 104 x 1.005: as without a split.
    assert holding["quantity"] == "478"
    (order,) = world.orders(bot_id)
    assert order["intent"]["side"] == "BUY" and order["state"] == "FILLED"


@pytest.mark.req("V3-04.12")
def test_a_bot_that_holds_shares_stops_when_their_number_changes_and_never_sells_on_the_drop(world: BotWorld) -> None:  # fmt: skip
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(TREND)["bot_id"]
    assert [world.tick(bot_id), world.step(bot_id, "104")] == ["NO_ACTION", "ORDERED"]
    world.bar("52")  # as traded, half the price: a two-for-one split, not a loss
    _split_from_the_newest_candle(world)
    assert world.tick(bot_id) == "HALTED"
    shown = world.get(bot_id)
    assert shown["state"] == "HALTED" and "split or bonus issue changed the number of shares" in shown["state_reason"]  # fmt: skip
    assert "set up a new one" in shown["state_reason"]  # it says what to do
    assert len(world.orders(bot_id)) == 1 and shown["open_orders"] == 0  # no sale on the drop
    # Its record is still in the old shares, so switching it on again changes nothing.
    world.act(bot_id, "resume")
    assert world.tick(bot_id) == "HALTED"
    assert len(world.orders(bot_id)) == 1


@pytest.mark.req("V3-04.12")
def test_a_bot_that_holds_nothing_carries_on_in_the_new_shares(world: BotWorld) -> None:
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(TREND)["bot_id"]
    assert world.tick(bot_id) == "NO_ACTION"
    world.bar("50")
    _split_from_the_newest_candle(world)
    assert world.tick(bot_id) == "NO_ACTION"  # 100 before the split is 50 after it: flat
    assert world.step(bot_id, "52") == "ORDERED"
    (holding,) = world.get(bot_id)["holdings"]
    assert holding["quantity"] == "956"  # half of 100,000 at 52 x 1.005


@pytest.mark.req("V3-04.12")
def test_on_the_day_of_a_split_before_a_candle_closes_in_the_new_shares_nothing_stops(world: BotWorld) -> None:  # fmt: skip
    """The ex-date is reached, every closed candle is from before it and is restated, and
    the share already trades at the new price. A bot that holds nothing is not halted."""
    world.history("100", "100", "100", "100", "100")
    seasoned = world.started(TREND)["bot_id"]
    assert world.tick(seasoned) == "NO_ACTION"
    after_newest = world.prices.series[world.instrument][-1].start + MINUTE
    world.prices.splits[world.instrument] = [(after_newest, Decimal(2))]
    world.h.market.set_price(world.instrument, "49.95", "50.05")
    fresh = world.started(TREND)["bot_id"]
    assert world.tick(fresh) == "NO_ACTION" and world.get(fresh)["state"] == "RUNNING"
    assert (
        world.tick(seasoned) in ("IDLE", "NO_ACTION") and world.get(seasoned)["state"] == "RUNNING"
    )
    assert world.step(fresh, "52") == "ORDERED"
    (holding,) = world.get(fresh)["holdings"]
    assert holding["quantity"] == "956"  # half of 100,000 at 52 x 1.005, the price that trades


@pytest.mark.req("V3-04.12")
def test_a_plan_stored_before_a_split_is_dropped_not_sent(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    bot_id = cut_off(world, monkeypatch)
    _split_from_the_newest_candle(world)
    assert world.tick(bot_id) == "DROPPED"
    nothing_was_sent(world, bot_id)
    assert any("split or bonus issue changed the shares" in run["summary"] for run in world.runs(bot_id))  # fmt: skip
    assert world.get(bot_id)["state"] == "RUNNING"


@pytest.mark.req("V3-04.12")
def test_a_holding_bot_stops_for_a_split_even_while_its_market_is_closed(world: BotWorld) -> None:
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(TREND)["bot_id"]
    assert [world.tick(bot_id), world.step(bot_id, "104")] == ["NO_ACTION", "ORDERED"]
    _split_from_the_newest_candle(world)  # recorded with no new candle: the bot would idle
    assert world.tick(bot_id) == "HALTED"
    assert "changed the number of shares" in world.get(bot_id)["state_reason"]


@pytest.mark.req("V3-04.12")
def test_history_that_ends_far_from_the_price_that_trades_now_is_not_acted_on(world: BotWorld) -> None:  # fmt: skip
    """As when history is restated for a split the quote does not show. An order sized on
    it would be twice too large, so the bot decides nothing and stops."""
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(TREND)["bot_id"]
    assert world.tick(bot_id) == "NO_ACTION"
    world.bar("104")
    world.prices.splits[world.instrument] = [(world.h.clock() + timedelta(days=1), Decimal(2))]
    assert world.tick(bot_id) == "HALTED"
    shown = world.get(bot_id)
    assert (
        "ends far from the price it trades at now" in shown["state_reason"]
        and world.orders(bot_id) == []
    )


# -- only an approved version is run (Version 3.0 section 8.1, step 7) --------------------


@pytest.mark.req("V3-08.07")
def test_a_bot_is_not_started_on_a_version_nobody_approved(world: BotWorld) -> None:
    world.history("100", "100")
    version_id = world.registry.add(DCA, approved=False)
    bot_id = world.create(DCA, version_id=version_id)["bot_id"]  # it may be prepared
    refused = world.act(bot_id, "start", expect=409)
    assert "has not been approved" in refused["detail"]
    assert "second person" in refused["detail"]  # it says what to do about it
    assert world.get(bot_id)["state"] == "STOPPED" and world.orders(bot_id) == []
    assert bot_id not in asyncio.run(worker.pump(world.bots))  # and it never starts by itself
    # Once it is approved the same bot starts and trades.
    held = world.registry.versions[version_id]["version"]
    held["review"] = {
        "status": "APPROVED", "spec_hash": held["spec_hash"], "decided_by": new_id("user"),
        "decided_at": datetime.now(UTC), "independent": True,
    }  # fmt: skip
    world.act(bot_id, "start")
    assert world.tick(bot_id) == "ORDERED"


@pytest.mark.req("V3-08.07")
@pytest.mark.parametrize("review", [None, "REJECTED", "OTHER_HASH"])
def test_a_running_bot_stops_deciding_when_its_version_is_not_approved(world: BotWorld, review: str | None) -> None:  # fmt: skip
    world.history("100", "100")
    bot = world.started(DCA)
    held = world.registry.versions[bot["strategy_version_id"]]["version"]
    if review is None:
        held["review"] = None
    elif review == "REJECTED":
        held["review"] = held["review"] | {"status": "REJECTED"}
    else:  # an approval that was given for another specification
        held["review"] = held["review"] | {"spec_hash": "0" * 64}
    assert world.tick(bot["bot_id"]) == "HALTED"
    shown = world.get(bot["bot_id"])
    assert shown["state"] == "HALTED" and "has not been approved" in shown["state_reason"]
    assert world.orders(bot["bot_id"]) == []
    world.act(bot["bot_id"], "resume", expect=409)


@pytest.mark.req("V3-08.07")
def test_a_bot_that_loses_its_approval_also_takes_its_resting_orders_out_of_the_market(world: BotWorld) -> None:  # fmt: skip
    """Orders already resting at the venue could still fill for a version nobody approved."""
    grid = spec_of("GRID", {"lower": "90", "upper": "110", "levels": 5, "order_amount": "5000"})
    world.history("101", "101")
    bot = world.started(grid)
    assert world.tick(bot["bot_id"]) == "ORDERED"
    assert world.get(bot["bot_id"])["open_orders"] > 0
    world.registry.versions[bot["strategy_version_id"]]["version"]["review"] = None
    # No new candle has closed: without the check the bot would only idle and keep its orders.
    assert world.tick(bot["bot_id"]) == "HALTED"
    shown = world.get(bot["bot_id"])
    assert shown["state"] == "HALTED" and "has not been approved" in shown["state_reason"]
    assert shown["open_orders"] == 0
    assert {o["state"] for o in world.orders(bot["bot_id"])} == {"CANCELED"}


GRID_5 = spec_of("GRID", {"lower": "90", "upper": "110", "levels": 5, "order_amount": "5000"})


@pytest.mark.req("V3-13.18")
def test_suspending_a_strategy_takes_its_bots_resting_orders_out_of_the_market(world: BotWorld) -> None:  # fmt: skip
    """A resting buy that fills afterwards would add exposure for something just switched off."""
    world.history("101", "101")
    bot = world.started(GRID_5)
    assert world.tick(bot["bot_id"]) == "ORDERED" and world.get(bot["bot_id"])["open_orders"] == 3
    world.registry.versions[bot["strategy_version_id"]]["status"] = "SUSPENDED"
    assert world.tick(bot["bot_id"]) == "HALTED"
    assert world.get(bot["bot_id"])["open_orders"] == 0
    assert {o["state"] for o in world.orders(bot["bot_id"])} == {"CANCELED"}


@pytest.mark.req("V3-08.07")
def test_a_cancel_that_fails_is_asked_for_again_until_the_orders_are_out(world: BotWorld, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    world.history("101", "101")
    bot = world.started(GRID_5)
    bot_id = bot["bot_id"]
    assert world.tick(bot_id) == "ORDERED"
    world.registry.versions[bot["strategy_version_id"]]["version"]["review"] = None
    real, failed = world.h.oms.cancel, []

    async def fails_once(tenant_id: str, order_id: str, *args: Any, **kwargs: Any) -> Any:
        if not failed:
            failed.append(order_id)
            raise RuntimeError("the venue did not answer")
        return await real(tenant_id, order_id, *args, **kwargs)

    monkeypatch.setattr(world.h.oms, "cancel", fails_once)
    assert world.tick(bot_id) == "HALTED"
    left = world.get(bot_id)
    assert left["state"] == "HALTED" and left["open_orders"] == 1  # one cancel did not get through
    # The scheduler still visits a halted bot with orders out, and asks again.
    world.h.clock.advance(minutes=1)
    assert (world.tenant, bot_id) in asyncio.run(worker.due(world.bots))
    assert world.tick(bot_id) == "SETTLED"
    assert world.get(bot_id)["open_orders"] == 0
    assert {o["state"] for o in world.orders(bot_id)} == {"CANCELED"}
    # Switched on again by a person after the approval, it places its orders afresh.
    held = world.registry.versions[bot["strategy_version_id"]]["version"]
    held["review"] = {
        "status": "APPROVED", "spec_hash": held["spec_hash"], "decided_by": new_id("user"),
        "decided_at": datetime.now(UTC), "independent": True,
    }  # fmt: skip
    world.act(bot_id, "resume")
    world.bar("101")
    assert world.tick(bot_id) == "ORDERED" and world.get(bot_id)["open_orders"] == 3


# -- after the permission has ended --------------------------------------------------------


@pytest.mark.req("V3-11.02", "V3-02.12")
def test_after_its_permission_ended_a_bot_sells_by_its_rules_and_buys_nothing(
    world: BotWorld,
) -> None:
    world.history("100", "100", "100", "100", "100")
    version_id = world.registry.add(TREND)
    ends = world.h.clock() + timedelta(minutes=2, seconds=30)
    mandate = world.mandate(version_id, expires_at=ends.isoformat())
    bot_id = world.started(TREND, version_id=version_id, mandate_id=mandate)["bot_id"]
    world.tick(bot_id)
    assert world.step(bot_id, "104") == "ORDERED"
    assert world.get(bot_id)["stand_by_reason"] is None
    world.step(bot_id, "106")
    world.step(bot_id, "107")  # the end date has passed
    waiting = world.get(bot_id)
    assert waiting["state"] == "RUNNING" and "permission" in waiting["stand_by_reason"]
    assert waiting["holdings"] != [], "nothing is sold because the date came"
    told = [r for r in world.runs(bot_id) if "permission of this bot has ended" in r["summary"]]
    assert len(told) == 1 and told[0]["alert"] is True
    assert world.step(bot_id, "90") == "ORDERED"
    assert [o["intent"]["side"] for o in world.orders(bot_id)] == ["BUY", "SELL"]
    assert world.get(bot_id)["holdings"] == []
    # The rules want to buy again. The bot leaves it out and stays as it is.
    for close in ("90", "110", "130", "150"):
        world.step(bot_id, close)
    assert len(world.orders(bot_id)) == 2 and world.get(bot_id)["state"] == "RUNNING"


@pytest.mark.req("V3-11.02", "V3-02.12")
def test_a_stop_loss_is_placed_and_fills_after_the_permission_ended(world: BotWorld) -> None:
    momentum = spec_of(
        "MOMENTUM",
        {
            "indicators": {"change": {"type": "ROC", "period": 2}},
            "entry": {"left": {"indicator": "change"}, "op": "GT", "right": {"value": "3"}},
            "allocation_pct": "40",
        },
        risk={"stop_loss_pct": "5"},
    )  # fmt: skip
    world.history("100", "100", "100")
    version_id = world.registry.add(momentum)
    ends = world.h.clock() + timedelta(minutes=1, seconds=30)
    mandate = world.mandate(version_id, expires_at=ends.isoformat())
    bot_id = world.started(momentum, version_id=version_id, mandate_id=mandate)["bot_id"]
    world.tick(bot_id)
    assert world.step(bot_id, "104") == "ORDERED"
    assert world.step(bot_id, "104") == "ORDERED", "the stop goes in after the end date"
    stop = world.orders(bot_id)[-1]
    assert (stop["intent"]["side"], stop["intent"]["type"]) == ("SELL", "STOP")
    assert stop["created_at"] > ends and world.get(bot_id)["open_orders"] == 1
    world.bar("95")
    world.h.pump()
    world.tick(bot_id)
    bot = world.get(bot_id)
    assert bot["holdings"] == [] and bot["state"] == "RUNNING"


@pytest.mark.req("V3-11.02")
def test_a_permission_that_ends_during_a_pass_does_not_halt_the_bot(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.history("100", "100")
    version_id = world.registry.add(DCA)
    ends = world.h.clock() + timedelta(seconds=30)
    mandate = world.mandate(version_id, expires_at=ends.isoformat())
    bot_id = world.started(DCA, version_id=version_id, mandate_id=mandate)["bot_id"]
    real = world.h.oms.process

    async def late(*args: Any, **kwargs: Any) -> Any:
        world.h.clock.advance(seconds=31)
        return await real(*args, **kwargs)

    monkeypatch.setattr(world.h.oms, "process", late)
    world.tick(bot_id)
    monkeypatch.setattr(world.h.oms, "process", real)
    (order,) = world.orders(bot_id)
    assert order["state"] in ("RISK_REJECTED", "EXPIRED"), order["reason_codes"]
    assert world.get(bot_id)["state"] == "RUNNING"
    world.step(bot_id, "100")
    assert len(world.orders(bot_id)) == 1 and world.get(bot_id)["stand_by_reason"]


@pytest.mark.req("V3-11.02")
def test_a_withdrawn_permission_still_stops_a_bot_that_wants_to_sell(world: BotWorld) -> None:
    world.history("100", "100", "100", "100", "100")
    bot = world.started(TREND)
    bot_id = bot["bot_id"]
    world.tick(bot_id)
    assert world.step(bot_id, "104") == "ORDERED"
    world.h.risk_client.post(f"/v1/mandates/{bot['mandate_id']}/revoke", headers=world.trader | world.h.key())  # fmt: skip
    world.step(bot_id, "90")
    held = world.get(bot_id)
    assert held["state"] == "HALTED" and held["holdings"] != []


@pytest.mark.req("V3-11.02")
def test_a_resting_buy_leaves_the_market_when_the_permission_ends(world: BotWorld) -> None:
    grid = spec_of("GRID", {"lower": "90", "upper": "110", "levels": 5, "order_amount": "5000"})
    world.history("100", "100")
    version_id = world.registry.add(grid)
    ends = world.h.clock() + timedelta(seconds=30)
    mandate = world.mandate(version_id, expires_at=ends.isoformat())
    bot_id = world.started(grid, version_id=version_id, mandate_id=mandate)["bot_id"]
    world.tick(bot_id)
    assert world.get(bot_id)["open_orders"] > 0
    world.step(bot_id, "100")
    world.tick(bot_id)
    assert world.get(bot_id)["open_orders"] == 0 and world.get(bot_id)["state"] == "RUNNING"


@pytest.mark.req("V3-11.02", "V3-11.09")
def test_while_the_end_of_its_permission_cannot_be_read_a_bot_orders_nothing(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.history("100", "100")
    bot_id = world.started(DCA)["bot_id"]
    port = world.bots.mandates
    assert port is not None
    real = port.mandate

    async def silent(*args: Any) -> Any:
        raise Unavailable("mandates")

    monkeypatch.setattr(port, "mandate", silent)
    world.tick(bot_id)
    assert world.orders(bot_id) == [] and world.get(bot_id)["state"] == "RUNNING"
    monkeypatch.setattr(port, "mandate", real)
    assert world.tick(bot_id) == "ORDERED"


@pytest.mark.req("V3-11.02")
def test_many_buys_refused_because_the_permission_just_ended_do_not_halt_the_bot(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    grid = spec_of("GRID", {"lower": "50", "upper": "101", "levels": 9, "order_amount": "2000"})
    world.history("100", "100")
    version_id = world.registry.add(grid)
    ends = world.h.clock() + timedelta(seconds=30)
    mandate = world.mandate(version_id, expires_at=ends.isoformat())
    bot_id = world.started(grid, version_id=version_id, mandate_id=mandate)["bot_id"]
    real, late = world.h.oms.process, [31]

    async def process(*args: Any, **kwargs: Any) -> Any:
        if late:
            world.h.clock.advance(seconds=late.pop())
        return await real(*args, **kwargs)

    monkeypatch.setattr(world.h.oms, "process", process)
    world.tick(bot_id)
    assert len(world.orders(bot_id)) == 1, "after the first refusal it asks for no other buy"
    assert world.get(bot_id)["state"] == "RUNNING"


# -- an exit while a protective order rests ------------------------------------------------


def _with_a_resting_stop(world: BotWorld, *, minutes: float = 5000) -> str:
    """A trend bot that bought and has its stop loss, far below, in the market."""
    spec = spec_of("TREND_FOLLOWING", TREND["params"], risk={"stop_loss_pct": "20"})
    world.history("100", "100", "100", "100", "100")
    version_id = world.registry.add(spec)
    ends = world.h.clock() + timedelta(minutes=minutes)
    mandate = world.mandate(version_id, expires_at=ends.isoformat())
    bot_id = str(world.started(spec, version_id=version_id, mandate_id=mandate)["bot_id"])
    world.tick(bot_id)
    for close in ("104", "106", "107"):
        world.step(bot_id, close)
    assert [(o["intent"]["side"], o["intent"]["type"]) for o in world.orders(bot_id)] == [
        ("BUY", "MARKET"), ("SELL", "STOP"),
    ]  # fmt: skip
    return bot_id


@pytest.mark.req("V3-02.12", "V3-11.02")
@pytest.mark.parametrize("minutes", [2.5, 5000], ids=["permission ended", "permission stands"])
def test_the_exit_rule_sells_although_a_stop_loss_rests(world: BotWorld, minutes: float) -> None:
    bot_id = _with_a_resting_stop(world, minutes=minutes)
    quantity = world.get(bot_id)["holdings"][0]["quantity"]
    assert world.step(bot_id, "90") == "ORDERED"
    _, stop, leaving = world.orders(bot_id)
    assert stop["state"] == "CANCELED"
    assert (leaving["intent"]["type"], leaving["intent"]["quantity"]) == ("MARKET", quantity)
    bot = world.get(bot_id)
    assert (bot["holdings"], bot["open_orders"], bot["state"]) == ([], 0, "RUNNING")


class _NoAnswer(Exception):
    pass


async def _silent(*args: Any, **kwargs: Any) -> Any:
    raise _NoAnswer


@pytest.mark.req("V3-02.12", "V3-09.02")
def test_an_exit_waits_for_the_cancel_of_the_stop_and_then_goes(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot_id = _with_a_resting_stop(world)
    with monkeypatch.context() as venue:
        venue.setattr(world.h.oms.venue, "cancel", _silent)
        assert world.step(bot_id, "90") == "WAITING"
        assert world.tick(bot_id) == "WAITING"
        assert len(world.orders(bot_id)) == 2, "never two sells for the same units"
    world.h.pump()
    assert world.tick(bot_id) == "ORDERED", "in the same candle, as soon as the cancel is known"
    assert world.get(bot_id)["holdings"] == [] and len(world.orders(bot_id)) == 3
    (run,) = [r for r in world.runs(bot_id) if r["outcome"] == "ORDERED"][-1:]
    assert run["order_ids"] == [world.orders(bot_id)[-1]["order_id"]]


@pytest.mark.req("V3-02.12", "V3-09.02")
def test_a_stop_that_sells_before_its_cancel_leaves_nothing_for_the_exit(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot_id = _with_a_resting_stop(world)
    with monkeypatch.context() as venue:
        venue.setattr(world.h.oms.venue, "cancel", _silent)
        assert world.step(bot_id, "90") == "WAITING"
    world.h.market.set_price(world.instrument, "79.95", "80.05")  # through the stop
    world.h.pump()
    world.tick(bot_id)
    world.step(bot_id, "80")
    bot = world.get(bot_id)
    sold = sum(Decimal(o["filled_quantity"]) for o in world.orders(bot_id) if o["intent"]["side"] == "SELL")  # fmt: skip
    bought = Decimal(world.orders(bot_id)[0]["filled_quantity"])
    assert bot["holdings"] == [] and sold == bought and bot["state"] == "RUNNING"


@pytest.mark.req("V3-02.12", "V3-09.02")
def test_an_exit_whose_plan_grew_old_is_asked_for_again(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rules cross on one candle only. The cancel is not confirmed until that candle is
    too old to act on; the bot still leaves, on the next one."""
    bot_id = _with_a_resting_stop(world)
    with monkeypatch.context() as venue:
        venue.setattr(world.h.oms.venue, "cancel", _silent)
        assert world.step(bot_id, "90") == "WAITING"
        for close in ("89", "89", "89", "89"):
            world.bar(close)
        assert world.tick(bot_id) == "DROPPED"
    world.h.pump()
    assert world.step(bot_id, "89") == "ORDERED"
    assert world.get(bot_id)["holdings"] == []
    assert world.step(bot_id, "89") == "NO_ACTION", "and it is done"


@pytest.mark.req("V3-02.12", "V3-11.02")
def test_an_exit_that_risk_refused_is_asked_for_again(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot_id = _with_a_resting_stop(world)
    with monkeypatch.context() as risk:
        assert world.h.oms.risk is not None
        risk.setattr(world.h.oms.risk, "reserve", _unavailable)
        world.step(bot_id, "90")
    assert world.orders(bot_id)[-1]["state"] == "RISK_REJECTED"
    assert world.step(bot_id, "89") == "ORDERED"
    assert world.get(bot_id)["holdings"] == []


async def _unavailable(*args: Any, **kwargs: Any) -> Any:
    raise Unavailable("risk")


@pytest.mark.req("V3-02.12", "V3-09.07")
def test_a_stop_and_a_take_profit_never_both_sell(world: BotWorld) -> None:
    """Only the stop rests in the market. The target is compared with each close."""
    risk = {"stop_loss_pct": "20", "take_profit_pct": "20"}
    spec = spec_of("TREND_FOLLOWING", TREND["params"], risk=risk)
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(spec)["bot_id"]
    world.tick(bot_id)
    for close in ("104", "106", "107"):
        world.step(bot_id, close)
    assert [o["intent"]["type"] for o in world.orders(bot_id)] == ["MARKET", "STOP"]
    assert world.step(bot_id, "130") == "ORDERED"
    buy, stop, target = world.orders(bot_id)
    assert stop["state"] == "CANCELED" and target["filled_quantity"] == buy["filled_quantity"]
    bot = world.get(bot_id)
    assert bot["holdings"] == [] and Decimal(bot["realized_pnl"]["amount"]) > 0


@pytest.mark.req("V3-02.12", "V3-11.02")
def test_a_trailing_stop_is_raised_after_the_permission_ended(world: BotWorld) -> None:
    spec = spec_of("TREND_FOLLOWING", TREND["params"], risk={"trailing_stop_pct": "10"})
    world.history("100", "100", "100", "100", "100")
    version_id = world.registry.add(spec)
    ends = world.h.clock() + timedelta(minutes=2, seconds=30)
    mandate = world.mandate(version_id, expires_at=ends.isoformat())
    bot_id = world.started(spec, version_id=version_id, mandate_id=mandate)["bot_id"]
    world.tick(bot_id)
    for close in ("104", "106", "110", "115"):
        world.step(bot_id, close)
        assert world.get(bot_id)["state"] == "RUNNING"
    assert all(o["state"] != "RISK_REJECTED" for o in world.orders(bot_id))
    last = world.orders(bot_id)[-1]
    assert (last["state"], Decimal(last["intent"]["stop_price"])) == ("WORKING", Decimal("103.5"))
    assert world.get(bot_id)["open_orders"] == 1


@pytest.mark.req("V3-02.12", "V3-11.02")
def test_an_exit_waits_until_risk_knows_that_the_stop_is_gone(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    bot_id = _with_a_resting_stop(world, minutes=2.5)
    assert world.h.oms.risk is not None
    real = world.h.oms.risk.reservation

    async def no_release(tenant: str, reservation: str, action: str, *rest: Any) -> Any:
        if action == "release":
            raise Unavailable("risk")
        return await real(tenant, reservation, action, *rest)

    with monkeypatch.context() as risk:
        risk.setattr(world.h.oms.risk, "reservation", no_release)
        assert world.step(bot_id, "90") == "WAITING"
        assert len(world.orders(bot_id)) == 2
    assert world.tick(bot_id) == "ORDERED"
    assert world.get(bot_id)["holdings"] == [] and world.get(bot_id)["state"] == "RUNNING"


@pytest.mark.req("V3-02.12", "V3-09.02")
@pytest.mark.parametrize("cut_off", [False, True])
def test_an_exit_that_waited_long_goes_as_a_fresh_decision(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch, cut_off: bool
) -> None:
    """A record is signed for a minute only. The wait for the cancel does not use it up, and a
    pass cut off after sending repeats the same order."""
    bot_id = _with_a_resting_stop(world)
    with monkeypatch.context() as venue:
        venue.setattr(world.h.oms.venue, "cancel", _silent)
        assert world.step(bot_id, "90") == "WAITING"
    world.h.clock.advance(seconds=100)
    world.h.market.set_price(world.instrument, "89.95", "90.05")
    world.h.pump()
    if cut_off:
        real = world.h.oms.process

        async def dies(*args: Any, **kwargs: Any) -> Any:
            await real(*args, **kwargs)
            raise RuntimeError("the process stopped here")

        with monkeypatch.context() as process:
            process.setattr(world.h.oms, "process", dies)
            assert world.tick(bot_id) == "FAILED"
    assert world.tick(bot_id) == "ORDERED"
    bot = world.get(bot_id)
    assert bot["holdings"] == [] and len(world.orders(bot_id)) == 3
    assert world.orders(bot_id)[-1]["state"] == "FILLED"


@pytest.mark.req("V3-02.12", "V3-09.02")
def test_a_raised_trailing_stop_goes_in_after_a_long_wait(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = spec_of("TREND_FOLLOWING", TREND["params"], risk={"trailing_stop_pct": "10"})
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(spec)["bot_id"]
    world.tick(bot_id)
    world.step(bot_id, "104")
    world.step(bot_id, "106")
    with monkeypatch.context() as venue:
        venue.setattr(world.h.oms.venue, "cancel", _silent)
        assert world.step(bot_id, "115") == "WAITING"
    world.h.clock.advance(seconds=100)
    world.h.market.set_price(world.instrument, "114.95", "115.05")
    world.h.pump()
    assert world.tick(bot_id) == "ORDERED"
    last = world.orders(bot_id)[-1]
    assert (last["state"], Decimal(last["intent"]["stop_price"])) == ("WORKING", Decimal("103.5"))
    assert world.get(bot_id)["open_orders"] == 1


# -- the goal the strategy was written for -------------------------------------------------


@pytest.mark.req("V3-08.01")
@pytest.mark.parametrize(
    ("goal", "answer"),
    [
        ({}, None),
        ({"market": "CRYPTO"}, "is not in the market this strategy is written for"),
        ({"capital": {"amount": "99999", "currency": "INR"}}, "at most 99999 INR"),
        ({"max_loss": {"amount": "19999.99", "currency": "INR"}}, "may lose at most 19999.99 INR"),
        ({"capital": {"amount": "100000", "currency": "USDT"}, "max_loss": {"amount": "20000", "currency": "USDT"}},
         "written for money in USDT"),
    ],
)  # fmt: skip
def test_a_bot_stays_inside_the_goal_of_its_strategy(
    world: BotWorld, goal: dict[str, Any], answer: str | None
) -> None:
    """The harness gives a bot 100,000 and its permission a largest loss of 20,000."""
    whole = {
        "market": "SHARES", "objective": "BUY_REGULARLY",
        "capital": {"amount": "100000", "currency": "INR"},
        "max_loss": {"amount": "20000", "currency": "INR"},
    } | goal  # fmt: skip
    made = world.create({**DCA, "goal": whole}, expect=201 if answer is None else 422)
    assert answer is None or answer in made["detail"]


@pytest.mark.req("V3-08.01")
def test_a_bot_with_a_goal_is_not_made_when_its_permission_cannot_be_read(
    world: BotWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def gone(*args: Any) -> Any:
        raise Unavailable("risk")

    monkeypatch.setattr(world.bots.mandates, "mandate", gone)
    goal = {
        "market": "SHARES", "objective": "BUY_REGULARLY",
        "capital": {"amount": "100000", "currency": "INR"},
        "max_loss": {"amount": "20000", "currency": "INR"},
    }  # fmt: skip
    world.create({**DCA, "goal": goal}, expect=503)


@pytest.mark.req("V3-02.12", "V3-08.01")
def test_a_bot_sells_a_part_at_the_first_target_and_keeps_its_stop_on_the_rest(world: BotWorld) -> None:  # fmt: skip
    """The resting stop speaks for everything held. On the candle on which the part is sold it is replaced by a stop for what is left, so the rest is never without one. The part is sold once."""
    risk = {"stop_loss_pct": "20", "first_target": {"rise_pct": "10", "sell_pct": "50"}}
    spec = spec_of("TREND_FOLLOWING", TREND["params"], risk=risk)
    world.history("100", "100", "100", "100", "100")
    bot_id = world.started(spec)["bot_id"]
    world.tick(bot_id)
    for close in ("104", "106", "107"):
        world.step(bot_id, close)
    assert [o["intent"]["type"] for o in world.orders(bot_id)] == ["MARKET", "STOP"]
    assert world.step(bot_id, "125") == "ORDERED"
    buy, stop, part, rest = world.orders(bot_id)
    bought = Decimal(buy["filled_quantity"])
    assert stop["state"] == "CANCELED" and (part["intent"]["side"], part["intent"]["type"]) == ("SELL", "MARKET")  # fmt: skip
    assert 0 < Decimal(part["filled_quantity"]) <= bought / 2
    left = bought - Decimal(part["filled_quantity"])
    assert [Decimal(h["quantity"]) for h in world.get(bot_id)["holdings"]] == [left]
    assert (rest["intent"]["type"], rest["state"], Decimal(rest["intent"]["quantity"])) == ("STOP", "WORKING", left)  # fmt: skip
    world.step(bot_id, "126")
    world.step(bot_id, "140")
    assert world.orders(bot_id)[-1]["state"] == "WORKING"
    assert len(world.orders(bot_id)) == 4, (
        "no second part, and the stop that rests is the one wanted"
    )
    assert [Decimal(h["quantity"]) for h in world.get(bot_id)["holdings"]] == [left]
