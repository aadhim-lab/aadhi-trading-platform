"""Backtests and evaluations in a process that can only calculate (Version 3.0 section 8.1, step 3).

The service collects what a run needs, here ``pack`` writes it down as plain data, and a
worker of ``aadhi_sdk.sandbox`` reads it, runs the engine and writes the result back as plain
data. The worker has no database, no network, no file and no password, one job in its
life, and limits on time and memory. The specification is checked again on its side, by the
same rules as when it was saved.

Nothing but data crosses in either direction: JSON with exact decimals as text, read back
into the typed models. The result is the one the engine gives anywhere else, to the last
digit, so a result hash does not depend on where a run took place.
"""

from __future__ import annotations

import asyncio
import json
import logging
import traceback
from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.sandbox import Limits, Sandbox, SandboxError

from aadhi_research.backtest.contracts import ContractMarket
from aadhi_research.backtest.costs import get_cost_model
from aadhi_research.backtest.runner import BacktestError, Inputs, Outcome, evaluate, execute
from aadhi_research.strategy.sdk import Bar, InstrumentRules
from aadhi_research.strategy.spec import parse_spec

__all__ = ["LIMITS", "ready", "run_backtest", "run_evaluation", "work"]

log = logging.getLogger("aadhi.research.backtest")

LIMITS: Final = Limits(cpu_seconds=300, wall_seconds=900, memory_mb=512, answer_mb=64)
"""Far above what the largest accepted run needs (``MAX_WORK``, ``MAX_BARS``), and below the
time after which a run counts as cut off."""

_READY: Final = b"ready"
_box = Sandbox("aadhi_research.backtest.confined:work", LIMITS)
_TOO_LARGE: Final = "The test needed more {what} than one test may use. Use larger candles, a shorter period, fewer folds or fewer tunable values."  # fmt: skip


# -- what goes in -----------------------------------------------------------------------------


def _rules(rules: InstrumentRules) -> dict[str, Any]:
    least = rules.min_notional
    return {
        "tick_size": str(rules.tick_size), "lot_size": str(rules.lot_size),
        "min_quantity": str(rules.min_quantity),
        "min_notional": None if least is None else str(least),
        "asset_class": rules.asset_class.value, "currency": rules.currency,
    }  # fmt: skip


def _contracts(market: ContractMarket | None) -> dict[str, Any] | None:
    if market is None:
        return None
    return {
        "listed": [c.to_wire() for c in market.listed], "volatility": str(market.volatility),
        "ends": [[start.isoformat(), end.isoformat()] for start, end in market.ends.items()],
        "baseline_cost": market.baseline_cost.version,
    }  # fmt: skip


def _market(said: Mapping[str, Any] | None) -> ContractMarket | None:
    if said is None:
        return None
    baseline = get_cost_model(said["baseline_cost"])
    assert baseline is not None
    return ContractMarket(
        listed=tuple(models.Instrument.model_validate(c) for c in said["listed"]),
        volatility=Decimal(said["volatility"]), ends={_time(start): _time(end) for start, end in said["ends"]},
        baseline_cost=baseline,
    )  # fmt: skip


def pack(inputs: Inputs, trade_from: datetime | None = None, *, buy_and_hold: bool = False) -> bytes:  # fmt: skip
    """One job. With ``trade_from`` it is an evaluation on held-out data, else a backtest."""
    job = {
        "spec": inputs.spec.to_wire(),
        "cost_model": inputs.cost.version,
        "currency": inputs.currency,
        "initial_capital": str(inputs.initial_capital),
        "mode": inputs.mode,
        "folds": inputs.folds,
        "seed": inputs.seed,
        "start": inputs.start.isoformat(),
        "end": inputs.end.isoformat(),
        # Lists, in the order given: it decides which instrument is served first with the money.
        "rules": [[name, _rules(rules)] for name, rules in inputs.rules.items()],
        "bars": [
            [name, [[b.start.isoformat(), *map(str, (b.open, b.high, b.low, b.close, b.volume))]
                    for b in series]]
            for name, series in inputs.bars.items()
        ],
        "trade_from": trade_from.isoformat() if trade_from is not None else None,
        "buy_and_hold": buy_and_hold,
        "contracts": _contracts(inputs.contracts),
    }  # fmt: skip
    return json.dumps(job, separators=(",", ":")).encode()


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(UTC)


