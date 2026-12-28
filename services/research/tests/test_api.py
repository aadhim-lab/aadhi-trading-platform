"""The service over HTTP: builder, registry, backtest jobs, tenancy and roles."""

from __future__ import annotations

import copy
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_research.backtest.data import HttpMarketData, UnavailableMarketData
from aadhi_research.backtest.service import MAX_ACTIVE_PER_TENANT
from aadhi_research.main import SERVICE, create_app
from aadhi_sdk import conformance
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import parse_event
from aadhi_sdk.ids import new_id
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .conftest import TREND_SPEC, World, WorldFactory, make_bars

R = models.Role
pytestmark = [pytest.mark.at("AT-01", "AT-05")]


def test_the_service_serves_every_beta_operation_it_owns_and_nothing_else() -> None:
    conformance.assert_implements(create_app(), SERVICE)


def test_every_route_needs_a_valid_token(world: World) -> None:
    for path in ("/v1/strategies", "/v1/strategy-templates", "/v1/backtests", "/v1/cost-models"):
        assert world.client.get(path).status_code == 401
        assert (
            world.client.get(path, headers={"Authorization": "Bearer nonsense"}).status_code == 401
        )


# -- builder --------------------------------------------------------------------------------


@pytest.mark.req("V3-08.01")
def test_templates_give_a_client_everything_it_needs_to_draw_the_builder(world: World) -> None:
    body = world.client.get("/v1/strategy-templates", headers=world.headers(key=None)).json()
    kinds = {item["kind"] for item in body["items"]}
    assert {"GRID", "DCA", "MOMENTUM", "TREND_FOLLOWING", "REBALANCING"} <= kinds
    for item in body["items"]:
        preview = world.client.post("/v1/strategies/preview", json={"spec": item["spec"]}, headers=world.headers(key=None))  # fmt: skip
        assert preview.status_code == 200 and preview.json()["valid"] is True, item["template_id"]


@pytest.mark.req("V3-08.01", "V3-08.02")
@pytest.mark.req("V3-08.01")
def test_a_sum_without_a_currency_takes_the_one_chosen_in_the_form(world: World) -> None:
    text = "Crypto. Budget 500. Lose at most 10%. Buy when the price is above the 50-day average"

    def goal_of(**form: Any) -> dict[str, Any]:
        body = {"natural_language": text, "goal": form}
        return world.client.post("/v1/strategies/preview", json=body, headers=world.headers(key=None)).json()  # type: ignore[no-any-return]  # fmt: skip

    assert goal_of()["goal"]["capital"] == {"amount": "500", "currency": "INR"}
    chosen = goal_of(
        capital={"amount": "500", "currency": "USDT"}, max_loss={"amount": "50", "currency": "USDT"}
    )
    assert chosen["valid"] is True and chosen["issues"] == []
    assert chosen["spec"]["goal"]["capital"] == {"amount": "500", "currency": "USDT"}
    other = goal_of(capital={"amount": "600", "currency": "USDT"})
    assert [i["code"] for i in other["issues"]] == ["goal_differs"]


@pytest.mark.req("V3-08.01")
@pytest.mark.parametrize("money", ["Budget 50000", "Lose at most 5000", "Budget 5000 a week"])
def test_limits_in_a_description_are_never_dropped_without_a_word(world: World, money: str) -> None:
    rules = ". Buy when the price is above the 50-day average"
    body = {"name": "x", "kind": "TREND_FOLLOWING", "natural_language": money + rules}
    refused = world.client.post("/v1/strategies", json=body, headers=world.headers())
    assert refused.status_code == 422 and "money or a largest loss" in refused.json()["detail"]
    whole = "Shares. Budget 50000. Lose at most 5000" + rules
    made = world.client.post("/v1/strategies", json={**body, "natural_language": whole}, headers=world.headers())  # fmt: skip
    assert made.status_code == 201 and made.json()["draft_spec"]["goal"]["market"] == "SHARES"


