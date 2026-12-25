"""AT-04, strategy reproducibility: the same artifact, data and settings give the same backtest.

The research service and the data service run here as they are deployed, wired together
over HTTP: a strategy is built and frozen through the API, and its backtests read the
synthetic market of the real data service with the caller's own token. Nothing is stubbed
between the request and the result. A pass for the group still needs the independent
reviewer.
"""

from __future__ import annotations

import copy
import itertools
import math
import statistics
from decimal import ROUND_HALF_EVEN, ROUND_UP, Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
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
        "indicators": {"fast": {"type": "EMA", "period": 10}, "slow": {"type": "EMA", "period": 30}},
        "entry": {"left": {"indicator": "fast"}, "op": "CROSSES_ABOVE", "right": {"indicator": "slow"}},
        "exit": {"left": {"indicator": "fast"}, "op": "CROSSES_BELOW", "right": {"indicator": "slow"}},
    },
    "risk": {"stop_loss_pct": "6"},
    "tunable": {"params.indicators.fast.period": [5, 10]},
}  # fmt: skip


class Platform:
    """The research service reading prices from the data service, both real."""

    def __init__(self, market_seed: str = "aadhi-synthetic-market") -> None:
        self.tokens = TokenFactory()
        master = load_seed()
        feeds = {models.DataSource.SYNTHETIC: SyntheticFeed(master, SyntheticMarket(market_seed))}
        data_app = create_data_app(
            token_verifier=self.tokens.verifier(), master=master, feeds=feeds
        )
        market = HttpMarketData("http://data.internal", transport=httpx.ASGITransport(app=data_app))
        self.client = TestClient(create_research_app(market=market, token_verifier=self.tokens.verifier()))  # fmt: skip
        self.token = self.tokens.token(tenant_id=new_id("tenant"), roles=[models.Role.RESEARCHER])
        self.instrument = next(i.instrument_id for i in master.search(q="SIMBANK", asset_class=None, venue="SIM", cursor=None, limit=5, sources={models.DataSource.SYNTHETIC})[0])  # fmt: skip
        self._keys = itertools.count(1)

    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}", "Idempotency-Key": f"at-04-key-{next(self._keys):010d}"}  # fmt: skip

    def post(self, path: str, body: dict[str, Any], expect: int) -> dict[str, Any]:
        response = self.client.post(path, json=body, headers=self.headers())
        assert response.status_code == expect, response.text
        return response.json()  # type: ignore[no-any-return]

    def get(self, path: str) -> dict[str, Any]:
        response = self.client.get(path, headers=self.headers())
        assert response.status_code == 200, response.text
        return response.json()  # type: ignore[no-any-return]

    def version(self, spec: dict[str, Any] = SPEC) -> dict[str, Any]:
        strategy = self.post("/v1/strategies", {"name": "Trend", "kind": "TREND_FOLLOWING", "spec": spec}, 201)  # fmt: skip
        return self.post(f"/v1/strategies/{strategy['strategy_id']}/versions", {"spec": spec}, 201)

    def backtest(self, version_id: str, **changes: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "strategy_version_id": version_id,
            "instrument_ids": [self.instrument],
            "from": "2023-01-02T00:00:00Z",
            "to": "2025-06-20T00:00:00Z",
            "initial_capital": {"amount": "1000000", "currency": "INR"},
            "cost_model_version": "in-equity-delivery-v1",
            "mode": "WALK_FORWARD",
            "walk_forward_folds": 3,
            "seed": 0,
        }
        body.update(changes)
        queued = self.post("/v1/backtests", {k: v for k, v in body.items() if v is not None}, 202)
        assert queued["status"] == "QUEUED" and queued["simulated"] is True
        done = self.get(f"/v1/backtests/{queued['backtest_id']}")
        assert done["status"] == "SUCCEEDED", done["failure_reason"]
        return done


RESULT = ("dataset_hash", "result_hash", "fingerprint", "in_sample", "out_of_sample", "folds", "assessment")  # fmt: skip


