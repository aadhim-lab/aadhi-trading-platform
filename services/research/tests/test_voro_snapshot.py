"""The frozen copy of what a decision was based on (V3-06.18, decision record 0054)."""

from __future__ import annotations

import copy
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.voro import forecast, snapshot
from aadhi_research.voro.costs import ScheduleBook
from aadhi_research.voro.engine import evaluate
from aadhi_research.voro.policy import DEFAULT_POLICY
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-06.18"), pytest.mark.at("AT-13")]

NOW = datetime(2026, 12, 25, 9, 30, tzinfo=UTC)
TENANT, INSTRUMENT, VERSION = new_id("tenant"), new_id("instrument"), new_id("strategy_version")


def run(moves: list[Decimal]) -> models.BacktestTrades:
    """A gate-passing run whose out-of-sample purchases made these moves, among others that
    a forecast for a purchase of this instrument does not read."""
    start = NOW - timedelta(days=200)

    def trade(n: int, move: Decimal, **more: Any) -> dict[str, Any]:
        entry = start + timedelta(days=n)
        return {
            "instrument_id": INSTRUMENT, "side": "BUY", "entry_time": entry,
            "exit_time": entry + timedelta(hours=4), "entry_price": Decimal(100),
            "exit_price": 100 * (1 + move), "quantity": Decimal(1), "gross_return": move,
            "net_return": move - Decimal("0.002"), "fold": 1, "sample": "OUT", **more,
        }  # fmt: skip

    others = [
        trade(0, Decimal("0.5"), sample="IN"),
        trade(0, Decimal("0.5"), side="SELL"),
        trade(0, Decimal("0.5"), instrument_id=new_id("instrument")),
    ]
    return models.BacktestTrades.model_validate(
        {
            "backtest_id": new_id("backtest"), "strategy_version_id": VERSION, "currency": "INR",
            "dataset_hash": "ab" * 32, "gate_version": "research-gate@1",
            "verdict": "PASSES_RESEARCH_GATE",
            "trades": [*others, *(trade(n, move) for n, move in enumerate(moves))],
            "simulated": True,
        }
    )  # fmt: skip


MOVES = [Decimal("-0.01") if n % 8 == 7 else Decimal("0.04") for n in range(40)]


