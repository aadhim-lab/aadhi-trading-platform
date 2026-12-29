"""A test of a strategy that trades futures or options instead of what its rules read.

The contracts are the ones the simulated exchange listed, and each is known only from its
listing time on. Their prices are worked out from the underlying's candles by the functions
the exchange itself uses (``aadhi_sdk.contract_prices``). The volatility in the formula is the
exchange's one fixed figure as it publishes it, to six places, so a price here differs from
the exchange's by one tick at most. Nothing is measured from candles, so nothing later than a
bar can enter its prices.

Fills, sizes and costs follow the same rules as every other test (``engine``). What is added:

- a contract that reaches its end is settled in cash at the underlying's close, less the tax
  on that value; one that ends worthless is a loss of all that was paid;
- a purchase that cannot pay for one lot is counted, so that a test whose money is too little
  says so instead of showing nothing.

This tests the rules, never the price of an option: volatility does not move here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from aadhi_contracts import models
from aadhi_sdk import contract_prices
from aadhi_sdk.calendars import get_calendar
from aadhi_sdk.canonical import sha256_hex

from aadhi_research.backtest.costs import CostModel
from aadhi_research.backtest.engine import RunResult, _Book, compute_indicators
from aadhi_research.strategy import indicators
from aadhi_research.strategy.contracts import SETTLEMENT, ContractStrategy, rules_of
from aadhi_research.strategy.sdk import (
    Bar,
    Context,
    Fill,
    InstrumentRules,
    OpenOrder,
    OrderRequest,
    Position,
    View,
)

__all__ = ["ContractMarket", "candle_ends", "run_contracts"]

_ZERO = Decimal(0)
_DECIDING = (
    "instrument_id", "asset_class", "option_type", "strike", "expiry", "listed_at", "tick_size",
    "lot_size", "min_quantity", "min_notional", "contract_multiplier", "quote_currency",
)  # fmt: skip


@dataclass(frozen=True, slots=True)
class ContractMarket:
    """The contracts on one underlying, and what their prices are worked out with."""

    listed: tuple[models.Instrument, ...]
    volatility: Decimal
    ends: Mapping[datetime, datetime]
    """When each candle of the underlying ends, by its start. Worked out before the run,
    because a test has no access to the machine's time zones."""
    baseline_cost: CostModel
    """What buying and holding the underlying is charged, the result to beat."""
    _priced: dict[tuple[str, datetime], Bar] = field(default_factory=dict, compare=False)

    def closes(self, start: datetime) -> datetime:
        return self.ends[start]

    def bar(self, contract: models.Instrument, bar: Bar) -> Bar:
        """The contract's candle of the same time. Kept, because every run asks again."""
        key = (contract.instrument_id, bar.start)
        found = self._priced.get(key)
        if found is None:
            assert contract.expiry is not None
            with indicators.exact():  # the formula makes a context too: see there
                made = contract_prices.bar(
                    contract, self.volatility,
                    contract_prices.ContractBar(bar.open, bar.high, bar.low, bar.close, bar.volume),
                    starts=bar.start, closes=min(self.closes(bar.start), contract.expiry),
                )  # fmt: skip
            found = Bar(bar.start, made.open, made.high, made.low, made.close, made.volume)
            self._priced[key] = found
        return found

    def terms(self) -> dict[str, Any]:
        """Everything here that decides a result, for the fingerprint of a run."""
        return {
            "pricing_version": contract_prices.PRICING_VERSION,
            "interest_rate": contract_prices.RATE,
            "volatility": self.volatility,
            "contracts_hash": sha256_hex([_decides(c) for c in self.listed]),
            "baseline_cost_model_hash": self.baseline_cost.to_contract().model_hash,
        }


def _decides(contract: models.Instrument) -> dict[str, Any]:
    """The fields of a contract that decide a result. Its status is not one: a contract that
    ends after a test was run must not change what the same test gives."""
    said = contract.to_wire()
    return {name: said.get(name) for name in _DECIDING}


def candle_ends(
    calendar: str | None, interval: timedelta, bars: Sequence[Bar]
) -> dict[datetime, datetime]:
    """When each candle ends: with the session at the latest."""
    hours = get_calendar(calendar or "24x7")
    found = {}
    for bar in bars:
        session = hours.session_at(bar.start)
        end = bar.start + interval
        found[bar.start] = min(end, session.close) if session is not None else end
    return found


def run_contracts(
    strategy: ContractStrategy,
    underlying_id: str,
    bars: Sequence[Bar],
    rules: InstrumentRules,
    market: ContractMarket,
    cost: CostModel,
    *,
    initial_cash: Decimal,
    currency: str,
    trade_from: datetime | None = None,
    end: datetime | None = None,
) -> RunResult:
    """Like ``engine.run``, for the contracts on one underlying."""
    with indicators.exact():
        return _run(
            strategy, underlying_id, bars, rules, market, cost, initial_cash, currency,
            trade_from, end,
        )  # fmt: skip


