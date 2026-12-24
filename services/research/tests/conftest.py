"""Shared pieces for the strategy and backtest tests: deterministic price history, a price
source the tests control, real signed tokens and a running service."""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.backtest.costs import Component, CostModel
from aadhi_research.backtest.data import History
from aadhi_research.main import create_app
from aadhi_research.strategy.sdk import Bar, InstrumentRules
from aadhi_research.strategy.store import InMemoryResearchStore
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from aadhi_sdk.testing import TokenFactory
from fastapi.testclient import TestClient

D = Decimal
T0 = datetime(2023, 1, 2, tzinfo=UTC)
NOW = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
A = models.AssetClass
R = models.Role


def make_bars(
    count: int,
    *,
    seed: int = 1,
    start: datetime = T0,
    price: str = "1000",
    drift: int = 0,
    swing: int = 1000,
    volume: str = "500000",
    step: timedelta = timedelta(days=1),
    tick: str = "0.05",
) -> list[Bar]:
    """A reproducible price path. ``swing`` is the largest move per bar in hundredths of a
    percent times four; ``drift`` shifts every move the same way."""
    out = []
    last = D(price)
    for n in range(count):
        draw = int.from_bytes(hashlib.sha256(f"{seed}:{n}".encode()).digest()[:4], "big")
        move = D(draw % (2 * swing + 1) - swing + drift) / D(40_000)
        close = max((last * (1 + move)).quantize(D(tick)), D(tick))
        high = (max(last, close) * D("1.004")).quantize(D(tick))
        low = (min(last, close) * D("0.996")).quantize(D(tick))
        out.append(Bar(start + step * n, last, high, low, close, D(volume)))
        last = close
    return out


def rules_for(instrument_id: str, **overrides: Any) -> InstrumentRules:
    values: dict[str, Any] = {
        "instrument_id": instrument_id, "tick_size": D("0.05"), "lot_size": D(1),
        "min_quantity": D(1), "min_notional": None, "asset_class": A.EQUITY, "currency": "INR",
    }  # fmt: skip
    values.update(overrides)
    return InstrumentRules(**values)


def flat_cost(**overrides: Any) -> CostModel:
    """A cost model with round numbers, so a test can do the sums by hand."""
    values: dict[str, Any] = {
        "version": "test-v1", "title": "Test", "currency": "INR",
        "asset_classes": (A.EQUITY, A.CRYPTO_SPOT),
        "components": (Component("Fee", "BROKERAGE", "BOTH", D("0.1")),),
        "half_spread_pct": D("0.05"), "slippage_pct": D("0.05"), "impact_pct": D(0),
        "participation_cap_pct": D(10), "assumptions": (),
    }  # fmt: skip
    values.update(overrides)
    return CostModel(**values)


FREE = flat_cost(version="free", components=(), half_spread_pct=D(0), slippage_pct=D(0))


class Market:
    """A price source the tests control. It records every range it was asked for."""

    def __init__(self) -> None:
        self.instruments: dict[str, models.Instrument] = {}
        self.history: dict[str, list[Bar]] = {}
        self.asked: list[tuple[str, datetime, datetime]] = []
        self.tokens: list[str] = []
        self.down = False
        # Splits and bonus issues on record: instrument -> [(ex-date, factor)].
        self.splits: dict[str, list[tuple[datetime, D]]] = {}
        self.action_ids: dict[str, list[str]] = {}

    def add(self, symbol: str, bars: list[Bar], **overrides: Any) -> str:
        instrument_id = new_id("instrument")
        values: dict[str, Any] = {
            "instrument_id": instrument_id, "symbol": symbol, "venue": "SIM", "asset_class": "EQUITY",
            "quote_currency": "INR", "tick_size": "0.05", "lot_size": "1", "min_quantity": "1",
            "status": "ACTIVE", "data_source": "SYNTHETIC", "calendar": "XSIM",
        }  # fmt: skip
        values.update(overrides)
        self.instruments[instrument_id] = models.Instrument.model_validate(values)
        self.history[instrument_id] = bars
        return instrument_id

    async def instrument(self, token: str, instrument_id: str) -> models.Instrument:
        if self.down:
            raise ApiError.dependency_unavailable("The market data service")
        if instrument_id not in self.instruments:
            raise ApiError.not_found("Instrument")
        return self.instruments[instrument_id]

    async def candles(
        self, token: str, instrument_id: str, interval: models.CandleInterval, start: datetime, end: datetime
    ) -> tuple[models.DataSource, list[models.Candle]]:  # fmt: skip
        if self.down:
            raise ApiError.dependency_unavailable("The market data service")
        self.asked.append((instrument_id, start, end))
        self.tokens.append(token)
        found = [
            models.Candle(start=b.start, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume)
            for b in self.history[instrument_id]
            if start <= b.start < end
        ]  # fmt: skip
        return self.instruments[instrument_id].data_source, found

    async def adjusted_history(
        self, token: str, instrument_id: str, interval: models.CandleInterval, start: datetime, end: datetime
    ) -> History:  # fmt: skip
        """As the data service does it: candles before an ex-date in today's shares."""
        source, found = await self.candles(token, instrument_id, interval, start, end)
        actions = sorted(self.splits.get(instrument_id, []))
        restated = []
        for candle in found:
            factor = D(1)
            for ex_date, by in actions:
                if candle.start < ex_date:
                    factor *= by
            restated.append(
                candle.model_copy(update={
                    "open": candle.open / factor, "high": candle.high / factor, "low": candle.low / factor,
                    "close": candle.close / factor, "volume": candle.volume * factor,
                })
            )  # fmt: skip
        known = self.action_ids.setdefault(instrument_id, [])
        while len(known) < len(actions):
            known.append(new_id("corporate_action"))
        ids = tuple(known[: len(actions)])
        return History(source, restated, ids, sha256_hex([[at.isoformat(), str(by)] for at, by in actions]))  # fmt: skip