def decide(
    moves: list[Decimal] | None = MOVES, **fields: Any
) -> tuple[str, dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    """One decision: its copy's name, the copy, the trades and the candidate as signed."""
    trades = None
    body: dict[str, Any] = {
        "account_id": new_id("account"), "strategy_version": VERSION, "instrument_id": INSTRUMENT,
        "venue_id": "PAPER", "asset_class": "EQUITY", "side": "BUY", "quantity": "100",
        "currency": "INR", "observation_time": NOW - timedelta(seconds=2),
        "expiry_time": NOW + timedelta(minutes=5), "mode": "PAPER", "eligibility_status": "ELIGIBLE",
        "quote": {"as_of": NOW, "bid": "999.50", "ask": "1000.50", "bid_size": "5000",
                  "ask_size": "5000", "snapshot_id": "q-1", "data_source": "SYNTHETIC"},
    }  # fmt: skip
    if moves is not None:
        found = run(moves)
        trades = forecast.used(found, instrument_id=INSTRUMENT, side="BUY")
        made = forecast.derive(found, instrument_id=INSTRUMENT, side="BUY")
        prices = forecast.price_range(made, side="BUY", reference=Decimal(1000))
        assert prices is not None
        body |= {
            "forecast_range": {
                "low": prices[0], "expected": prices[1], "high": prices[2],
                "horizon_seconds": made.horizon_seconds,
            },
            "confidence": made.confidence, "calibration_ref": made.backtest_id,
            "model_version": forecast.MODEL_VERSION,
        }  # fmt: skip
    sub = models.OpportunitySubmission.model_validate({**body, **fields})
    names = {"tenant_id": TENANT, "candidate_id": new_id("candidate"), "decision_id": new_id("decision")}  # fmt: skip
    schedules = ScheduleBook()
    schedule = schedules.for_venue(sub.venue_id)
    frozen = snapshot.freeze(
        sub, **names, now=NOW, policy=DEFAULT_POLICY, trades=trades,
        cost_schedule_version=schedule.version if schedule else None,
    )  # fmt: skip
    signed = evaluate(
        sub.model_copy(update={"feature_snapshot_id": frozen.snapshot_id}), **names, now=NOW,
        policy=DEFAULT_POLICY, schedules=schedules, trace_id="t",
    ).candidate  # fmt: skip
    copied = frozen.contents[snapshot.content_hash_of(frozen.snapshot_id) or ""]
    tested = copied.get("tested_trades_hash")
    return frozen.snapshot_id, copied, frozen.contents[tested] if tested else None, signed


def results(*args: Any) -> dict[str, str]:
    return {line["name"]: line["result"] for line in snapshot.check(*args)}


GOOD = dict.fromkeys(("CONTENT", "SIGNED_RECORD", "INPUTS", "FORECAST"), "PASSED")


def test_the_copy_holds_what_was_used_and_nothing_else() -> None:
    name, kept, trades, signed = decide(feature_snapshot_id="the-strategys-own-name")
    assert signed["feature_snapshot_id"] == name == "features:" + sha256_hex(kept)
    assert kept["source_snapshot_ref"] == "the-strategys-own-name"
    assert kept["inputs"].get("feature_snapshot_id") is None
    assert kept["policy"] == DEFAULT_POLICY.to_wire()
    assert kept["cost_schedule_version"] == signed["assumptions_id"] == "paper-assumed@1"
    assert kept["forecast_rule"]["version"] == "backtest-evidence@1"
    assert kept["dataset_hash"] == "ab" * 32
    assert (kept["observed_at"], kept["known_at"]) == (
        signed["observation_time"],
        "2026-12-25T09:30:00Z",
    )
    # Of the 43 trades of the run, the 40 the forecast was worked out from.
    assert trades is not None and len(trades["trades"]) == 40
    assert kept["missing"] == [] and kept["simulated"] is True
    assert results(name, kept, trades, signed) == GOOD


def test_what_was_not_there_is_named_and_not_filled_in() -> None:
    def missing(**fields: Any) -> list[str]:
        name, kept, trades, signed = decide(None, **fields)
        assert trades is None
        assert results(name, kept, trades, signed) == {**GOOD, "FORECAST": "NOT_APPLICABLE"}
        assert {absence["reason"] for absence in kept["missing"]} == {"NOT_PROVIDED"}
        return [absence["field"] for absence in kept["missing"]]

    nothing = ["forecast_range", "confidence", "tested_trades"]
    assert missing() == nothing
    assert missing(quote=None) == ["quote", *nothing]
    assert missing(quote={"as_of": NOW, "bid": "999"}) == [
        "quote.ask", "quote.bid_size", "quote.ask_size", *nothing,
    ]  # fmt: skip
    for unknown in (None, "UNKNOWN"):
        assert "eligibility_status" in missing(eligibility_status=unknown)
    # A venue without a cost schedule: the copy says there was none.
    _, kept, _, _ = decide(None, venue_id="NOWHERE")
    assert kept.get("cost_schedule_version") is None


def test_every_change_is_found() -> None:
    name, kept, trades, signed = decide()
    assert trades is not None

    def altered(record: dict[str, Any], change: Any) -> dict[str, Any]:
        other = copy.deepcopy(record)
        change(other)
        return other

    # An altered copy no longer has its hash, whatever was altered.
    price = altered(kept, lambda r: r["inputs"]["quote"].update(bid="999.00"))
    assert results(name, price, trades, signed) == {
        **GOOD, "CONTENT": "FAILED", "INPUTS": "FAILED", "FORECAST": "FAILED",
    }  # fmt: skip
    rules = altered(kept, lambda r: r["policy"].update(min_confidence="0.10"))
    assert results(name, rules, trades, signed)["CONTENT"] == "FAILED"
    # Altered and given the hash that fits it, it is not the copy the signed record names.
    renamed = "features:" + sha256_hex(price)
    assert results(renamed, price, trades, signed)["CONTENT"] == "PASSED"
    assert results(renamed, price, trades, signed)["SIGNED_RECORD"] == "FAILED"
    # A better trade in place of the worst, or one left out.
    better = altered(trades, lambda r: r["trades"][7].update(gross_return="0.09"))
    fewer = altered(trades, lambda r: r["trades"].pop(7))
    for other in (better, fewer, None):
        found = results(name, kept, other, signed)
        assert found["CONTENT"] == "FAILED" and found["FORECAST"] != "PASSED"
    # Too few trades to say anything is a failure too, not an error.
    few = altered(trades, lambda r: r.update(trades=r["trades"][:5]))
    assert results(name, kept, few, signed)["FORECAST"] == "FAILED"
    # Another decision's record, and no record at all.
    _, _, _, other_signed = decide()
    for record in (other_signed, None):
        found = results(name, kept, trades, record)
        assert found["SIGNED_RECORD"] == found["INPUTS"] == "FAILED"


def test_the_trades_of_a_run_are_one_content_however_many_signals_use_them() -> None:
    found = forecast.used(run(MOVES), instrument_id=INSTRUMENT, side="BUY")
    sub = models.OpportunitySubmission.model_validate(decide()[1]["inputs"])
    made = [
        snapshot.freeze(
            sub, tenant_id=TENANT, candidate_id=new_id("candidate"), decision_id=new_id("decision"),
            now=NOW, policy=DEFAULT_POLICY, cost_schedule_version=None, trades=found,
        )
        for _ in range(2)
    ]  # fmt: skip
    assert made[0].snapshot_id != made[1].snapshot_id
    assert len(set(made[0].contents) & set(made[1].contents)) == 1


moves = st.lists(st.decimals(min_value="-0.2", max_value="0.2", places=4), min_size=30, max_size=60)


@settings(max_examples=25, deadline=None)
@given(moves=moves, quantity=st.decimals(min_value="0.00001", max_value=9999, places=5))
def test_a_copy_that_nobody_touched_always_checks_out(
    moves: list[Decimal], quantity: Decimal
) -> None:
    """Whatever the numbers, writing them down and reading them back loses nothing."""
    assert results(*decide(moves, quantity=quantity)) == GOOD
