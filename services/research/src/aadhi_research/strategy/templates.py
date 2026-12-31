"""Starting points for the no-code builder.

Each template is a complete, valid specification plus the list of values a person may
change. A client draws its form from that list, so web and mobile need no knowledge of
strategy kinds. Each template also says, before anyone starts, when that kind of strategy
loses money.
"""

from __future__ import annotations

from typing import Any, Final

from aadhi_contracts import models

from aadhi_research.strategy.goal import MARKET_OPTIONS, OBJECTIVES
from aadhi_research.strategy.spec import parse_spec

__all__ = ["TEMPLATES", "default_spec", "list_templates"]

K = models.StrategyKind
P = models.StrategyParameter

_STOP = P(path="risk.stop_loss_pct", label="Stop loss", value_type="PERCENT", minimum="0.1", maximum="50",
          help="Sell when the price is this far below the average cost.")  # fmt: skip
_EVEN = P(path="risk.breakeven_after_pct", label="Move the stop to the cost after a rise of", value_type="PERCENT",
          minimum="0.5", maximum="100",
          help="Optional. Once the price has closed this far above the average cost, it is sold if it falls "
               "back to the average cost. Selling has its own costs, so that sale ends a little below even, "
               "and a fall that jumps past that price is sold lower.")  # fmt: skip
_PART_AT = P(path="risk.first_target.rise_pct", label="Sell a part after a rise of", value_type="PERCENT",
             minimum="0.5", maximum="100",
             help="Optional, together with the part below. After a close this far above the average cost, a part "
                  "is sold once at the next price, and the stop stays in the market for the rest. No part is sold "
                  "when it or the rest would be too small an order.")  # fmt: skip
_PART = P(path="risk.first_target.sell_pct", label="Part to sell then", value_type="PERCENT", minimum="1", maximum="99",
          help="Optional, together with the rise above. In whole lots; the rest stays under the other rules.")  # fmt: skip
_ALLOCATION = P(path="params.allocation_pct", label="Share of the account to use", value_type="PERCENT",
                minimum="1", maximum="100")  # fmt: skip
_SIZING = P(path="params.sizing.move_pct", label="Usual daily move of a holding, in percent of the account",
            value_type="PERCENT", minimum="0.05", maximum="5",
            help="A purchase is made smaller the more the price moves, so that one bar's usual move "
                 "changes the account by about this much. It never uses more than the instrument's equal part.")  # fmt: skip
_INTERVAL = P(
    path="interval", label="Candle size", value_type="CHOICE", choices=["15m", "1h", "1d"]
)


_MIN_DAYS = P(path="contracts.min_days", label="Buy a contract that still has at least this many days", value_type="INTEGER",
              minimum="2", maximum="60")  # fmt: skip
_CLOSE_DAYS = P(path="contracts.close_days", label="Move on to the next contract this many days before the end", value_type="INTEGER",
                minimum="1", maximum="30", help="Must be less than the days above.")  # fmt: skip
_OPTION_SHARE = P(path="params.allocation_pct", label="Share of the account to spend on options", value_type="PERCENT",
                  minimum="1", maximum="100", help="All of it can be lost, and again with every new purchase.")  # fmt: skip
_OPTION_STOP = P(path="risk.stop_loss_pct", label="Stop loss, from the price of the option", value_type="PERCENT",
                 minimum="0.1", maximum="90", help="The price of an option moves many times more than that of the instrument.")  # fmt: skip
_WHERE_CONTRACTS = (
    "The rules read an instrument that has simulated futures and options, such as the simulated "
    "broad market fund (SIMINDEXETF)."
)


_CONTRACT_RISKS: Final = [
    "Tested on prices made by a formula, which say nothing about real contracts.",
    "A bot buys no more than is on offer at that moment and does not add to it later. With much money it can hold far less than the test did, and so get another result.",
]


def _period(path: str, label: str) -> models.StrategyParameter:
    return P(path=path, label=label, value_type="INTEGER", minimum="2", maximum="500")


def _cmp(left: dict[str, Any], op: str, right: dict[str, Any]) -> dict[str, Any]:
    return {"left": left, "op": op, "right": right}