TREND_SPEC: dict[str, Any] = {
    "params": {
        "indicators": {"fast": {"type": "SMA", "period": 10}, "slow": {"type": "SMA", "period": 30}},
        "entry": {"left": {"indicator": "fast"}, "op": "CROSSES_ABOVE", "right": {"indicator": "slow"}},
        "exit": {"left": {"indicator": "fast"}, "op": "CROSSES_BELOW", "right": {"indicator": "slow"}},
    },
    "risk": {"stop_loss_pct": "8"},
    "tunable": {"params.indicators.fast.period": [5, 10, 15]},
}  # fmt: skip


@dataclass
class World:
    client: TestClient
    market: Market
    store: InMemoryResearchStore
    tokens: TokenFactory
    tenant: str
    other_tenant: str
    author: str
    instrument: str
    _keys: Any = field(default_factory=lambda: itertools.count(1))

    def token(self, role: models.Role | None = R.RESEARCHER, *, tenant: str | None = None, subject: str | None = None, **claims: Any) -> str:  # fmt: skip
        return self.tokens.token(
            tenant_id=tenant or self.tenant,
            roles=[role] if role else [],
            subject=subject or (self.author if role is R.RESEARCHER and tenant is None else None),
            **claims,
        )

    def headers(self, role: models.Role | None = R.RESEARCHER, *, key: str | None = "", **claims: Any) -> dict[str, str]:  # fmt: skip
        headers = {"Authorization": f"Bearer {self.token(role, **claims)}"}
        if key is not None:
            headers["Idempotency-Key"] = key or f"research-test-key-{next(self._keys):08d}"
        return headers

    def strategy(self, kind: str = "TREND_FOLLOWING", spec: dict[str, Any] | None = None, **body: Any) -> dict[str, Any]:  # fmt: skip
        payload = {
            "name": "Trend",
            "kind": kind,
            "spec": TREND_SPEC if spec is None else spec,
            **body,
        }
        if spec == {}:
            del payload["spec"]  # let the service draft it from the text or the template
        response = self.client.post("/v1/strategies", json=payload, headers=self.headers())
        assert response.status_code == 201, response.text
        return response.json()  # type: ignore[no-any-return]

    def version(self, strategy_id: str, spec: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:  # fmt: skip
        response = self.client.post(
            f"/v1/strategies/{strategy_id}/versions",
            json={"spec": TREND_SPEC if spec is None else spec},
            headers=self.headers(**kwargs),
        )
        assert response.status_code == 201, response.text
        return response.json()  # type: ignore[no-any-return]

    def request(self, version_id: str, **overrides: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "strategy_version_id": version_id,
            "instrument_ids": [self.instrument],
            "from": "2023-01-02T00:00:00Z",
            "to": "2025-06-20T00:00:00Z",
            "initial_capital": {"amount": "1000000", "currency": "INR"},
            "cost_model_version": "in-equity-delivery-v1",
            "mode": "SINGLE",
        }
        body.update(overrides)
        return {k: v for k, v in body.items() if v is not None}

    def backtest(self, version_id: str, *, expect: int = 202, **overrides: Any) -> dict[str, Any]:
        """Queue a backtest and return it as it stands once the job has run."""
        response = self.client.post("/v1/backtests", json=self.request(version_id, **overrides), headers=self.headers())  # fmt: skip
        assert response.status_code == expect, response.text
        if expect != 202:
            return response.json()  # type: ignore[no-any-return]
        assert response.json()["status"] == "QUEUED"
        found = self.client.get(f"/v1/backtests/{response.json()['backtest_id']}", headers=self.headers(key=None))  # fmt: skip
        assert found.status_code == 200, found.text
        return found.json()  # type: ignore[no-any-return]

    def ready(self) -> str:
        """A strategy with one version; returns the version ID."""
        return str(self.version(self.strategy()["strategy_id"])["strategy_version_id"])


WorldFactory = Callable[..., World]


@pytest.fixture
def make_world() -> WorldFactory:
    def build(*, bars: list[Bar] | None = None, **app_options: Any) -> World:
        market = Market()
        instrument = market.add("SIMBANK", bars if bars is not None else make_bars(900))
        store = InMemoryResearchStore()
        tokens = TokenFactory()
        app = create_app(
            store=store, market=market, token_verifier=tokens.verifier(), clock=lambda: NOW,
            **app_options,
        )  # fmt: skip
        return World(
            TestClient(app), market, store, tokens, new_id("tenant"), new_id("tenant"),
            new_id("user"), instrument,
        )  # fmt: skip

    return build


@pytest.fixture
def world(make_world: WorldFactory) -> World:
    return make_world()