@pytest.mark.scenario("AT-04.01")
@pytest.mark.req("V3-13.06", "V3-01.04", "V3-25.02")
def test_the_same_artifact_data_and_settings_give_the_same_result_bit_for_bit() -> None:
    """A backtest is queued (202), then read back finished. Run again in the same service,
    and again in a second service started from nothing, it gives the same hashes and the
    same figures to the last digit."""
    first_platform = Platform()
    version = first_platform.version()
    first = first_platform.backtest(version["strategy_version_id"])
    again = first_platform.backtest(version["strategy_version_id"])
    assert again["backtest_id"] != first["backtest_id"] and again["attempts_before_this"] == 1
    second_platform = Platform()
    elsewhere = second_platform.backtest(second_platform.version()["strategy_version_id"])
    for other in (again, elsewhere):
        for name in RESULT:
            assert other[name] == first[name], name
    assert first["out_of_sample"]["trades"] > 0 and len(first["folds"]) == 3
    curve = first_platform.get(first["equity_curve_url"])
    assert curve == {**second_platform.get(elsewhere["equity_curve_url"]), "backtest_id": first["backtest_id"]}  # fmt: skip
    assert curve["simulated"] is True


@pytest.mark.scenario("AT-04.02")
@pytest.mark.req("V3-13.06", "V3-01.04", "V3-07.05")
def test_any_change_to_artifact_data_or_settings_changes_the_fingerprint() -> None:
    """One change at a time: the rules, the prices, the period, the capital, the seed, the
    cost model, the mode. Each gives a fingerprint seen for no other run."""
    platform = Platform()
    version = platform.version()["strategy_version_id"]
    base = platform.backtest(version)
    changed_spec = copy.deepcopy(SPEC)
    changed_spec["risk"] = {"stop_loss_pct": "7"}
    runs = {
        "rules": platform.backtest(platform.version(changed_spec)["strategy_version_id"]),
        "period": platform.backtest(version, to="2025-06-19T00:00:00Z"),
        "capital": platform.backtest(version, initial_capital={"amount": "1000001", "currency": "INR"}),
        "seed": platform.backtest(version, seed=1),
        "cost model": platform.backtest(version, cost_model_version="sim-conservative-v1"),
        "mode": platform.backtest(version, mode="SINGLE", walk_forward_folds=None),
    }  # fmt: skip
    other_prices = Platform(market_seed="another-market")
    runs["prices"] = other_prices.backtest(other_prices.version()["strategy_version_id"])
    assert runs["prices"]["dataset_hash"] != base["dataset_hash"]
    assert runs["prices"]["spec_hash"] == base["spec_hash"]  # same artifact, different data
    assert runs["rules"]["dataset_hash"] == base["dataset_hash"]  # same data, different artifact
    fingerprints = [base["fingerprint"], *(run["fingerprint"] for run in runs.values())]
    assert len(set(fingerprints)) == len(fingerprints)
    results = [base["result_hash"], *(run["result_hash"] for run in runs.values())]
    assert len(set(results)) == len(results)


@pytest.mark.scenario("AT-04.03")
@pytest.mark.req("V3-08.05", "V3-13.06", "V3-07.05")
def test_what_happens_later_never_changes_what_the_strategy_did_earlier() -> None:
    """Look-ahead check on the running service: the same strategy tested to an earlier and
    to a later date trades identically up to the earlier date. If a decision could see a
    later price, the extra year of data would change at least one of them."""
    platform = Platform()
    version = platform.version()["strategy_version_id"]
    short = platform.backtest(version, mode="SINGLE", walk_forward_folds=None, to="2024-06-03T00:00:00Z")  # fmt: skip
    long = platform.backtest(version, mode="SINGLE", walk_forward_folds=None)
    early, late = platform.get(short["equity_curve_url"]), platform.get(long["equity_curve_url"])
    last = early["points"][-1]["at"]  # the bar on which the shorter test sold out

    def before(curve: dict[str, Any], name: str) -> list[Any]:
        return [item for item in curve[name] if item["at"] < last]

    assert len(before(early, "points")) > 300 and len(before(early, "fills")) > 2
    assert [(p["at"], p["equity"]) for p in before(early, "points")] == [(p["at"], p["equity"]) for p in before(late, "points")]  # fmt: skip
    assert before(early, "fills") == before(late, "fills")
    assert len(late["points"]) > len(early["points"])