def _template(
    template_id: str, kind: K, title: str, description: str, spec: dict[str, Any],
    parameters: list[models.StrategyParameter], risks: list[str],
    objective: models.StrategyObjective | None = None,
) -> models.StrategyTemplate:  # fmt: skip
    checked = parse_spec(spec, kind=kind).to_wire()  # a template that does not validate is a bug
    return models.StrategyTemplate(
        template_id=template_id, kind=kind, title=title, description=description, spec=checked,
        parameters=parameters, risks=risks, objective=objective,
    )  # fmt: skip


TEMPLATES: Final[tuple[models.StrategyTemplate, ...]] = (
    _template(
        "trend-moving-average-cross", K.TREND_FOLLOWING, "Trend following: moving-average cross",
        "Buy when a fast average of the price crosses above a slow one, sell when it crosses back.",
        {
            "params": {
                "indicators": {"fast": {"type": "EMA", "period": 20}, "slow": {"type": "EMA", "period": 50}},
                "entry": _cmp({"indicator": "fast"}, "CROSSES_ABOVE", {"indicator": "slow"}),
                "exit": _cmp({"indicator": "fast"}, "CROSSES_BELOW", {"indicator": "slow"}),
            },
            "risk": {"stop_loss_pct": "8"},
            "tunable": {"params.indicators.fast.period": [10, 20, 30], "params.indicators.slow.period": [50, 100]},
        },
        [_period("params.indicators.fast.period", "Fast average, bars"),
         _period("params.indicators.slow.period", "Slow average, bars"), _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["Loses in sideways markets: each false signal costs a small loss plus trading costs.",
         "Enters and leaves late by design, so it gives back part of every move."],
    ),
    _template(
        "momentum-rate-of-change", K.MOMENTUM, "Momentum: rate of change",
        "Buy when the price has risen strongly over a look-back period and is above its average; sell when the rise fades.",
        {
            "params": {
                "indicators": {"change": {"type": "ROC", "period": 20}, "average": {"type": "SMA", "period": 50}},
                "entry": {"all": [_cmp({"indicator": "change"}, "GT", {"value": "5"}),
                                  _cmp({"price": "close"}, "GT", {"indicator": "average"})]},
                "exit": _cmp({"indicator": "change"}, "LT", {"value": "0"}),
            },
            "risk": {"trailing_stop_pct": "10"},
            "tunable": {"params.indicators.change.period": [10, 20, 40]},
        },
        [_period("params.indicators.change.period", "Look-back, bars"),
         _period("params.indicators.average.period", "Average, bars"), _ALLOCATION,
         P(path="risk.trailing_stop_pct", label="Trailing stop", value_type="PERCENT", minimum="0.5", maximum="50"),
         _INTERVAL],
        ["Buys after a rise, so a sharp reversal hits it at full size.",
         "Trades often; costs can take most of the result."],
    ),
    _template(
        "mean-reversion-rsi", K.MEAN_REVERSION, "Mean reversion: oversold bounce",
        "Buy when the RSI shows the price is oversold, sell when it has recovered.",
        {
            "params": {
                "indicators": {"rsi": {"type": "RSI", "period": 14}},
                "entry": _cmp({"indicator": "rsi"}, "LT", {"value": "30"}),
                "exit": _cmp({"indicator": "rsi"}, "GT", {"value": "55"}),
            },
            "risk": {"stop_loss_pct": "6"},
        },
        [_period("params.indicators.rsi.period", "RSI period, bars"),
         P(path="params.entry.right.value", label="Buy below RSI", value_type="DECIMAL", minimum="5", maximum="50"),
         P(path="params.exit.right.value", label="Sell above RSI", value_type="DECIMAL", minimum="40", maximum="95"),
         _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["Buys falling prices: in a lasting downtrend it buys again and again on the way down.",
         "Many small wins and occasional large losses."],
    ),
    _template(
        "breakout-channel", K.BREAKOUT, "Breakout: new high",
        "Buy when the price closes above the highest high of recent bars, sell when it closes below the lowest low.",
        {
            "params": {
                "indicators": {"top": {"type": "HIGHEST", "period": 20, "source": "high"},
                               "bottom": {"type": "LOWEST", "period": 10, "source": "low"}},
                "entry": _cmp({"price": "close"}, "GT", {"indicator": "top", "offset": 1}),
                "exit": _cmp({"price": "close"}, "LT", {"indicator": "bottom", "offset": 1}),
            },
            "risk": {"stop_loss_pct": "8"},
        },
        [_period("params.indicators.top.period", "Entry channel, bars"),
         _period("params.indicators.bottom.period", "Exit channel, bars"), _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["Most breakouts fail; the strategy depends on a few large moves paying for many small losses."],
    ),
    _template(
        "grid-range", K.GRID, "Grid: buy low, sell higher inside a range",
        "Place buys at fixed price levels inside a range and sell each lot one level higher. Works on one instrument.",
        {"params": {"lower": "90", "upper": "110", "levels": 11, "order_amount": "10000"},
         "risk": {"stop_loss_pct": "5"}},
        [P(path="params.lower", label="Lowest price", value_type="DECIMAL", minimum="0.00000001"),
         P(path="params.upper", label="Highest price", value_type="DECIMAL", minimum="0.00000001"),
         P(path="params.levels", label="Number of levels", value_type="INTEGER", minimum="2", maximum="200"),
         P(path="params.order_amount", label="Amount per level", value_type="AMOUNT", minimum="1"),
         P(path="risk.stop_loss_pct", label="Stop below the range", value_type="PERCENT", minimum="0.1", maximum="50"),
         _INTERVAL],
        ["If the price falls below the range the strategy is left holding everything it bought, at a loss.",
         "If the price rises above the range it has sold everything and earns nothing more.",
         "Each step must be wider than the cost of a buy and a sell, or every round trip loses money."],
    ),
    _template(
        "dca-regular", K.DCA, "Regular buying (DCA)",
        "Buy the same amount at a fixed rhythm, whatever the price.",
        {"params": {"amount": "5000", "every_bars": 7}},
        [P(path="params.amount", label="Amount per buy", value_type="AMOUNT", minimum="1"),
         P(path="params.every_bars", label="Buy every N bars", value_type="INTEGER", minimum="1", maximum="10000"),
         P(path="params.take_profit_pct", label="Take profit (optional)", value_type="PERCENT", minimum="0.5", maximum="1000"),
         _INTERVAL],
        ["It does not avoid a falling market; it only spreads the buying price over time.",
         "It is not designed to earn more than investing the whole sum at once."],
    ),
    _template(
        "dca-larger-in-dips", K.DCA, "Regular buying, larger in dips",
        "Buy an amount at a fixed rhythm, and twice as much while the price is well below its own average.",
        {"params": {"amount": "2500", "every_bars": 7, "max_buys": 52,
                    "dip": {"average_bars": 50, "below_pct": "10", "multiple": "2"}}},
        [P(path="params.amount", label="Usual amount per buy", value_type="AMOUNT", minimum="1"),
         P(path="params.every_bars", label="Buy every N bars", value_type="INTEGER", minimum="1", maximum="10000"),
         P(path="params.max_buys", label="Stop after this many buys", value_type="INTEGER", minimum="1", maximum="100000"),
         P(path="params.dip.average_bars", label="Average to hold the price against, bars", value_type="INTEGER", minimum="2", maximum="200"),
         P(path="params.dip.below_pct", label="A dip is this far below the average", value_type="PERCENT", minimum="0.5", maximum="90"),
         P(path="params.dip.multiple", label="Buy this many times as much in a dip", value_type="DECIMAL", minimum="1.1", maximum="5"),
         P(path="params.take_profit_pct", label="Take profit (optional)", value_type="PERCENT", minimum="0.5", maximum="1000"),
         _INTERVAL],
        ["A price that keeps falling is bought at the larger amount every time, so the money is used up sooner and more of it sits in a loss.",
         "It does not avoid a falling market; it only lowers the average buying price while the fall lasts.",
         "It is not designed to earn more than investing the whole sum at once."],
    ),
    _template(
        "rebalance-fixed-weights", K.REBALANCING, "Portfolio rebalancing",
        "Hold fixed shares of several instruments and trade back to them when they drift. Set one weight per instrument.",
        {"params": {"weights": {"ins_00000000000000000000000000": "50", "ins_00000000000000000000000001": "50"},
                    "threshold_pct": "5"}},
        [P(path="params.weights", label="Target share of each instrument, in percent", value_type="PERCENT",
           help="An object of instrument ID to percent. Whatever is left stays in cash."),
         P(path="params.threshold_pct", label="Rebalance when off target by", value_type="PERCENT", minimum="0.5", maximum="50"),
         P(path="params.every_bars", label="Also rebalance every N bars (optional)", value_type="INTEGER", minimum="1", maximum="10000"),
         _INTERVAL],
        ["It sells what has risen and buys what has fallen, so it trails a single asset that keeps rising.",
         "A tight threshold trades often and costs add up."],
    ),
    _template(
        "trend-fast-average-cross", K.TREND_FOLLOWING, "Fast trend following: short averages cross",
        "Buy when a short average of the price crosses above a slightly longer one, sell when it crosses back. Reacts sooner and trades more often than the slower version.",
        {
            "params": {
                "indicators": {"fast": {"type": "EMA", "period": 10}, "slow": {"type": "EMA", "period": 30}},
                "entry": _cmp({"indicator": "fast"}, "CROSSES_ABOVE", {"indicator": "slow"}),
                "exit": _cmp({"indicator": "fast"}, "CROSSES_BELOW", {"indicator": "slow"}),
            },
            "risk": {"stop_loss_pct": "8"},
            "tunable": {"params.indicators.fast.period": [5, 10], "params.indicators.slow.period": [20, 30]},
        },
        [_period("params.indicators.fast.period", "Fast average, bars"),
         _period("params.indicators.slow.period", "Slow average, bars"), _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["Loses in sideways markets, and more often than a slower trend rule: each false signal costs a small loss plus trading costs.",
         "Short averages react to noise as well as to real turns."],
    ),
    _template(
        "pullback-in-uptrend", K.MEAN_REVERSION, "Pullback: short dip in a rising price",
        "Buy when the price has dipped for a few days but is still above its longer average, sell when it has recovered.",
        {
            "params": {
                "indicators": {"rsi": {"type": "RSI", "period": 5}, "average": {"type": "SMA", "period": 50}},
                "entry": {"all": [_cmp({"indicator": "rsi"}, "LT", {"value": "35"}),
                                  _cmp({"price": "close"}, "GT", {"indicator": "average"})]},
                "exit": _cmp({"indicator": "rsi"}, "GT", {"value": "65"}),
            },
            "risk": {"stop_loss_pct": "6"},
        },
        [_period("params.indicators.rsi.period", "RSI period, bars"),
         _period("params.indicators.average.period", "Average, bars"), _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["Some dips are the start of a lasting fall: then it buys just before the price drops further.",
         "It sells at the first recovery, so it misses most of a long rise."],
    ),
    _template(
        "price-band-return", K.MEAN_REVERSION, "Price band: return to the average",
        "Buy when the price closes below its usual range of recent days, sell when it is back above its average.",
        {
            "params": {
                "indicators": {"low": {"type": "BOLLINGER_LOWER", "period": 20}, "average": {"type": "SMA", "period": 20}},
                "entry": _cmp({"price": "close"}, "LT", {"indicator": "low"}),
                "exit": _cmp({"price": "close"}, "GT", {"indicator": "average"}),
            },
            "risk": {"stop_loss_pct": "6"},
        },
        [_period("params.indicators.low.period", "Range, bars"),
         _period("params.indicators.average.period", "Average, bars"), _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["Buys falling prices: in a lasting downtrend it buys again and again on the way down.",
         "A price that leaves its usual range often keeps going the same way."],
    ),
    _template(
        "breakout-slow-sized", K.BREAKOUT, "Slow breakout: new high of two months, sized by movement",
        "Buy when the price closes above its highest high of about two months, sell when it closes below its lowest low of about three weeks. A purchase is smaller the more the price moves. Meant for several instruments at once.",
        {
            "params": {
                "indicators": {"top": {"type": "HIGHEST", "period": 55, "source": "high"},
                               "bottom": {"type": "LOWEST", "period": 20, "source": "low"},
                               "move": {"type": "ATR", "period": 20}},
                "entry": _cmp({"price": "close"}, "GT", {"indicator": "top", "offset": 1}),
                "exit": _cmp({"price": "close"}, "LT", {"indicator": "bottom", "offset": 1}),
                "sizing": {"indicator": "move", "move_pct": "0.75"},
            },
            "risk": {"stop_loss_pct": "15"},
        },
        [_period("params.indicators.top.period", "Entry channel, bars"),
         _period("params.indicators.bottom.period", "Exit channel, bars"), _SIZING, _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["It trades rarely and waits long: months can pass in cash, and it gives back a good part of a rise before it sells.",
         "Most breakouts fail; the strategy depends on a few large moves paying for many small losses.",
         "Instruments that rise and fall together are bought together, so their losses come together too."],
    ),
    _template(
        "trend-filtered-sized", K.TREND_FOLLOWING, "Filtered trend: rising averages above a long-term one, sized by movement",
        "Buy when a short average of the price is above a longer one and the price is above its average of 100 bars, sell when the short average falls below the longer one. A purchase is smaller the more the price moves. Meant for several instruments at once.",
        {
            "params": {
                "indicators": {"fast": {"type": "EMA", "period": 10}, "slow": {"type": "EMA", "period": 30},
                               "long": {"type": "SMA", "period": 100}, "move": {"type": "ATR", "period": 20}},
                "entry": {"all": [_cmp({"indicator": "fast"}, "GT", {"indicator": "slow"}),
                                  _cmp({"price": "close"}, "GT", {"indicator": "long"})]},
                "exit": _cmp({"indicator": "fast"}, "LT", {"indicator": "slow"}),
                "sizing": {"indicator": "move", "move_pct": "0.75"},
            },
            "risk": {"stop_loss_pct": "10"},
        },
        [_period("params.indicators.fast.period", "Fast average, bars"),
         _period("params.indicators.slow.period", "Slow average, bars"),
         _period("params.indicators.long.period", "Long-term average, bars"), _SIZING, _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["Loses in sideways markets: each false signal costs a small loss plus trading costs.",
         "After a stop it buys again while the averages still point up, so a choppy rise costs several stops.",
         "Instruments that rise and fall together are bought together, so their losses come together too."],
    ),
    # The two below take every number from long published conventions and none from a price
    # file (ADR 0077): the 55 and 20 bar channels, the 20 bar range and one percent of the
    # account per usual move are those of the Turtle rules of the 1980s; the 50 and 200 bar
    # averages are the best known pair. Not the whole of those rules is taken: see the record.
    _template(
        "breakout-channel-sized", K.BREAKOUT, "Channel breakout: new high of 55 bars, sized by movement",
        "Buy when the price closes above its highest high of 55 bars, sell when it closes below its lowest low of 20 bars. A purchase is smaller the more the price moves. Meant for several instruments at once. The numbers are long published conventions and were not fitted to prices.",
        {
            "params": {
                "indicators": {"top": {"type": "HIGHEST", "period": 55, "source": "high"},
                               "bottom": {"type": "LOWEST", "period": 20, "source": "low"},
                               "move": {"type": "ATR", "period": 20}},
                "entry": _cmp({"price": "close"}, "GT", {"indicator": "top", "offset": 1}),
                "exit": _cmp({"price": "close"}, "LT", {"indicator": "bottom", "offset": 1}),
                "sizing": {"indicator": "move", "move_pct": "1"},
            },
            "risk": {"stop_loss_pct": "20"},
        },
        [_period("params.indicators.top.period", "Entry channel, bars"),
         _period("params.indicators.bottom.period", "Exit channel, bars"), _SIZING, _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["It trades rarely and waits long: months can pass in cash, and it gives back a good part of a rise before it sells.",
         "Most breakouts fail; the strategy depends on a few large moves paying for many small losses.",
         "Instruments that rise and fall together are bought together, so their losses come together too."],
    ),
    _template(
        "trend-long-averages-sized", K.TREND_FOLLOWING, "Long trend: 50-bar average above the 200-bar one, sized by movement",
        "Buy when the average of the price over 50 bars is above its average over 200 bars, sell when it falls below. A purchase is smaller the more the price moves. Meant for several instruments at once. The numbers are long published conventions and were not fitted to prices.",
        {
            "params": {
                "indicators": {"fast": {"type": "SMA", "period": 50}, "slow": {"type": "SMA", "period": 200},
                               "move": {"type": "ATR", "period": 20}},
                "entry": _cmp({"indicator": "fast"}, "GT", {"indicator": "slow"}),
                "exit": _cmp({"indicator": "fast"}, "LT", {"indicator": "slow"}),
                "sizing": {"indicator": "move", "move_pct": "1"},
            },
            "risk": {"stop_loss_pct": "20"},
        },
        [_period("params.indicators.fast.period", "Fast average, bars"),
         _period("params.indicators.slow.period", "Slow average, bars"), _SIZING, _ALLOCATION, _STOP, _EVEN, _PART_AT, _PART, _INTERVAL],
        ["It is slow: it buys long after a rise began and sells long after it ended, and needs 200 bars of prices before it does anything.",
         "Loses in sideways markets: each false signal costs a loss plus trading costs.",
         "Instruments that rise and fall together are bought together, so their losses come together too."],
    ),
    # Decided on quotes and not on candles, so it cannot be tested on the past (ADR 0094).
    _template(
        "price-gap-two-exchanges", K.ARBITRAGE, "Price gap: buy cheaper, sell dearer on another exchange",
        "Watch the same share or coin on two exchanges. When the gap between them is larger than every cost, buy on the cheaper one and sell as much on the dearer one at once. Give the bot both listings, for example BTCINR on SIM and on SIM2.",
        {"params": {"stock_pct": "50", "trade_pct": "10", "min_net_pct": "0.1"}, "risk": {"stop_loss_pct": "10"}},
        [P(path="params.min_net_pct", label="Least that must be left after all costs", value_type="PERCENT", minimum="0", maximum="10",
           help="In percent of the purchase. Fees, taxes and an allowance for a moving price are already taken off."),
         P(path="params.trade_pct", label="Most money for one purchase", value_type="PERCENT", minimum="1", maximum="50"),
         P(path="params.stock_pct", label="Money put into holdings at the start", value_type="PERCENT", minimum="10", maximum="90",
           help="It can only sell what it already has on the dearer exchange. These holdings rise and fall with the price."),
         P(path="risk.stop_loss_pct", label="Stop when everything together has lost", value_type="PERCENT", minimum="0.5", maximum="50")],
        ["The gaps on the simulated exchanges are made by us. A gain on them says nothing about a real market.",
         "On real exchanges most gaps are smaller than the costs, and faster traders close the others within milliseconds.",
         "The holdings it needs can lose far more than the gaps bring in.",
         "One of the two orders can fail to fill. What was bought too much is then sold at the next price, often at a loss.",
         "It cannot be tested on past candles, because a candle does not show a gap."],
    ),
    # What the three below buy is not the instrument the rules read but a contract on it
    # (ADR 0079). Contracts are only bought, so a falling price needs the put.
    _template(
        "trend-index-future", K.TREND_FOLLOWING, "Futures: buy the future while the trend is up",
        "Buy the future when a short average of the price is above a longer one, sell when it falls below. " + _WHERE_CONTRACTS + " The full value of what it buys is set aside.",
        {
            "params": {
                "indicators": {"fast": {"type": "SMA", "period": 20}, "slow": {"type": "SMA", "period": 50}},
                "entry": _cmp({"indicator": "fast"}, "GT", {"indicator": "slow"}),
                "exit": _cmp({"indicator": "fast"}, "LT", {"indicator": "slow"}),
            },
            "risk": {"stop_loss_pct": "8"},
            "contracts": {"kind": "FUTURE", "min_days": 10, "close_days": 3},
        },
        [_period("params.indicators.fast.period", "Fast average, bars"),
         _period("params.indicators.slow.period", "Slow average, bars"), _ALLOCATION, _STOP, _MIN_DAYS, _CLOSE_DAYS, _INTERVAL],
        ["Loses in sideways markets: each false signal costs a small loss plus trading costs.",
         "Moving from one contract to the next costs a sale and a purchase every month.",
         "A price that jumps past the stop loses more than the stop.",
         "With less money than one lot is worth it buys nothing.", *_CONTRACT_RISKS],
    ),
    _template(
        "trend-index-call", K.TREND_FOLLOWING, "Options: buy a call while the trend is up",
        "Buy a call option when a short average of the price is above a longer one, sell when it falls below. " + _WHERE_CONTRACTS,
        {
            "params": {
                "indicators": {"fast": {"type": "SMA", "period": 20}, "slow": {"type": "SMA", "period": 50}},
                "entry": _cmp({"indicator": "fast"}, "GT", {"indicator": "slow"}),
                "exit": _cmp({"indicator": "fast"}, "LT", {"indicator": "slow"}),
                "allocation_pct": "10",
            },
            "risk": {"stop_loss_pct": "50"},
            "contracts": {"kind": "CALL", "min_days": 20, "close_days": 5},
        },
        [_period("params.indicators.fast.period", "Fast average, bars"),
         _period("params.indicators.slow.period", "Slow average, bars"), _OPTION_SHARE, _OPTION_STOP, _MIN_DAYS, _CLOSE_DAYS, _INTERVAL],
        ["An option loses value every day, also when the price does not move. A slow rise is not enough.",
         "All that was paid for an option can be lost, and the next purchase can lose it again.",
         "Several options in a row can end with a loss; the strategy depends on a few large rises paying for them.",
         *_CONTRACT_RISKS],
    ),
    _template(
        "trend-index-put", K.TREND_FOLLOWING, "Options: buy a put while the trend is down",
        "Buy a put option, which gains when the price falls, when a short average of the price is below a longer one. Sell when it rises above. " + _WHERE_CONTRACTS,
        {
            "params": {
                "indicators": {"fast": {"type": "SMA", "period": 20}, "slow": {"type": "SMA", "period": 50}},
                "entry": _cmp({"indicator": "fast"}, "LT", {"indicator": "slow"}),
                "exit": _cmp({"indicator": "fast"}, "GT", {"indicator": "slow"}),
                "allocation_pct": "10",
            },
            "risk": {"stop_loss_pct": "50"},
            "contracts": {"kind": "PUT", "min_days": 20, "close_days": 5},
        },
        [_period("params.indicators.fast.period", "Fast average, bars"),
         _period("params.indicators.slow.period", "Slow average, bars"), _OPTION_SHARE, _OPTION_STOP, _MIN_DAYS, _CLOSE_DAYS, _INTERVAL],
        ["A price that rises or stands still makes the put lose value, and that can last for a long time.",
         "An option loses value every day, also when the price does not move.",
         "All that was paid for an option can be lost, and the next purchase can lose it again.",
         *_CONTRACT_RISKS],
        # Not "follow a rise", which is what its kind usually is for: it buys while the price falls.
        objective=models.StrategyObjective.OWN_RULES,
    ),
)  # fmt: skip

# The first template of a kind is what the builder starts from.
_BY_KIND: Final = {template.kind: template for template in reversed(TEMPLATES)}


def list_templates() -> models.StrategyTemplateList:
    return models.StrategyTemplateList(
        items=list(TEMPLATES), markets=list(MARKET_OPTIONS), objectives=list(OBJECTIVES)
    )


def default_spec(kind: models.StrategyKind) -> dict[str, Any] | None:
    """The template specification of a kind, or None when the kind has no template."""
    template = _BY_KIND.get(kind)
    return dict(template.spec) if template is not None else None
