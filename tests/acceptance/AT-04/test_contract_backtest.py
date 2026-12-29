"""AT-04.09: a strategy that buys simulated options is tested on the exchange's own prices.

The research service and the data service run as they are deployed. The contracts, their
listing times and the volatility come over HTTP from the data service, and the prices the
test used are compared with the candles the data service serves for the same contracts.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_data.clock import system_clock
from aadhi_data.derivatives import Listing
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app as create_data_app
from aadhi_data.synthetic import SyntheticFeed, SyntheticMarket
from aadhi_research.backtest.data import HttpMarketData
from aadhi_research.main import create_app as create_research_app
from aadhi_sdk.ids import new_id
from aadhi_sdk.testing import TokenFactory
from fastapi.testclient import TestClient

D = Decimal
SPEC: dict[str, Any] = {
    "params": {
        "indicators": {"fast": {"type": "EMA", "period": 5}, "slow": {"type": "EMA", "period": 15}},
        "entry": {"left": {"indicator": "fast"}, "op": "GT", "right": {"indicator": "slow"}},
        "exit": {"left": {"indicator": "fast"}, "op": "LT", "right": {"indicator": "slow"}},
    },
    "contracts": {"kind": "CALL", "min_days": 10, "close_days": 3},
}  # fmt: skip


class Platform:
    def __init__(self) -> None:
        tokens, master, market = TokenFactory(), load_seed(), SyntheticMarket()
        listing = Listing(master, market)
        listing.roll(system_clock())
        self.data = create_data_app(
            token_verifier=tokens.verifier(), master=master, listing=listing,
            feeds={models.DataSource.SYNTHETIC: SyntheticFeed(master, market)},
        )  # fmt: skip
        source = HttpMarketData("http://data.internal", transport=httpx.ASGITransport(app=self.data))  # fmt: skip
        self.research = TestClient(create_research_app(market=source, token_verifier=tokens.verifier()))  # fmt: skip
        self.prices = TestClient(self.data)
        self.token = tokens.token(tenant_id=new_id("tenant"), roles=[models.Role.RESEARCHER])
        found = master.by_symbol("SIM", "SIMINDEXETF")
        assert found is not None
        self.underlying = found.instrument_id

    def call(self, method: str, path: str, expect: int, body: Any = None) -> Any:
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Idempotency-Key": f"key-{new_id('order')}",
        }
        client = self.prices if path.startswith("/v1/markets") else self.research
        answer = client.request(method, path, json=body, headers=headers)
        assert answer.status_code == expect, answer.text
        return answer.json()

    def version(self, spec: dict[str, Any]) -> str:
        made = self.call("POST", "/v1/strategies", 201, {"name": "Calls", "kind": "TREND_FOLLOWING", "spec": spec})  # fmt: skip
        frozen = self.call("POST", f"/v1/strategies/{made['strategy_id']}/versions", 201, {"spec": spec})  # fmt: skip
        return str(frozen["strategy_version_id"])

    def request(self, version_id: str, **changes: Any) -> dict[str, Any]:
        return {
            "strategy_version_id": version_id, "instrument_ids": [self.underlying],
            "from": "2024-01-01T00:00:00Z", "to": "2025-06-20T00:00:00Z",
            "initial_capital": {"amount": "500000", "currency": "INR"},
            "cost_model_version": "sim-options-v1", "mode": "WALK_FORWARD",
            "walk_forward_folds": 2, "seed": 0,
        } | changes  # fmt: skip

    def backtest(self, version_id: str, **changes: Any) -> dict[str, Any]:
        queued = self.call("POST", "/v1/backtests", 202, self.request(version_id, **changes))
        done: dict[str, Any] = self.call("GET", f"/v1/backtests/{queued['backtest_id']}", 200)
        return done


@pytest.mark.scenario("AT-04.09")
@pytest.mark.req("V3-02.04", "V3-08.03")
def test_a_strategy_in_options_is_tested_on_the_prices_of_the_simulated_exchange() -> None:
    platform = Platform()
    version = platform.version(SPEC)
    done = platform.backtest(version)
    assert done["status"] == "SUCCEEDED", done["failure_reason"]
    assert done["data_source"] == "SYNTHETIC" and done["simulated"] is True
    assert any("not market prices" in line for line in done["cost_model"]["assumptions"])
    assert done["result_hash"] == platform.backtest(version)["result_hash"]

    fills = platform.call("GET", f"/v1/backtests/{done['backtest_id']}/equity-curve", 200)["fills"]
    assert any("next contract" in fill["reason"] for fill in fills), "it moves from month to month"
    held: dict[str, Decimal] = {}
    for fill in fills:
        contract_id, at = fill["instrument_id"], datetime.fromisoformat(fill["at"])
        terms = platform.call("GET", f"/v1/markets/instruments/{contract_id}", 200)
        assert (terms["asset_class"], terms["option_type"]) == ("OPTION", "CALL")
        assert terms["underlying_instrument_id"] == platform.underlying
        assert datetime.fromisoformat(terms["listed_at"]) <= at < datetime.fromisoformat(terms["expiry"])  # fmt: skip
        sign = 1 if fill["side"] == "BUY" else -1
        held[contract_id] = held.get(contract_id, D(0)) + sign * D(fill["quantity"])
        assert held[contract_id] >= 0, "an option is never sold that was not bought"
        if fill["reason"] == "end of test":
            continue
        params = f"instrument_id={contract_id}&interval=1d&from={at:%Y-%m-%dT%H:%M:%SZ}&to={at + timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}"  # fmt: skip
        [candle] = platform.call("GET", f"/v1/markets/candles?{params}", 200)["items"]
        assert abs(D(candle["open"]) - D(fill["reference_price"])) <= D(terms["tick_size"])


@pytest.mark.scenario("AT-04.09")
@pytest.mark.req("V3-02.04", "V3-08.03")
def test_a_test_in_options_is_refused_when_it_would_say_something_wrong() -> None:
    platform = Platform()
    version = platform.version(SPEC)
    wrong_costs = platform.call("POST", "/v1/backtests", 422, platform.request(version, cost_model_version="sim-conservative-v1"))  # fmt: skip
    assert "sim-options-v1" in wrong_costs["detail"]
    bank = platform.call("GET", "/v1/markets/instruments?q=SIMBANK&venue=SIM", 200)["items"][0]
    none_listed = platform.backtest(version, instrument_ids=[bank["instrument_id"]])
    assert none_listed["status"] == "FAILED"
    assert "no simulated futures or options" in none_listed["failure_reason"]

    futures = platform.version(SPEC | {"contracts": {"kind": "FUTURE"}})
    poor = platform.backtest(futures, cost_model_version="sim-futures-v1",
                             initial_capital={"amount": "20000", "currency": "INR"})  # fmt: skip
    assert poor["status"] == "FAILED" and "One lot of the contract" in poor["failure_reason"]