def _recomputed(model: dict[str, Any], fills: list[dict[str, Any]]) -> dict[str, Decimal]:
    """Fees and taxes worked out again from the recorded cost model alone, by other code."""
    cent = D("0.01")
    totals = {name: D(0) for name in ("BROKERAGE", "EXCHANGE_FEES", "TAXES", "STAMP_DUTY", "REGULATORY_FEES")}  # fmt: skip
    for fill in fills:
        value = D(fill["quantity"]) * D(fill["price"])
        charged: dict[str, Decimal] = {}
        applies = [c for c in model["components"] if c["applies_to"] in ("BOTH", fill["side"]) and c["bucket"] in totals]  # fmt: skip
        for part in (c for c in applies if not c["on_fees_only"]):
            amount = value * D(part["rate_pct"]) / 100 if part["rate_pct"] else D(0)
            amount += D(part["flat_per_order"]) if part["flat_per_order"] else D(0)
            charged[part["bucket"]] = charged.get(part["bucket"], D(0)) + amount.quantize(cent, ROUND_UP)  # fmt: skip
        fees = sum((charged.get(b, D(0)) for b in ("BROKERAGE", "EXCHANGE_FEES", "REGULATORY_FEES")), D(0))  # fmt: skip
        for part in (c for c in applies if c["on_fees_only"]):
            charged[part["bucket"]] = charged.get(part["bucket"], D(0)) + (fees * D(part["rate_pct"]) / 100).quantize(cent, ROUND_UP)  # fmt: skip
        for bucket, amount in charged.items():
            totals[bucket] += amount
    return totals


@pytest.mark.scenario("AT-04.04")
@pytest.mark.req("V3-25.02", "V3-01.04")
def test_the_cost_model_is_recorded_with_the_result_and_reproduces_its_costs() -> None:
    """The result carries the whole cost model and its hash. From that record and the list
    of fills alone, every fee and tax in the result can be worked out again, and the costs
    of the fills add up to the total the result reports."""
    platform = Platform()
    done = platform.backtest(platform.version()["strategy_version_id"], mode="SINGLE", walk_forward_folds=None)  # fmt: skip
    model = done["cost_model"]
    published = {m["version"]: m for m in platform.get("/v1/cost-models")["items"]}
    assert model == published["in-equity-delivery-v1"] and len(model["model_hash"]) == 64
    assert model["assumptions"] and model["source_note"] and model["checked_on"]
    fills = platform.get(done["equity_curve_url"])["fills"]
    costs = done["in_sample"]["cost_breakdown"]
    assert costs["fee_schedule_version"] == model["version"]
    again = _recomputed(model, fills)
    assert again == {
        "BROKERAGE": D(costs["brokerage"]), "EXCHANGE_FEES": D(costs["exchange_fees"]),
        "TAXES": D(costs["taxes"]), "STAMP_DUTY": D(costs["stamp_duty"]),
        "REGULATORY_FEES": D(costs["regulatory_fees"]),
    }  # fmt: skip
    assert again["TAXES"] > 0 and again["STAMP_DUTY"] > 0
    total = sum((D(fill["costs"]) for fill in fills), D(0)).quantize(D("0.01"), ROUND_HALF_EVEN)
    assert total == D(done["in_sample"]["total_costs"]["amount"]) == D(costs["total"])
    net, gross = (
        D(done["in_sample"]["net_pnl"]["amount"]),
        D(done["in_sample"]["gross_pnl"]["amount"]),
    )
    assert net == gross - total