def _settle(
    book: _Book, contract: models.Instrument, spot: Decimal, at: datetime, cost: CostModel
) -> None:
    """End a held contract in cash at the underlying's price ``spot``."""
    contract_id = contract.instrument_id
    for tag in [t for t, o in book.resting.items() if o.instrument_id == contract_id]:
        del book.resting[tag]
    book.market = [o for o in book.market if o.instrument_id != contract_id]
    holding = book.holdings.pop(contract_id, None)
    if holding is None:
        return
    worth = contract_prices.value(contract, spot, Decimal(1), _ZERO)
    notional = holding.quantity * worth
    tax = cost.settlement_tax(notional, book.currency)
    if tax:
        book.result.costs["TAXES"] = book.result.costs.get("TAXES", _ZERO) + tax
    book.cash += notional - tax
    fill = Fill(
        at=at, instrument_id=contract_id, side="SELL", quantity=holding.quantity, price=worth,
        reference_price=worth, costs=tax, order_type="MARKET",
        reason="settled in cash at the end of the contract", tag=SETTLEMENT, partial=False,
        realised=notional - tax - holding.cost,
    )  # fmt: skip
    book.result.fills.append(fill)
    book.strategy.on_fill(fill)


def _run(
    strategy: ContractStrategy,
    underlying_id: str,
    all_bars: Sequence[Bar],
    underlying_rules: InstrumentRules,
    market: ContractMarket,
    cost: CostModel,
    initial_cash: Decimal,
    currency: str,
    trade_from: datetime | None,
    end: datetime | None,
) -> RunResult:
    bars = [b for b in all_bars if end is None or b.start < end]
    computed = compute_indicators(bars, strategy.indicators)
    by_id = {c.instrument_id: c for c in market.listed}
    rules = {underlying_id: underlying_rules, **{i: rules_of(c) for i, c in by_id.items()}}
    result = RunResult(initial_cash=initial_cash, final_equity=initial_cash)
    book = _Book(initial_cash, rules, cost, currency, strategy, result)
    last: dict[str, Bar] = {}
    before: Bar | None = None
    step = 0
    for index, bar in enumerate(bars):
        if trade_from is not None and bar.start < trade_from:
            before = bar
            continue
        closes = market.closes(bar.start)
        known = {*book.holdings, *(o.instrument_id for o in book.market),
                 *(o.instrument_id for o in book.resting.values())}  # fmt: skip
        for contract_id in sorted(known):
            contract = by_id[contract_id]
            assert contract.expiry is not None
            if contract.expiry <= bar.start:
                # It ended while the underlying had no candle: at the last price there was.
                assert before is not None
                _settle(book, contract, before.close, contract.expiry, cost)
                continue
            own = market.bar(contract, bar)
            lot = rules[contract_id].lot_size * own.open
            result.too_small += sum(
                1 for o in book.market
                if o.instrument_id == contract_id and o.side == "BUY"
                and lot > min(o.quote_amount or book.cash, book.cash)
            )  # fmt: skip
            book.match(contract_id, own)
            last[contract_id] = own
            holding = book.holdings.get(contract_id)
            if holding is not None:
                holding.highest_close = max(holding.highest_close, own.close)
            if contract.expiry <= closes:
                _settle(book, contract, bar.close, contract.expiry, cost)
        before = bar
        equity = book.equity({i: b.close for i, b in last.items()})
        result.equity.append((bar.start, equity))
        result.bars += 1
        result.bars_exposed += 1 if book.holdings else 0
        decision = strategy.on_bar(
            Context(
                now=bar.start,
                step=step,
                views={underlying_id: View(bars, computed, index)},
                cash=book.cash,
                equity=equity,
                positions={
                    i: Position(h.quantity, h.cost / h.quantity, h.highest_close)
                    for i, h in book.holdings.items()
                },
                open_orders=tuple(
                    OpenOrder(t, o.instrument_id, o.side, o.order_type, o.price or _ZERO, o.quantity or _ZERO)
                    for t, o in book.resting.items()
                ),
                rules=rules,
            )
        )  # fmt: skip
        step += 1
        result.decisions.append((bar.start, tuple(decision.orders), tuple(decision.cancel)))
        book.accept(decision.orders, decision.cancel)

    # Close out: sell what is left at the last close, with costs, ignoring the volume cap.
    for contract_id in list(book.holdings):
        book.execute(
            OrderRequest(contract_id, "SELL", sell_all=True, reason="end of test"),
            last[contract_id], last[contract_id].close, capped=False,
        )  # fmt: skip
    result.final_equity = book.cash
    if result.equity:
        result.equity[-1] = (result.equity[-1][0], book.cash)
    return result