def _unpack(job: Mapping[str, Any]) -> Inputs:
    rules: dict[str, InstrumentRules] = {}
    for name, said in job["rules"]:
        least = said["min_notional"]
        rules[name] = InstrumentRules(
            instrument_id=name,
            tick_size=Decimal(said["tick_size"]),
            lot_size=Decimal(said["lot_size"]),
            min_quantity=Decimal(said["min_quantity"]),
            min_notional=None if least is None else Decimal(least),
            asset_class=models.AssetClass(said["asset_class"]),
            currency=said["currency"],
        )
    bars = {
        name: [Bar(_time(start), *map(Decimal, values)) for start, *values in series]
        for name, series in job["bars"]
    }
    cost = get_cost_model(job["cost_model"])
    if cost is None:
        raise BacktestError("The cost model of this test no longer exists.")
    return Inputs(
        spec=parse_spec(job["spec"]), rules=rules, bars=bars, currency=job["currency"],
        initial_capital=Decimal(job["initial_capital"]), cost=cost, mode=job["mode"],
        folds=job["folds"], seed=job["seed"], start=_time(job["start"]), end=_time(job["end"]),
        contracts=_market(job["contracts"]),
    )  # fmt: skip


# -- in the worker ----------------------------------------------------------------------------


def work(job: bytes) -> bytes:
    """Run one job. Called by the sandbox, in a worker of its own."""
    if not job:
        return _READY
    asked = json.loads(job)
    answer: dict[str, Any]
    try:
        inputs = _unpack(asked)
        if asked["trade_from"] is not None:
            figures, _ = evaluate(
                inputs, _time(asked["trade_from"]), buy_and_hold=asked["buy_and_hold"]
            )
            answer = {"figures": figures.to_wire()}
        else:
            done = execute(inputs)
            answer = {
                "in_sample": done.in_sample.to_wire(),
                "out_of_sample": done.out_of_sample.to_wire() if done.out_of_sample else None,
                "folds": [fold.to_wire() for fold in done.folds],
                "assessment": done.assessment.to_wire(),
                "segment": done.segment,
                "points": [point.to_wire() for point in done.points],
                "fills": [fill.to_wire() for fill in done.fills],
                "trades": [trade.to_wire() for trade in done.trades],
            }
    except BacktestError as error:
        answer = {"refused": str(error)}
    except MemoryError:
        raise
    except Exception:
        # A fault of the engine. The worker has nowhere to log it, so the service does.
        answer = {"fault": traceback.format_exc(limit=-8)}
    return json.dumps(answer, separators=(",", ":")).encode()


# -- the service's side -----------------------------------------------------------------------


def _run(job: bytes) -> dict[str, Any]:
    try:
        answer: dict[str, Any] = json.loads(_box.run(job))
    except SandboxError as error:
        if error.reason in ("TIME", "MEMORY", "SIZE"):
            what = "time" if error.reason == "TIME" else "memory"
            raise BacktestError(_TOO_LARGE.format(what=what)) from None
        raise
    if "fault" in answer:
        log.error("the engine failed", extra={"fields": {"trace": answer["fault"]}})
        raise RuntimeError("the engine failed in the sandbox")
    if "refused" in answer:
        raise BacktestError(str(answer["refused"]))
    return answer


_seen_ready = False


async def ready() -> bool:
    """Whether this machine lets a worker give everything up and calculate. Asked before a
    release takes over, because without it every test of a strategy would fail."""
    global _seen_ready
    if not _seen_ready:
        try:
            _seen_ready = await asyncio.to_thread(_box.run, b"") == _READY
        except SandboxError:
            log.exception("no strategy can be tested: the sandbox does not start")
    return _seen_ready


def run_backtest(inputs: Inputs) -> Outcome:
    """``runner.execute`` in the sandbox. Blocks, so it is called from a worker thread."""
    answer = _run(pack(inputs))
    M = models
    tested = answer["out_of_sample"]
    return Outcome(
        in_sample=M.BacktestMetrics.model_validate(answer["in_sample"]),
        out_of_sample=M.BacktestMetrics.model_validate(tested) if tested else None,
        folds=[M.BacktestFold.model_validate(fold) for fold in answer["folds"]],
        assessment=M.BacktestAssessment.model_validate(answer["assessment"]),
        segment=str(answer["segment"]),
        points=[M.EquityPoint.model_validate(point) for point in answer["points"]],
        fills=[M.BacktestFill.model_validate(fill) for fill in answer["fills"]],
        trades=[M.BacktestTrade.model_validate(trade) for trade in answer["trades"]],
    )


def run_evaluation(inputs: Inputs, trade_from: datetime, *, buy_and_hold: bool) -> models.BacktestMetrics:  # fmt: skip
    """``runner.evaluate`` in the sandbox. Blocks, so it is called from a worker thread."""
    answer = _run(pack(inputs, trade_from, buy_and_hold=buy_and_hold))
    return models.BacktestMetrics.model_validate(answer["figures"])