def test_preview_reads_plain_language_back_and_saves_nothing(world: World) -> None:
    """The description becomes a typed specification the user can check before saving."""
    text = "Buy when the 20-day EMA crosses above the 50-day EMA, sell when it crosses below. Stop loss 5%. Never lose."  # fmt: skip
    response = world.client.post("/v1/strategies/preview", json={"natural_language": text}, headers=world.headers(key=None))  # fmt: skip
    body = response.json()
    assert response.status_code == 200 and body["valid"] is True
    assert body["kind"] == "TREND_FOLLOWING" and body["drafted_by"] == "rules-drafter@2"
    assert "crosses above" in body["summary"] and body["not_understood"] == ["never lose"]
    assert len(body["spec_hash"]) == 64
    assert world.client.get("/v1/strategies", headers=world.headers(key=None)).json()["items"] == []


def test_preview_lists_every_problem_with_its_path(world: World) -> None:
    broken = {"kind": "GRID", "params": {"lower": "10", "upper": "5", "levels": 1}}
    body = world.client.post("/v1/strategies/preview", json={"spec": broken}, headers=world.headers(key=None)).json()  # fmt: skip
    assert body["valid"] is False
    assert {issue["path"] for issue in body["issues"]} == {"params.levels", "params.order_amount"}
    vague = world.client.post("/v1/strategies/preview", json={"natural_language": "make money fast"}, headers=world.headers(key=None)).json()  # fmt: skip
    assert vague["valid"] is False and vague["issues"][0]["code"] == "nothing_understood"


@pytest.mark.req("V3-02.14")
def test_excluded_strategies_are_refused_by_the_api(world: World) -> None:
    """Binary options and manipulation: not drafted, not stored."""
    for text in ("trade binary options", "spoof the book and cancel"):
        response = world.client.post("/v1/strategies/preview", json={"natural_language": text}, headers=world.headers(key=None))  # fmt: skip
        assert response.status_code == 422 and response.json()["code"] == "UNSUPPORTED_OPERATION"
    response = world.client.post("/v1/strategies", json={"name": "x", "kind": "OPTIONS"}, headers=world.headers())  # fmt: skip
    assert response.status_code == 422 and response.json()["code"] == "UNSUPPORTED_OPERATION"


# -- registry -------------------------------------------------------------------------------


@pytest.mark.req("V3-13.05")
def test_a_draft_is_created_from_rules_from_text_or_from_the_template(world: World) -> None:
    from_rules = world.strategy()
    assert from_rules["status"] == "DRAFT" and from_rules["versions"] == []
    assert from_rules["tenant_id"] == world.tenant and from_rules["created_by"] == world.author
    assert from_rules["draft_spec"]["params"]["allocation_pct"] == "100"
    assert "simple average" in from_rules["summary"]
    from_text = world.strategy("DCA", spec={}, natural_language="invest 2000 every week")
    assert from_text["draft_spec"]["params"] == {"amount": "2000", "every_bars": 7, "max_buys": None, "take_profit_pct": None}  # fmt: skip
    response = world.client.post("/v1/strategies", json={"name": "Grid", "kind": "GRID"}, headers=world.headers())  # fmt: skip
    assert response.status_code == 201 and response.json()["draft_spec"]["params"]["levels"] == 11
    listed = world.client.get("/v1/strategies?limit=2", headers=world.headers(key=None)).json()
    assert len(listed["items"]) == 2 and listed["next_cursor"]
    rest = world.client.get(f"/v1/strategies?limit=2&cursor={listed['next_cursor']}", headers=world.headers(key=None)).json()  # fmt: skip
    assert len(rest["items"]) == 1 and rest["next_cursor"] is None


def test_an_invalid_specification_is_refused_with_field_errors(world: World) -> None:
    bad = copy.deepcopy(TREND_SPEC)
    bad["risk"] = {"stop_loss_pct": 8.5}
    response = world.client.post("/v1/strategies", json={"name": "x", "kind": "TREND_FOLLOWING", "spec": bad}, headers=world.headers())  # fmt: skip
    assert response.status_code == 422 and "as strings" in response.json()["detail"]
    bad["risk"] = {"stop_loss_pct": "150"}
    response = world.client.post("/v1/strategies", json={"name": "x", "kind": "TREND_FOLLOWING", "spec": bad}, headers=world.headers())  # fmt: skip
    assert response.status_code == 422
    assert response.json()["errors"][0]["field"] == "risk.stop_loss_pct"
    wrong_kind = world.client.post("/v1/strategies", json={"name": "x", "kind": "DCA", "spec": {"kind": "GRID"}}, headers=world.headers())  # fmt: skip
    assert wrong_kind.status_code == 422