@pytest.mark.scenario("AT-04.05")
@pytest.mark.req("V3-13.05", "V3-01.03", "V3-06.07")
def test_a_strategy_version_is_an_immutable_hashed_artifact() -> None:
    """A draft is created, frozen as version 1 with the hash of its specification, changed
    into version 2; version 1 stays exactly as it was, cannot be edited through the API,
    and a backtest of it still records the hash of version 1."""
    platform = Platform()
    draft = platform.post("/v1/strategies", {"name": "Trend", "kind": "TREND_FOLLOWING", "spec": SPEC}, 201)  # fmt: skip
    assert draft["status"] == "DRAFT" and draft["versions"] == [] and draft["draft_spec"]
    path = f"/v1/strategies/{draft['strategy_id']}"
    one = platform.post(f"{path}/versions", {"spec": SPEC, "change_note": "first"}, 201)
    preview = platform.post(
        "/v1/strategies/preview", {"kind": "TREND_FOLLOWING", "spec": SPEC}, 200
    )
    assert one["version"] == 1 and one["spec_hash"] == preview["spec_hash"]
    platform.post(
        f"{path}/versions", {"spec": SPEC}, 409
    )  # an unchanged specification is not a new version
    changed = copy.deepcopy(SPEC)
    changed["params"]["indicators"]["slow"]["period"] = 40
    two = platform.post(f"{path}/versions", {"spec": changed}, 201)
    assert two["version"] == 2 and two["spec_hash"] != one["spec_hash"]
    stored = platform.get(path)
    assert stored["versions"] == [one, two]
    for method in ("put", "patch", "delete"):
        for target in (path, f"{path}/versions", f"{path}/versions/{one['strategy_version_id']}"):
            assert platform.client.request(method, target, headers=platform.headers()).status_code in (404, 405)  # fmt: skip
    tested = platform.backtest(one["strategy_version_id"], mode="SINGLE", walk_forward_folds=None)
    assert tested["spec_hash"] == one["spec_hash"]
    assert platform.get(path)["versions"][0] == one


@pytest.mark.scenario("AT-04.01")
@pytest.mark.req("V3-08.04", "V3-13.06")
def test_a_share_that_split_is_tested_on_restated_prices_and_the_run_says_so() -> None:
    """SIMRETAIL split in July 2024 and had a bonus issue in September 2025, so its price as
    traded fell to a third without anybody losing anything. The backtest reads the data
    service's split-adjusted history, names the two corporate actions it was built on, and
    its market baseline shows no such fall. A share without corporate actions is unchanged."""
    platform = Platform()
    version = platform.version()["strategy_version_id"]
    plain = platform.backtest(version, mode="SINGLE", walk_forward_folds=None)
    assert plain["price_adjustment"] == "SPLITS" and plain["corporate_action_ids"] == []
    master = load_seed()
    platform.instrument = next(i.instrument_id for i in master.search(q="SIMRETAIL", asset_class=None, venue="SIM", cursor=None, limit=5, sources={models.DataSource.SYNTHETIC})[0])  # fmt: skip
    period = {"from": "2024-01-02T00:00:00Z", "to": "2026-06-20T00:00:00Z", "mode": "SINGLE", "walk_forward_folds": None}  # fmt: skip
    split = platform.backtest(version, **period)
    assert split["price_adjustment"] == "SPLITS" and len(split["corporate_action_ids"]) == 2
    assert split["engine_version"] == "backtest-engine@1.2.0" and split["simulated"] is True
    # Holding the share through both dates did not lose two thirds of its value.
    assert D(split["in_sample"]["benchmark_return_pct"]) > -50
    assert D(split["in_sample"]["max_drawdown_pct"]) < 50
    again = platform.backtest(version, **period)
    assert (again["dataset_hash"], again["result_hash"]) == (split["dataset_hash"], split["result_hash"])  # fmt: skip


def _statistics(days: list[float]) -> dict[str, float]:
    """The daily figures by the textbook, with other code and other arithmetic."""
    year = math.sqrt(252)
    losing = math.sqrt(sum(d * d for d in days if d < 0) / len(days))
    return {
        "volatility_pct": statistics.stdev(days) * year * 100,
        "sharpe": statistics.mean(days) / statistics.stdev(days) * year,
        "sortino": statistics.mean(days) / losing * year,
    }


