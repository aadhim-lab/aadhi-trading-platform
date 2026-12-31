"""A test of a strategy runs in the sandbox and gives the result it gives anywhere else."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.backtest import confined
from aadhi_research.backtest.costs import COST_MODELS
from aadhi_research.backtest.data import UnavailableMarketData
from aadhi_research.backtest.runner import BacktestError, Inputs, evaluate, execute
from aadhi_research.main import create_app
from aadhi_research.strategy.spec import parse_spec
from aadhi_research.strategy.store import InMemoryResearchStore
from aadhi_research.strategy.templates import TEMPLATES
from aadhi_sdk import sandbox as module
from aadhi_sdk.sandbox import Limits, Sandbox, SandboxError
from fastapi.testclient import TestClient

from .conftest import D, make_bars, rules_for
from .test_contract_backtests import flat
from .test_contract_backtests import inputs as on_contracts

FIRST, SECOND = "ins_" + "0" * 26, "ins_" + "0" * 25 + "1"
pytestmark = [pytest.mark.req("V3-08.03"), pytest.mark.at("AT-04")]


def inputs(kind: models.StrategyKind, spec: dict[str, Any], **changes: Any) -> Inputs:
    bars = {FIRST: make_bars(600, seed=3), SECOND: make_bars(600, seed=4)}
    said: dict[str, Any] = {
        "spec": parse_spec(spec, kind=kind), "rules": {i: rules_for(i) for i in (SECOND, FIRST)},
        "bars": bars, "currency": "INR", "initial_capital": D("1000000.50"),
        "cost": COST_MODELS["in-equity-delivery-v1"], "mode": "WALK_FORWARD", "folds": 3, "seed": 7,
        "start": bars[FIRST][0].start, "end": bars[FIRST][-1].start + timedelta(days=1),
    }  # fmt: skip
    return Inputs(**(said | changes))


# A price gap strategy is never tested on candles: the service refuses it (ADR 0094).
ON_CANDLES = [t for t in TEMPLATES if t.kind is not models.StrategyKind.ARBITRAGE]


@pytest.mark.parametrize("template", ON_CANDLES, ids=lambda t: t.template_id)
def test_a_result_is_the_same_to_the_last_digit_in_the_sandbox(
    template: models.StrategyTemplate,
) -> None:
    alone = template.kind in (models.StrategyKind.GRID, models.StrategyKind.DCA)
    bars = {FIRST: make_bars(400, seed=3, price="100")}
    changes = {"rules": {FIRST: rules_for(FIRST)}, "bars": bars} if alone else {}
    asked = inputs(template.kind, template.spec, **changes)
    if asked.spec.contracts is not None:
        # The rise and fall of the prices in "waves" make each of the three buy.
        waves = flat([str(300 + abs(n % 160 - 80) // 2) for n in range(400)])
        asked = on_contracts(dict(template.spec), waves, mode="WALK_FORWARD", folds=3)
    here, there = execute(asked), confined.run_backtest(asked)
    assert here.fills, "a run that trades"
    assert there == here
    assert there.result_hash("f" * 64) == here.result_hash("f" * 64)


def test_an_evaluation_on_held_out_prices_is_the_same_in_the_sandbox() -> None:
    template = next(t for t in TEMPLATES if t.kind is models.StrategyKind.TREND_FOLLOWING)
    asked = inputs(template.kind, template.spec, mode="SINGLE", folds=None)
    start = asked.start + timedelta(days=200)
    for against_market in (True, False):
        here, _ = evaluate(asked, start, buy_and_hold=against_market)
        assert confined.run_evaluation(asked, start, buy_and_hold=against_market) == here


def test_what_the_engine_refuses_is_refused_in_the_same_words() -> None:
    grid = next(t for t in TEMPLATES if t.kind is models.StrategyKind.GRID)
    asked = inputs(grid.kind, grid.spec)
    with pytest.raises(BacktestError) as here:
        execute(asked)
    with pytest.raises(BacktestError) as there:
        confined.run_backtest(asked)
    assert str(there.value) == str(here.value)


def test_a_fault_of_the_engine_is_logged_with_its_place(caplog: pytest.LogCaptureFixture) -> None:
    job = json.loads(confined.pack(inputs(TEMPLATES[0].kind, TEMPLATES[0].spec)))
    job["bars"][0][1][5][1] = "not a price"
    with pytest.raises(RuntimeError):
        confined._run(json.dumps(job).encode())
    [record] = [r for r in caplog.records if r.message == "the engine failed"]
    assert "_unpack" in record.fields["trace"]  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("limits", "said"),
    [(Limits(cpu_seconds=1), "more time"), (Limits(memory_mb=4), "more memory")],
)
def test_a_test_that_needs_too_much_is_stopped_and_says_so(
    monkeypatch: pytest.MonkeyPatch, limits: Limits, said: str
) -> None:
    box = Sandbox("aadhi_research.backtest.confined:work", limits)
    monkeypatch.setattr(confined, "_box", box)
    template = next(t for t in TEMPLATES if t.kind is models.StrategyKind.TREND_FOLLOWING)
    long = {FIRST: make_bars(6000, seed=1), SECOND: make_bars(6000, seed=2)}
    asked = inputs(template.kind, template.spec, bars=long, end=long[FIRST][-1].start, folds=10)
    try:
        with pytest.raises(BacktestError, match=said):
            confined.run_backtest(asked)
    finally:
        box.close()


@pytest.mark.parametrize("memory_mb", [6, 8, 9])
def test_a_test_that_runs_out_of_memory_never_ends_as_a_crash(memory_mb: int) -> None:
    """Close to what the test needs, it runs out in a different place every time. In one of
    them the decimal module crashed, for one run in four at 8 and 9 MB."""
    template = next(t for t in TEMPLATES if t.kind is models.StrategyKind.TREND_FOLLOWING)
    long = {FIRST: make_bars(2500, seed=1)}
    job = confined.pack(inputs(template.kind, template.spec, bars=long, end=long[FIRST][-1].start))
    ends = set()
    for _ in range(12):
        box = Sandbox("aadhi_research.backtest.confined:work", Limits(memory_mb=memory_mb))
        try:
            box.run(job)
        except SandboxError as error:
            ends.add(error.reason)
        finally:
            box.close()
    assert ends == {"MEMORY"}


def test_a_sandbox_that_cannot_run_is_no_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never a run outside it instead: the caller records a failure."""

    def broken(_: bytes) -> bytes:
        raise SandboxError("UNAVAILABLE")

    monkeypatch.setattr(confined._box, "run", broken)
    with pytest.raises(SandboxError):
        confined.run_backtest(inputs(TEMPLATES[0].kind, TEMPLATES[0].spec))


def test_a_service_whose_sandbox_does_not_start_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = create_app(store=InMemoryResearchStore(), market=UnavailableMarketData())
    monkeypatch.setattr(confined, "_seen_ready", False)
    with monkeypatch.context() as broken:
        broken.setattr(module.platform, "machine", lambda: "riscv64")
        assert TestClient(app).get("/readyz").json()["checks"]["sandbox"] is False
    assert TestClient(app).get("/readyz").json()["checks"]["sandbox"] is True