@pytest.mark.req("V3-13.05")
def test_a_version_is_immutable_hashed_and_numbered(world: World) -> None:
    """Freezing gives version 1 with its hash; a change gives version 2 and leaves 1 as it was."""
    strategy = world.strategy()
    first = world.version(strategy["strategy_id"])
    assert first["version"] == 1 and first["sdk_version"] == "strategy-sdk@1.0.0"
    same = world.client.post(f"/v1/strategies/{strategy['strategy_id']}/versions", json={"spec": TREND_SPEC}, headers=world.headers())  # fmt: skip
    assert same.status_code == 409  # nothing changed
    changed = copy.deepcopy(TREND_SPEC)
    changed["risk"] = {"stop_loss_pct": "5"}
    second = world.version(strategy["strategy_id"], changed)
    assert second["version"] == 2 and second["spec_hash"] != first["spec_hash"]
    stored = world.client.get(f"/v1/strategies/{strategy['strategy_id']}", headers=world.headers(key=None)).json()  # fmt: skip
    assert [v["spec_hash"] for v in stored["versions"]] == [first["spec_hash"], second["spec_hash"]]
    assert stored["versions"][0] == first
    assert stored["draft_spec"]["risk"]["stop_loss_pct"] == "5"
    for method in ("put", "patch", "delete"):
        assert world.client.request(method, f"/v1/strategies/{strategy['strategy_id']}/versions", headers=world.headers()).status_code == 405  # fmt: skip


@pytest.mark.req("V3-13.05")
def test_a_repeated_request_returns_the_first_result_and_a_reused_key_is_a_conflict(world: World) -> None:  # fmt: skip
    body = {"name": "Trend", "kind": "TREND_FOLLOWING", "spec": TREND_SPEC}
    headers = world.headers(key="strategy-create-key-0001")
    first = world.client.post("/v1/strategies", json=body, headers=headers)
    again = world.client.post("/v1/strategies", json=body, headers=headers)
    assert first.json() == again.json()
    assert (
        len(world.client.get("/v1/strategies", headers=world.headers(key=None)).json()["items"])
        == 1
    )
    other = world.client.post("/v1/strategies", json={**body, "name": "Other"}, headers=headers)
    assert other.status_code == 409 and other.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert world.client.post("/v1/strategies", json=body, headers=world.headers(key=None)).status_code == 400  # fmt: skip


@pytest.mark.req("V3-03.02", "V3-05.03")
def test_another_tenant_sees_nothing_and_can_change_nothing(world: World) -> None:
    """Tenant comes from the token: the same IDs from another tenant are simply not found."""
    strategy = world.strategy()
    version = world.version(strategy["strategy_id"])
    backtest = world.backtest(version["strategy_version_id"])
    outsider = {"Authorization": f"Bearer {world.token(R.TENANT_ADMIN, tenant=world.other_tenant)}"}
    keyed = {**outsider, "Idempotency-Key": "outsider-key-00000001"}
    assert world.client.get("/v1/strategies", headers=outsider).json()["items"] == []
    assert world.client.get("/v1/backtests", headers=outsider).json()["items"] == []
    for path in (f"/v1/strategies/{strategy['strategy_id']}", f"/v1/backtests/{backtest['backtest_id']}",
                 f"/v1/backtests/{backtest['backtest_id']}/equity-curve"):  # fmt: skip
        assert world.client.get(path, headers=outsider).status_code == 404
    assert world.client.post(f"/v1/strategies/{strategy['strategy_id']}/versions", json={"spec": TREND_SPEC}, headers=keyed).status_code == 404  # fmt: skip
    assert world.client.post(f"/v1/strategies/{strategy['strategy_id']}/suspend", headers=keyed).status_code == 404  # fmt: skip
    assert world.client.post("/v1/backtests", json=world.request(version["strategy_version_id"]), headers=keyed).status_code == 404  # fmt: skip
    smuggled = world.client.post("/v1/strategies", json={"name": "x", "kind": "DCA", "tenant_id": world.tenant}, headers=keyed)  # fmt: skip
    assert smuggled.status_code == 422  # a tenant in the body is not even accepted