@pytest.mark.scenario("AT-04.06")
@pytest.mark.req("V3-08.08")
def test_every_figure_of_a_result_can_be_worked_out_from_its_curve_and_fills() -> None:
    """Return, drawdown, volatility, Sharpe, Sortino, turnover, hit rate, profit factor,
    cost burden and the excess over the benchmark are computed here from the points and
    fills the result publishes. The range of the return holds the return, doubled costs
    leave less, and a run without a trade has no ratios."""
    platform = Platform()
    version = platform.version()["strategy_version_id"]
    done = platform.backtest(version, mode="SINGLE", walk_forward_folds=None)
    seen, curve = done["in_sample"], platform.get(done["equity_curve_url"])
    start = 1_000_000.0
    equity = [float(p["equity"]) for p in curve["points"]]
    held = [float(p["benchmark_equity"]) for p in curve["points"]]
    assert len({p["at"][:10] for p in curve["points"]}) == len(equity) > 500, "one point a day"

    def returned(line: list[float]) -> float:
        return (line[-1] / start - 1) * 100

    def fallen(line: list[float]) -> float:
        return max((max([start, *line[: i + 1]]) - v) / max([start, *line[: i + 1]]) for i, v in enumerate(line)) * 100  # fmt: skip

    days = [after / before - 1 for before, after in itertools.pairwise([start, *equity])]
    traded, won, lost, results = 0.0, 0.0, 0.0, []
    size = cost = 0.0  # of the one position a run holds, at average cost with its fees
    for fill in curve["fills"]:
        quantity, price = float(fill["quantity"]), float(fill["price"])
        slip = abs(price - float(fill["reference_price"])) * quantity
        fees = float(fill["costs"]) - slip
        traded += quantity * price
        if fill["side"] == "BUY":
            size, cost = size + quantity, cost + quantity * price + fees
            continue
        result = quantity * price - fees - cost * quantity / size
        cost -= cost * quantity / size
        size -= quantity
        results.append(result)
        won, lost = won + max(result, 0), lost - min(result, 0)
    assert len(results) == seen["closed_trades"] > 5 and won > 0 and lost > 0
    costs = float(seen["total_costs"]["amount"])
    expected = {
        "return_pct": returned(equity), "benchmark_return_pct": returned(held),
        "benchmark_excess_pct": returned(equity) - returned(held),
        "max_drawdown_pct": fallen(equity), "benchmark_max_drawdown_pct": fallen(held),
        "turnover": traded / statistics.mean(equity), "cost_burden_pct": costs / start * 100,
        "win_rate_pct": sum(r > 0 for r in results) / len(results) * 100,
        "profit_factor": won / lost, **_statistics(days),
    }  # fmt: skip
    for name, value in expected.items():
        assert float(seen[name]) == pytest.approx(value, abs=0.002), name
    assert float(seen["net_pnl"]["amount"]) == pytest.approx(equity[-1] - start, abs=0.01)
    assert D(seen["cash_return_pct"]) == 0, "the risk-free rate the ratios are stated against"
    assert D(seen["return_low_pct"]) < D(seen["return_pct"]) < D(seen["return_high_pct"])
    assert D(seen["stressed_net_pnl"]["amount"]) < D(seen["net_pnl"]["amount"])
    assert D(seen["capacity_estimate"]["amount"]) > 0 and 0 < D(seen["exposure_pct"]) < 100

    # Six weeks in which the rules never trade: there is nothing to put a ratio on.
    quiet = platform.backtest(
        version, mode="SINGLE", walk_forward_folds=None, to="2023-02-10T00:00:00Z"
    )["in_sample"]
    assert quiet["trades"] == 0 and D(quiet["return_pct"]) == 0
    for name in ("sharpe", "sortino", "profit_factor", "win_rate_pct", "capacity_estimate"):
        assert quiet.get(name) is None, name
