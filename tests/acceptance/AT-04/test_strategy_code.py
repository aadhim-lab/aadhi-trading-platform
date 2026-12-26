"""AT-04.08: the code a reviewer reads is the strategy that runs."""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_research.backtest import runner, service

from .test_backtest_reproducibility import SPEC, Platform

pytestmark = [pytest.mark.at("AT-04"), pytest.mark.scenario("AT-04.08"), pytest.mark.req("V3-08.02")]  # fmt: skip

RULES = {k: v for k, v in SPEC.items() if k != "tunable"}
KINDS: dict[str, dict[str, Any]] = {
    "TREND_FOLLOWING": RULES,
    "GRID": {"params": {"lower": "20", "upper": "2000", "levels": 100, "order_amount": "5000"}},
    "DCA": {"params": {"amount": "5000", "every_bars": 7, "take_profit_pct": "9"}},
}


@pytest.mark.parametrize("kind", KINDS)
def test_the_code_a_reviewer_reads_gives_the_result_that_was_published(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A saved version shows its rules as code. The code is taken from the answer of the API and run here, in the place of the built-in strategy, over the same prices with the same costs. It gives every trade and every point of the curve that the platform published, and with one number of it changed it does not."""
    platform = Platform()
    made = platform.post("/v1/strategies", {"name": "Read", "kind": kind, "spec": KINDS[kind]}, 201)
    version = platform.post(f"/v1/strategies/{made['strategy_id']}/versions", {"spec": KINDS[kind]}, 201)  # fmt: skip
    detail = platform.get(f"/v1/strategy-versions/{version['strategy_version_id']}")
    code = detail["code"]
    assert version["spec_hash"] in code
    preview = platform.client.post(
        "/v1/strategies/preview", headers=platform.headers(), json={"kind": kind, "spec": KINDS[kind]}
    )  # fmt: skip
    assert preview.json()["code"] == code, "what is shown before saving is what is saved"

    def published() -> tuple[Any, Any]:
        done = platform.backtest(version["strategy_version_id"], mode="SINGLE", walk_forward_folds=None)  # fmt: skip
        trades = platform.get(f"/v1/backtests/{done['backtest_id']}/trades")["trades"]
        curve = platform.get(done["equity_curve_url"])["points"]
        return trades, curve

    ours = published()
    assert ours[0], "nothing was traded, so nothing would be compared"
    ran = []

    def read_from(text: str) -> Any:
        def build(spec: Any, instrument_ids: Any) -> Any:
            names: dict[str, Any] = {}
            exec(compile(text, "code of the version", "exec"), names)
            [strategy] = [v for v in names.values() if isinstance(v, type) and v.__module__ == "builtins"]  # fmt: skip
            ran.append(text)
            running = strategy(instrument_ids)
            if not hasattr(running, "on_fill"):
                running.on_fill = lambda fill: None
            return running

        return build

    # A test of a strategy runs in a process that takes no code from here. So the code is run
    # with the same engine in this process, against what that process published.
    monkeypatch.setattr(service, "run_backtest", runner.execute)
    monkeypatch.setattr(runner, "build_strategy", read_from(code))
    assert published() == ours and ran
    number = {"TREND_FOLLOWING": "period=10", "GRID": '"5000"', "DCA": '"5000"'}[kind]
    assert number in code
    changed = code.replace(number, {"period=10": "period=12"}.get(number, '"6000"'))
    monkeypatch.setattr(runner, "build_strategy", read_from(changed))
    assert published() != ours