@pytest.mark.req("V3-03.02", "V3-03.05")
def test_roles_decide_who_builds_who_reads_and_who_suspends(world: World) -> None:
    strategy = world.strategy()
    path = f"/v1/strategies/{strategy['strategy_id']}"
    assert (
        world.client.get(path, headers=world.headers(R.RISK_OFFICER, key=None)).status_code == 200
    )
    assert (
        world.client.get(path, headers=world.headers(R.COMPLIANCE_OFFICER, key=None)).status_code
        == 200
    )
    assert (
        world.client.get(path, headers=world.headers(R.PLATFORM_SUPPORT, key=None)).status_code
        == 403
    )
    assert world.client.get(path, headers=world.headers(None, key=None)).status_code == 403
    body = {"name": "x", "kind": "DCA"}
    assert world.client.post("/v1/strategies", json=body, headers=world.headers(R.RISK_OFFICER)).status_code == 403  # fmt: skip
    service = world.headers(None, actor_type="SERVICE", scopes=["research:read"])
    assert world.client.get(path, headers=service).status_code == 200
    assert world.client.post("/v1/strategies", json=body, headers=service).status_code == 403
    assert world.client.get(path, headers=world.headers(None, key=None, actor_type="SERVICE")).status_code == 403  # fmt: skip
    colleague = world.headers(R.RESEARCHER, subject=new_id("user"))
    assert world.client.post(f"{path}/suspend", headers=colleague).status_code == 403


@pytest.mark.req("V3-13.18")
def test_suspending_sticks_through_new_versions(world: World) -> None:
    """A risk officer suspends; a new version does not quietly lift the suspension."""
    strategy = world.strategy()
    path = f"/v1/strategies/{strategy['strategy_id']}"
    suspended = world.client.post(f"{path}/suspend", headers=world.headers(R.RISK_OFFICER))
    assert suspended.status_code == 200 and suspended.json()["status"] == "SUSPENDED"
    world.version(strategy["strategy_id"])
    assert world.client.get(path, headers=world.headers(key=None)).json()["status"] == "SUSPENDED"
    assert world.client.post(f"{path}/suspend", headers=world.headers()).json()["status"] == "SUSPENDED"  # fmt: skip


# -- backtests ------------------------------------------------------------------------------


@pytest.mark.req("V3-13.06")
def test_a_backtest_is_queued_then_finishes_with_a_labelled_result(world: World) -> None:
    """202 and QUEUED first; then figures after costs, the baseline, a verdict and hashes."""
    done = world.backtest(world.ready())
    assert done["status"] == "SUCCEEDED" and done["simulated"] is True
    assert done["finished_at"] and done["failure_reason"] is None
    assert done["attempts_before_this"] == 0 and done["engine_version"] == "backtest-engine@1.3.0"
    assert done["data_source"] == "SYNTHETIC" and done["interval"] == "1d"
    result = done["in_sample"]
    assert result["net_pnl"]["currency"] == "INR" and result["benchmark_return_pct"] is not None
    assert done["out_of_sample"] is None
    assert done["assessment"]["verdict"] != "PASSES_RESEARCH_GATE"
    assert "NO_OUT_OF_SAMPLE" in done["assessment"]["reasons"]
    assert all(len(done[name]) == 64 for name in ("dataset_hash", "result_hash", "fingerprint", "spec_hash"))  # fmt: skip
    curve = world.client.get(done["equity_curve_url"], headers=world.headers(key=None))
    assert curve.status_code == 200 and curve.headers["X-Aadhi-Simulated"] == "true"
    body = curve.json()
    assert body["simulated"] is True and body["segment"] == "IN_SAMPLE"
    assert len(body["points"]) == result["bars"] and len(body["fills"]) == result["trades"]
    assert body["points"][0]["benchmark_equity"] is not None
    listed = world.client.get(f"/v1/backtests?strategy_id={done['strategy_id']}", headers=world.headers(key=None)).json()  # fmt: skip
    assert listed["simulated"] is True and [b["backtest_id"] for b in listed["items"]] == [done["backtest_id"]]  # fmt: skip


