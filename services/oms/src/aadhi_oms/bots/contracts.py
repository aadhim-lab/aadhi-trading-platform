"""Futures and options in a bot (ADR 0080). All of it is simulated.

The rules read the underlying. The contract is chosen by the class a backtest uses
(``aadhi_research.strategy.contracts``), so what was tested is what runs. What a bot adds:

- a contract ends without an order. Its result is booked once, from the final price the data
  service states, the same fact the ledger and the risk service close from;
- until that is booked, and while an order in the contract is not known to have ended, the
  bot opens nothing;
- a contract is bought only if its last candle and its quote agree.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_research.strategy.builtin import RuleStrategy, build_strategy
from aadhi_research.strategy.contracts import SETTLEMENT, ContractStrategy
from aadhi_research.strategy.sdk import Fill
from aadhi_research.strategy.spec import RulesParams, StrategySpec
from aadhi_sdk.fees import SIM_CONTRACTS
from aadhi_sdk.money import Rounding, divide

from aadhi_oms.bots.book import Book

__all__ = [
    "BOTS_MAY_TRADE_CONTRACTS",
    "MAY_HOLD_LESS",
    "NOT_YET",
    "WAITS_FOR_THE_END",
    "asset_class_of",
    "book_end",
    "ended",
    "still_held",
    "strategy_of",
    "terms_of",
    "with_still_held",
]

BOTS_MAY_TRADE_CONTRACTS: Final = True
"""Goes together with ``CONTRACT_SOURCES`` of the risk service. Turned off, a bot for these is
no longer created, and risk lets one that runs only sell what it holds."""
NOT_YET: Final = "Bots cannot trade futures and options now. This strategy can be tested, not run."
MAY_HOLD_LESS: Final = (
    " It buys no more of a future or option than is on offer at that moment and does not add to "
    "it later, so it can hold far less than its test did, and get another result."
)
WAITS_FOR_THE_END: Final = (
    "A future or option of this bot has ended and its result is not known yet: its final price "
    "or the end of its last order is missing. Nothing was decided."
)


_STILL_HOLDS: Final = " It still holds "


def asset_class_of(spec: StrategySpec) -> str:
    assert spec.contracts is not None
    return "FUTURE" if spec.contracts.kind == "FUTURE" else "OPTION"


def terms_of(contract: models.Instrument) -> dict[str, str]:
    assert contract.expiry is not None
    return {
        "expiry": contract.expiry.isoformat(),
        "asset_class": contract.asset_class.value,
        "symbol": contract.symbol,
    }


def strategy_of(
    spec: StrategySpec, underlying_id: str, listed: list[models.Instrument],
    closes: Any = None,
) -> ContractStrategy:  # fmt: skip
    """The strategy as a test runs it. Without a list it can hear of fills, not decide."""
    assert spec.contracts is not None and isinstance(spec.params, RulesParams)
    inner = build_strategy(spec, [underlying_id])
    assert isinstance(inner, RuleStrategy)
    return ContractStrategy(
        inner, spec.params, spec.risk, spec.contracts, underlying_id, listed, closes
    )


def ended(book: Book, now: datetime) -> list[str]:
    """The contracts the bot still holds in its book although they have ended."""
    return sorted(
        i for i in book.holdings
        if i in book.contracts and datetime.fromisoformat(book.contracts[i]["expiry"]) <= now
    )  # fmt: skip


def book_end(book: Book, final: models.FinalSettlement, by_hand: Decimal) -> tuple[Fill, str]:
    """Book the end of a held contract at its final price, less the tax on its value.

    ``by_hand`` is how many units the account sold of it in orders that are not a bot's. A
    price above what the bot paid is not counted on them: they leave at the bot's own cost,
    because nobody made that gain. A loss counts in full."""
    contract_id = final.instrument_id
    terms = book.contracts[contract_id]
    holding = book.holdings[contract_id]
    gone = Decimal(0)
    if final.price > holding.average_cost:
        gone = min(by_hand, holding.quantity)
    value = (holding.quantity - gone) * final.price
    tax = sum(
        (divide(value * bought, Decimal(1), 2, Rounding.HALF_UP)
         for _, bought, _ in SIM_CONTRACTS.settlement_rates(terms["asset_class"])),
        Decimal(0),
    )  # fmt: skip
    whole = value + (gone * holding.average_cost if gone else Decimal(0))
    quantity, result = book.settle(contract_id, whole, tax)
    price = divide(whole, quantity, 8, Rounding.HALF_EVEN) if gone else final.price
    fill = Fill(
        at=final.settled_at, instrument_id=contract_id, side="SELL", quantity=quantity,
        price=price, reference_price=price, costs=tax, order_type="MARKET",
        reason="settled in cash at the end of the contract", tag=SETTLEMENT, partial=False,
        realised=result,
    )  # fmt: skip
    worthless = " It ended worthless, so all that was paid for it is lost." if final.price == 0 else ""  # fmt: skip
    sold = f" {gone.normalize():f} of its units were sold by hand before, so no gain is counted for the bot on them." if gone else ""  # fmt: skip
    said = f"{terms['symbol']} has ended and was settled at {final.price:f} {final.currency}.{worthless}{sold} Simulated."  # fmt: skip
    return fill, said


def with_still_held(reason: str | None, state: str, book: Book) -> str | None:
    """Why a bot is not running, with what it holds now instead of what it held before."""
    first = (reason or "").split(_STILL_HOLDS)[0]
    held = still_held(book)
    return f"{first or f'The bot is {state.lower()}.'}{held}" if held else first or None


def still_held(book: Book) -> str:
    """What a person must know of a bot that stops while it holds a contract, or nothing."""
    held = [book.contracts[i] for i in sorted(book.holdings) if i in book.contracts]
    if not held:
        return ""
    names = ", ".join(
        f"{t['symbol']} (ends {datetime.fromisoformat(t['expiry']):%d %b %Y, %H:%M} UTC)"
        for t in held
    )
    return (
        f"{_STILL_HOLDS}{names}. Nothing sells it now. If you do not sell it by hand, it is "
        "settled in cash at its end, and an option can then be worth nothing."
    )
