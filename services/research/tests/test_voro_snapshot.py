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
        "currency": "INR", "settlement_currency": "INR",
        "observation_time": NOW - timedelta(seconds=2),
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
    rules: dict[str, Any] = {"now": NOW, "policy": DEFAULT_POLICY}
    terms = {**names, **rules, "schedules": ScheduleBook(), "trace_id": "t"}
    found = evaluate(sub, **terms)
    frozen = snapshot.freeze(
        sub, **names, **rules, trades=trades, absences=found.candidate["absences"],
        cost_schedule_version=found.cost.fee_schedule_version,
    )  # fmt: skip
    named = sub.model_copy(update={"feature_snapshot_id": frozen.snapshot_id})
    signed = evaluate(named, **terms).candidate
    copied = frozen.contents[snapshot.content_hash_of(frozen.snapshot_id) or ""]
    tested = copied.get("tested_trades_hash")
    return frozen.snapshot_id, copied, frozen.contents[tested] if tested else None, signed


def missing_of(**fields: Any) -> dict[str, str]:
    """What the copy of a decision without a forecast says was missing, and why. Such a copy is
    whole like any other."""
    name, kept, trades, signed = decide(None, **fields)
    assert trades is None
    assert results(name, kept, trades, signed) == {**GOOD, "FORECAST": "NOT_APPLICABLE"}
    named = [absence["field"] for absence in kept["missing"]]
    assert len(set(named)) == len(named), "each is named once"
    assert set(named) >= {absence["field"] for absence in signed["absences"]}
    return {absence["field"]: absence["reason"] for absence in kept["missing"]}


def results(*args: Any) -> dict[str, str]:
    return {line["name"]: line["result"] for line in snapshot.check(*args)}


GOOD = dict.fromkeys(("CONTENT", "SIGNED_RECORD", "INPUTS", "FORECAST"), "PASSED")


def test_the_copy_holds_what_was_used_and_nothing_else() -> None:
    name, kept, trades, signed = decide(feature_snapshot_id="the-strategys-own-name")
    assert signed["feature_snapshot_id"] == name == "features:" + sha256_hex(kept)
    assert kept["source_snapshot_ref"] == "the-strategys-own-name"
    assert kept["inputs"].get("feature_snapshot_id") is None
    assert kept["policy"] == DEFAULT_POLICY.to_wire()
    assert kept["cost_schedule_version"] == signed["assumptions_id"] == "paper-assumed@2"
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
    nothing = {"forecast_range", "confidence", "tested_trades"}
    assert missing_of() == dict.fromkeys(nothing, "NOT_PROVIDED")
    assert set(missing_of(quote=None)) == {"quote", *nothing}
    one_side = {"as_of": NOW, "bid": "999"}
    assert set(missing_of(quote=one_side)) == {
        "quote.ask", "quote.bid_size", "quote.ask_size", *nothing,
    }  # fmt: skip
    for unknown in (None, "UNKNOWN"):
        assert "eligibility_status" in missing_of(eligibility_status=unknown)
    # A book that crosses is there but is no price: the decision's own reason is kept.
    crossed = {"as_of": NOW, "bid": "1001", "ask": "999", "bid_size": "5", "ask_size": "5"}
    assert missing_of(quote=crossed)["quote"] == "NOT_APPLICABLE"
    # A candidate declined before anything was priced still says what was not there.
    late = {"observation_time": NOW - timedelta(hours=1), "expiry_time": NOW - timedelta(minutes=1)}
    assert set(missing_of(quote=None, **late)) == {"quote", *nothing}
    assert {"funding_rate", "funding_interval_seconds"} <= set(
        missing_of(asset_class="CRYPTO_DERIVATIVE")
    )


@pytest.mark.parametrize(
    "terms",
    [
        {"venue_id": "NOWHERE"},
        {"venue_id": "NSE", "asset_class": "OPTION"},
        {"venue_id": "NSE", "currency": "USD"},
    ],
)
def test_a_trade_no_cost_schedule_covers_names_none(terms: dict[str, Any]) -> None:
    assert "fee_schedule" in missing_of(**terms)
    _, kept, _, signed = decide(None, **terms)
    assert kept.get("cost_schedule_version") is None and signed.get("assumptions_id") is None


def test_a_later_rule_does_not_call_an_old_copy_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    name, kept, trades, signed = decide()
    later = {**forecast.RULE, "version": "backtest-evidence@2", "min_trades": 50}
    monkeypatch.setattr(forecast, "MIN_TRADES", 50)
    monkeypatch.setattr(forecast, "RULE", later)
    lines = {line["name"]: line for line in snapshot.check(name, kept, trades, signed)}
    assert lines["FORECAST"]["result"] == "NOT_APPLICABLE"
    assert "earlier version of the rule" in lines["FORECAST"]["detail"]
    assert {n: line["result"] for n, line in lines.items() if n != "FORECAST"} == {
        n: "PASSED" for n in GOOD if n != "FORECAST"
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("contract_multiplier", "2"),
        ("eligibility_status", "UNKNOWN"),
        ("price_sources", []),
        ("quantity", "101"),
        ("venue_id", "NSE"),
        ("account_id", new_id("account")),
    ],
)
def test_no_input_of_the_signed_record_can_differ_unseen(field: str, value: Any) -> None:
    restricted = {
        "provider": "CoinDCX", "venue": "COINDCX", "data_source": "EXCHANGE_PUBLIC_INTERNAL",
        "sharing": "NOT_FOR_SHARING",
    }  # fmt: skip
    name, kept, trades, signed = decide(price_sources=[restricted])
    assert results(name, kept, trades, signed) == GOOD
    kept["inputs"][field] = value
    [line] = [c for c in snapshot.check(name, kept, trades, signed) if c["name"] == "INPUTS"]
    assert line["result"] == "FAILED" and field.removesuffix("_id") in line["detail"]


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
            now=NOW, policy=DEFAULT_POLICY, cost_schedule_version=None, absences=[], trades=found,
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