@pytest.mark.req("V3-13.06", "V3-08.05")
def test_a_walk_forward_backtest_reports_folds_and_is_judged_out_of_sample(world: World) -> None:
    done = world.backtest(world.ready(), mode="WALK_FORWARD", walk_forward_folds=4)
    assert done["status"] == "SUCCEEDED" and len(done["folds"]) == 4
    assert done["assessment"]["judged_on"] == "OUT_OF_SAMPLE"
    assert done["out_of_sample"]["from"] == done["folds"][0]["test_from"]
    curve = world.client.get(done["equity_curve_url"], headers=world.headers(key=None)).json()
    assert curve["segment"] == "OUT_OF_SAMPLE"


@pytest.mark.req("V3-13.06")
def test_every_attempt_is_counted_and_the_finished_event_is_published(world: World) -> None:
    """Running again and again is visible on each result, and each run emits its event."""
    version = world.ready()
    counts = [world.backtest(version, seed=n)["attempts_before_this"] for n in range(3)]
    assert counts == [0, 1, 2]
    events = [parse_event(e.to_wire()) for e in world.store._outbox]
    assert len(events) == 3
    envelope, payload = events[-1]
    assert envelope.event_type == "backtest.completed/v1" and envelope.tenant_id == world.tenant
    assert envelope.simulated is True and envelope.producer == "research"
    assert isinstance(payload, models.Backtest) and payload.status.value == "SUCCEEDED"


def test_a_repeated_backtest_request_does_not_run_twice(world: World) -> None:
    version = world.ready()
    headers = world.headers(key="backtest-create-key-01")
    first = world.client.post("/v1/backtests", json=world.request(version), headers=headers)
    again = world.client.post("/v1/backtests", json=world.request(version), headers=headers)
    assert first.json()["backtest_id"] == again.json()["backtest_id"]
    assert again.json()["status"] == "SUCCEEDED"
    assert len(world.store._outbox) == 1
    clash = world.client.post("/v1/backtests", json=world.request(version, seed=5), headers=headers)
    assert clash.status_code == 409


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"to": "2022-01-01T00:00:00Z"}, "after 'from'"),
        ({"to": "2031-01-01T00:00:00Z"}, "future"),
        ({"cost_model_version": "free-lunch"}, "Unknown cost model"),
        ({"mode": "WALK_FORWARD"}, "needs walk_forward_folds"),
        ({"walk_forward_folds": 3}, "walk-forward test only"),
        ({"initial_capital": {"amount": "0", "currency": "INR"}}, "above zero"),
        ({"initial_capital": {"amount": "1000", "currency": "USD"}}, "priced in INR"),
        ({"cost_model_version": "in-crypto-spot-v1"}, "does not cover"),
        ({"holdout_from": "2022-06-01T00:00:00Z"}, "holdout_from must be after"),
    ],
)  # fmt: skip
def test_a_backtest_that_cannot_be_trusted_is_refused_at_once(world: World, change: dict[str, object], message: str) -> None:  # fmt: skip
    response = world.backtest(world.ready(), expect=422, **change)
    assert message in response["detail"]


def test_a_backtest_too_large_to_run_is_refused(world: World) -> None:
    """Two and a half years of one-minute candles is more work than one job may ask for."""
    minute = {**copy.deepcopy(TREND_SPEC), "interval": "1m"}
    version = world.version(world.strategy(spec=minute)["strategy_id"], minute)
    assert "too large" in world.backtest(version["strategy_version_id"], expect=422)["detail"]


def test_unknown_versions_and_instruments_are_not_found(world: World) -> None:
    assert world.backtest(new_id("strategy_version"), expect=404)["code"] == "NOT_FOUND"
    assert world.backtest(world.ready(), expect=404, instrument_ids=[new_id("instrument")])["code"] == "NOT_FOUND"  # fmt: skip


def test_a_backtest_fails_with_a_reason_and_never_on_invented_prices(make_world: WorldFactory) -> None:  # fmt: skip
    """No history, broken history or no data service: FAILED with the reason, no figures."""
    empty = make_world(bars=[])
    failed = empty.backtest(empty.ready())
    assert failed["status"] == "FAILED" and "no price history" in failed["failure_reason"]
    assert failed["in_sample"] is None and failed["result_hash"] is None
    broken = make_bars(200)
    broken[50] = broken[50].__class__(broken[50].start, *(broken[50].open,) * 2, broken[50].open * 2, broken[50].close, broken[50].volume)  # fmt: skip
    bad = make_world(bars=broken)
    assert "contradict" in bad.backtest(bad.ready())["failure_reason"]
    short = make_world(bars=make_bars(100))
    assert "cannot be cut" in short.backtest(short.ready(), mode="WALK_FORWARD", walk_forward_folds=10)["failure_reason"]  # fmt: skip
    down = make_world()
    version = down.ready()
    down.market.down = True
    assert down.backtest(version, expect=503)["code"] == "DEPENDENCY_UNAVAILABLE"


async def test_without_a_data_service_nothing_is_served() -> None:
    with pytest.raises(ApiError) as caught:
        await UnavailableMarketData().instrument("token", new_id("instrument"))
    assert caught.value.status == 503


@pytest.mark.req("V3-06.16")
def test_one_tenant_cannot_queue_without_limit(world: World) -> None:
    """Backtests are rationed: with three waiting, the fourth is told to come back later."""
    version = world.ready()
    for n in range(MAX_ACTIVE_PER_TENANT):
        body = models.BacktestRequest.model_validate(world.request(version, seed=n))
        waiting = models.Backtest(backtest_id=new_id("backtest"), status="QUEUED", request=body, created_at=datetime.now(UTC), simulated=True)  # fmt: skip
        world.store._backtests[(world.tenant, waiting.backtest_id)] = waiting
    response = world.client.post(
        "/v1/backtests", json=world.request(version), headers=world.headers()
    )
    assert response.status_code == 429 and response.headers["Retry-After"] == "30"
    other = world.token(R.RESEARCHER, tenant=world.other_tenant)
    assert world.client.get("/v1/backtests", headers={"Authorization": f"Bearer {other}"}).json()["items"] == []  # fmt: skip


@pytest.mark.req("V3-06.23")
@pytest.mark.at("AT-14")
def test_the_held_out_period_is_locked_for_this_and_every_later_backtest(world: World) -> None:
    """Once a held-out period is named, no backtest of the strategy reads a bar from it, even
    one that asks for a later end and names no held-out period itself."""
    strategy = world.strategy()
    version = world.version(strategy["strategy_id"])["strategy_version_id"]
    lock = datetime(2024, 6, 1, tzinfo=UTC)
    first = world.backtest(version, holdout_from="2024-06-01T00:00:00Z")
    assert first["status"] == "SUCCEEDED" and first["effective_to"] == "2024-06-01T00:00:00Z"
    later = world.backtest(version)  # no holdout given, full period asked for
    assert later["effective_to"] == "2024-06-01T00:00:00Z"
    assert world.backtest(version, holdout_from="2024-09-01T00:00:00Z")["effective_to"] == "2024-06-01T00:00:00Z"  # fmt: skip
    assert all(end <= lock for _, _, end in world.market.asked)
    assert datetime.fromisoformat(later["in_sample"]["to"]) <= lock
    curve = world.client.get(later["equity_curve_url"], headers=world.headers(key=None)).json()
    assert all(datetime.fromisoformat(p["at"]) < lock for p in curve["points"])
    stored = world.client.get(f"/v1/strategies/{strategy['strategy_id']}", headers=world.headers(key=None)).json()  # fmt: skip
    assert stored["holdout_from"] == "2024-06-01T00:00:00Z"
    inside = world.backtest(version, expect=422, **{"from": "2024-07-01T00:00:00Z"})
    assert "locked held-out" in inside["detail"]
    changed = copy.deepcopy(TREND_SPEC)
    changed["risk"] = {"stop_loss_pct": "4"}
    new_version = world.version(strategy["strategy_id"], changed)["strategy_version_id"]
    assert (
        world.backtest(new_version)["effective_to"] == "2024-06-01T00:00:00Z"
    )  # a new version does not unlock it


def test_cost_models_are_published_with_every_assumption(world: World) -> None:
    items = world.client.get("/v1/cost-models", headers=world.headers(key=None)).json()["items"]
    assert {item["version"] for item in items} == {"in-equity-delivery-v1", "in-crypto-spot-v1", "sim-conservative-v1", "sim-futures-v1", "sim-options-v1"}  # fmt: skip
    for item in items:
        assert item["assumptions"] and len(item["model_hash"]) == 64
        assert all("rate_pct" in component for component in item["components"])


# -- the price source over HTTP ---------------------------------------------------------------


def _data_stub(bars_by_id: dict[str, list[models.Candle]], seen: list[str]) -> FastAPI:
    app = FastAPI()

    @app.get("/v1/markets/candles")
    async def candles(instrument_id: str, limit: int, cursor: str | None = None) -> dict[str, object]:  # fmt: skip
        from fastapi import Request  # noqa: F401

        start = int(cursor or 0)
        items = bars_by_id[instrument_id][start : start + limit]
        following = str(start + limit) if start + limit < len(bars_by_id[instrument_id]) else None
        seen.append(cursor or "first")
        return {"instrument_id": instrument_id, "interval": "1d", "data_source": "SYNTHETIC",
                "items": [c.to_wire() for c in items], "next_cursor": following}  # fmt: skip

    @app.get("/v1/markets/instruments/{instrument_id}")
    async def instrument(instrument_id: str) -> object:
        from fastapi.responses import JSONResponse

        return JSONResponse({"code": "NOT_FOUND"}, status_code=404)

    return app


async def test_the_http_price_source_reads_every_page_and_maps_failures() -> None:
    instrument_id = new_id("instrument")
    candles = [models.Candle(start=b.start, open=b.open, high=b.high, low=b.low, close=b.close, volume=b.volume) for b in make_bars(1200)]  # fmt: skip
    seen: list[str] = []
    source = HttpMarketData("http://data.test", transport=httpx.ASGITransport(app=_data_stub({instrument_id: candles}, seen)))  # fmt: skip
    label, found = await source.candles("token", instrument_id, models.CandleInterval.field_1d, candles[0].start, candles[-1].start)  # fmt: skip
    assert label is models.DataSource.SYNTHETIC and found == candles
    assert seen == ["first", "500", "1000"]
    with pytest.raises(ApiError) as missing:
        await source.instrument("token", instrument_id)
    assert missing.value.status == 404
    unreachable = HttpMarketData("http://data.test", transport=httpx.MockTransport(lambda request: httpx.Response(500)))  # fmt: skip
    with pytest.raises(ApiError) as down:
        await unreachable.instrument("token", instrument_id)
    assert down.value.status == 503


def test_the_app_can_be_built_as_deployed() -> None:
    client = TestClient(create_app())
    assert client.get("/readyz").json()["checks"] == {
        "voro_store": True,
        "store": True,
        "sandbox": True,
    }


@pytest.mark.req("V3-13.05")
def test_a_version_can_be_read_by_its_own_id_and_by_the_order_manager(world: World) -> None:
    """The bot runtime knows only the version ID. It reads the frozen specification and
    whether the strategy is suspended, and can change nothing."""
    strategy = world.strategy()
    version = world.version(strategy["strategy_id"])
    path = f"/v1/strategy-versions/{version['strategy_version_id']}"
    found = world.client.get(path, headers=world.headers(key=None))
    assert found.status_code == 200, found.text
    assert found.json()["version"] == version
    assert (
        found.json()["kind"] == "TREND_FOLLOWING" and found.json()["status"] == strategy["status"]
    )

    def service(tenant: str, *scopes: str) -> dict[str, str]:
        token = world.tokens.token(tenant_id=tenant, actor_type="SERVICE", roles=[], scopes=list(scopes))  # fmt: skip
        return {"Authorization": f"Bearer {token}"}

    assert world.client.get(path, headers=service(world.tenant, "service:oms")).json() == found.json()  # fmt: skip
    assert world.client.get(path, headers=service(world.tenant, "service:ledger")).status_code == 403  # fmt: skip
    assert world.client.get(path, headers=service(world.other_tenant, "service:oms")).status_code == 404  # fmt: skip
    # Reading is all a service may do.
    made = world.client.post(
        f"/v1/strategies/{strategy['strategy_id']}/versions",
        json={"spec": TREND_SPEC},
        headers=service(world.tenant, "service:oms") | {"Idempotency-Key": "research-service-key-0001"},
    )  # fmt: skip
    assert made.status_code == 403
    world.client.post(f"/v1/strategies/{strategy['strategy_id']}/suspend", headers=world.headers(R.RISK_OFFICER))  # fmt: skip
    assert world.client.get(path, headers=world.headers(key=None)).json()["status"] == "SUSPENDED"
