"""Plain language to a draft specification.

This drafter is a fixed set of patterns, not a language model. It understands a small,
documented vocabulary (averages crossing, RSI levels, breakouts, regular buying, grids,
stops) and says exactly which parts of the text it used and which it ignored. Whatever
drafts a specification, this code or a model later, the output is only ever a proposal:
it goes through the same static checks as a hand-built specification and a person reviews
the read-back before anything is saved (execution plan rule 3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models

from aadhi_research.strategy.spec import RULE_KINDS

__all__ = ["DRAFTER", "Draft", "DraftRefused", "draft"]

DRAFTER: Final = "rules-drafter@2"
K = models.StrategyKind

# Version 3.0 section 2: binary options and manipulative strategies are excluded.
_EXCLUDED: Final = {
    r"binary\s+options?": "Binary options are not offered.",
    r"spoof|layering|quote\s+stuffing|wash\s+trad|pump\s+and\s+dump|\bpump\b|front[- ]?run|corner\s+the\s+market|paint(ing)?\s+the\s+tape|marking\s+the\s+close":
        "Strategies that manipulate a market are not allowed.",
}  # fmt: skip
_UNSUPPORTED: Final = {
    r"\bshort\b|short[- ]sell": "short selling",
    r"leverage|margin|\b\d+x\b": "leverage",
    r"\boptions?\b|\bfutures?\b|perpetual": "derivatives",
    r"guarantee": "a guaranteed result (no strategy has one)",
}

_UNIT = r"(?:[- ]?(?:day|bar|period|candle|hour|week)s?)?"
_AVG = r"(sma|ema|simple moving average|exponential moving average|moving average|ma|average)"
_NUM = r"(\d+(?:\.\d+)?)"
_PCT = r"\s*(?:of|at|to|:|=|is)?\s*" + _NUM + r"\s*(?:%|percent|per cent)"
_MONEY = r"(?:rs\.?|inr|₹|\$|usd|usdt)?\s*([\d,]+(?:\.\d+)?)\s*(?:rupees|rs|inr|usd|usdt|dollars)?"

_CROSS = re.compile(
    rf"(\d+){_UNIT}\s*{_AVG}\s+(?:\w+\s+)?(?:crosses|cross|crossing|goes|moves|rises|falls|is)\s+(above|over|below|under)\s+(?:the\s+)?(\d+){_UNIT}\s*{_AVG}?"
)
_PRICE_AVG = re.compile(
    rf"price\s+(?:\w+\s+)?(above|over|below|under)\s+(?:the\s+|its\s+)?(\d+){_UNIT}\s*{_AVG}"
)
_RSI = re.compile(rf"rsi\s*\(?(\d+)?\)?\s*(?:\w+\s+)?(below|under|above|over|<|>)\s*{_NUM}")
_BREAK = re.compile(
    rf"(?:breaks?|closes?|goes|moves)\s+(above|below)\s+(?:the|its)\s+(\d+){_UNIT}\s+(high|low)"
)
_DCA = re.compile(
    rf"(?:buy|invest|purchase)\s+{_MONEY}\s*(?:worth\s*)?(?:of\s+\w+\s+)?every\s+(?:(\d+)\s+)?(day|week|month|bar|hour|candle)s?"
)
_BACK = re.compile(r"\b(?:it|they|that)\s+cross(?:es)?\s+(?:back\s+)?(above|over|below|under)")
_GRID_RANGE = re.compile(r"between\s+([\d,]+(?:\.\d+)?)\s+and\s+([\d,]+(?:\.\d+)?)")
_GRID_LEVELS = re.compile(r"(\d+)\s+(?:levels|grids|steps|orders)")
_GRID_AMOUNT = re.compile(rf"{_MONEY}\s*(?:per|each|a|for each)\s+(?:level|grid|order|step)")
_TRAIL = re.compile(r"trailing[- ]stop(?:[- ]loss)?" + _PCT)
_STOP = re.compile(r"(?<!trailing )(?<!trailing-)stop[- ]?loss" + _PCT)
_TAKE = re.compile(r"(?:take[- ]?profit|profit target|target)" + _PCT)
_ALLOC = re.compile(r"(?:use|allocate|with)\s+" + _NUM + r"\s*(?:%|percent)\s+of")
_SUM = r"((?:rs\.?|inr|₹|\$|usdt?)\s*)?([\d,]+(?:\.\d+)?)\s*(lakhs?|crores?|k)?(?:\s*(rupees|rs|inr|usdt?|dollars|%|percent|per cent))?"
_PERCENT: Final = ("%", "percent", "per cent")
_CAPITAL = re.compile(
    rf"\b(?:capital|budget|start(?:ing)? with|set(?:ting)? aside|(?:use|invest|spend)\s+(?:up to|at most|no more than))\s*(?::|of|is|=)?\s*{_SUM}"
)
_MAX_LOSS = re.compile(
    rf"(?:\blose\s+(?:at most|no more than|up to|not more than)|\b(?:maximum|max|largest|biggest)\s+loss(?:\s+(?:of|is))?|\bstop (?:altogether )?after losing)\s*(?::|=)?\s*{_SUM}"
)
_MARKETS: Final = {
    models.StrategyMarket.SHARES: re.compile(
        r"\b(?:shares?|stocks?|equit(?:y|ies)|nse|bse|etfs?|nifty)\b"
    ),
    models.StrategyMarket.CRYPTO: re.compile(
        r"\b(?:crypto(?:currency|currencies)?|coins?|bitcoin|btc|ethereum|eth|solana)\b"
    ),
}
_FILLER = re.compile(r"\b(?:trade|trading|only|for|on|in|the|indian|exchange traded|market)\b")
_OBJECTIVES: Final = {
    K.DCA: models.StrategyObjective.BUY_REGULARLY,
    K.TREND_FOLLOWING: models.StrategyObjective.FOLLOW_RISES,
    K.MOMENTUM: models.StrategyObjective.FOLLOW_RISES,
    K.BREAKOUT: models.StrategyObjective.FOLLOW_RISES,
    K.MEAN_REVERSION: models.StrategyObjective.BUY_DIPS,
    K.GRID: models.StrategyObjective.TRADE_A_RANGE,
}
_INTERVAL = re.compile(
    r"\b(1[- ]?min(?:ute)?|5[- ]?min(?:ute)?|15[- ]?min(?:ute)?|hourly|1[- ]?hour|1h|daily|1[- ]?day|1d)\b"
)
_INTERVALS: Final = {"1m": "1m", "5m": "5m", "15": "15m", "ho": "1h", "1h": "1h", "1-": "1h", "1 ": "1h", "da": "1d", "1d": "1d"}  # fmt: skip
_SPLIT = re.compile(r"[.;\n]|,|\bthen\b|\band\b(?=\s+(?:sell|exit|close|buy|enter|go long))")
_EXIT_WORDS = re.compile(r"\b(sell|exit|close|get out)\b")
_ENTRY_WORDS = re.compile(r"\b(buy|enter|go long|purchase|invest)\b")


class DraftRefused(Exception):
    """The text asks for something the platform does not do. The message says what."""


@dataclass(slots=True)
class Draft:
    kind: models.StrategyKind | None = None
    spec: dict[str, Any] | None = None
    goal: dict[str, Any] = field(default_factory=dict)
    """What the text says about the market, the money and the largest loss."""
    understood: list[str] = field(default_factory=list)
    not_understood: list[str] = field(default_factory=list)


def _number(text: str) -> str:
    return text.replace(",", "")


def _sum(match: re.Match[str], market: models.StrategyMarket | None, capital: dict[str, str] | None) -> dict[str, str] | None:  # fmt: skip
    """An amount with its currency. A percentage is of the capital, so it needs one."""
    before, digits, scale, after = match.groups()
    amount = Decimal(_number(digits))
    amount *= {"l": 100_000, "c": 10_000_000, "k": 1_000}.get((scale or " ")[0], 1)
    if after in _PERCENT:
        if capital is None:
            return None
        return {**capital, "amount": format((Decimal(capital["amount"]) * amount / 100).normalize(), "f")}  # fmt: skip
    said = f"{before or ''}{after or ''}"
    if "$" in said or "usd" in said or "dollar" in said:
        currency = "USDT"
    elif said.strip() or market is not models.StrategyMarket.CRYPTO:
        currency = "INR"
    else:
        currency = capital["currency"] if capital else "INR"
    return {"amount": format(amount.normalize(), "f"), "currency": currency}


def _average(word: str | None) -> str:
    return "EMA" if word and word.startswith(("ema", "exponential")) else "SMA"


def _cmp(left: dict[str, Any], op: str, right: dict[str, Any]) -> dict[str, Any]:
    return {"left": left, "op": op, "right": right}


def _up(word: str) -> bool:
    return word in ("above", "over", ">")


def draft(text: str, kind: models.StrategyKind | None = None) -> Draft:
    """Read ``text`` into a draft. Raises ``DraftRefused`` for excluded strategies."""
    # Digit groups: 100,000 and, as written in India, 1,00,000.
    lowered = re.sub(r"(?<=\d),(?=(?:\d{2},)*\d{3}(?!\d))", "", " ".join(text.lower().split()))
    for pattern, message in _EXCLUDED.items():
        if re.search(pattern, lowered):
            raise DraftRefused(message)
    result = Draft()
    for pattern, what in _UNSUPPORTED.items():
        if re.search(pattern, lowered):
            result.not_understood.append(f"Not available: {what}. The strategy is long only, without borrowing.")  # fmt: skip

    indicators: dict[str, dict[str, Any]] = {}
    rules: dict[str, list[dict[str, Any]]] = {"entry": [], "exit": []}
    risk: dict[str, str] = {}
    extra: dict[str, Any] = {}
    families: list[models.StrategyKind] = []

    def indicator(kind_: str, period: int, source: str = "close") -> dict[str, Any]:
        name = f"{kind_.lower()}_{period}" + ("" if source == "close" else f"_{source}")
        indicators[name] = {"type": kind_, "period": period, "source": source}
        return {"indicator": name}

    markets = [market for market, words in _MARKETS.items() if words.search(lowered)]
    market = markets[0] if len(markets) == 1 else None
    if market is not None:
        result.goal["market"] = market.value

    clauses = [c for part in _SPLIT.split(lowered) if (c := part.strip())]
    # The money first, wherever it stands: a largest loss in percent is a share of it.
    for clause in clauses:
        if (match := _CAPITAL.search(clause)) and match.group(4) not in _PERCENT:
            result.goal["capital"] = _sum(match, market, None)
            break

    side = "entry"
    last_cross: tuple[dict[str, Any], dict[str, Any]] | None = None
    for clause in clauses:
        if _EXIT_WORDS.search(clause) and not _ENTRY_WORDS.search(clause):
            side = "exit"
        elif _ENTRY_WORDS.search(clause):
            side = "entry"
        # A clause that says nothing but the market has been read in full.
        used = market is not None and not _FILLER.sub("", _MARKETS[market].sub("", clause)).strip()
        if match := _MAX_LOSS.search(clause):
            if (loss := _sum(match, market, result.goal.get("capital"))) is not None:
                result.goal["max_loss"] = loss
                used = True
        elif (match := _CAPITAL.search(clause)) and match.group(4) not in _PERCENT:
            used = _sum(match, market, None) == result.goal.get("capital")
        if match := _INTERVAL.search(clause):
            extra["interval"] = _INTERVALS[match.group(1)[:2]]
            used = True
        if match := _TRAIL.search(clause):
            risk["trailing_stop_pct"] = match.group(1)
            used = True
        if match := _STOP.search(clause):
            risk["stop_loss_pct"] = match.group(1)
            used = True
        if match := _TAKE.search(clause):
            risk["take_profit_pct"] = match.group(1)
            used = True
        if match := _ALLOC.search(clause):
            extra["allocation_pct"] = match.group(1)
            used = True
        if match := _DCA.search(clause):
            every = int(match.group(2) or 1) * {"week": 7, "month": 30}.get(match.group(3), 1)
            extra["dca"] = {"amount": _number(match.group(1)), "every_bars": every}
            if match.group(3) in ("day", "week", "month"):
                extra.setdefault("interval", "1d")
            elif match.group(3) == "hour":
                extra.setdefault("interval", "1h")
            result.understood.append(clause)
            continue
        if "grid" in lowered:
            grid = extra.setdefault("grid", {})
            if match := _GRID_RANGE.search(clause):
                grid["lower"], grid["upper"] = _number(match.group(1)), _number(match.group(2))
                used = True
            if match := _GRID_LEVELS.search(clause):
                grid["levels"] = int(match.group(1))
                used = True
            if match := _GRID_AMOUNT.search(clause):
                grid["order_amount"] = _number(match.group(1))
                used = True
        if match := _CROSS.search(clause):
            fast = indicator(_average(match.group(2)), int(match.group(1)))
            slow = indicator(_average(match.group(5) or match.group(2)), int(match.group(4)))
            up = _up(match.group(3))
            rules[side].append(_cmp(fast, "CROSSES_ABOVE" if up else "CROSSES_BELOW", slow))
            families.append(K.TREND_FOLLOWING)
            last_cross = (fast, slow)
            used = True
        elif (match := _BACK.search(clause)) and last_cross is not None:
            # "sell when it crosses back below": the same two averages as the last cross.
            op = "CROSSES_ABOVE" if _up(match.group(1)) else "CROSSES_BELOW"
            rules[side].append(_cmp(last_cross[0], op, last_cross[1]))
            used = True
        elif match := _PRICE_AVG.search(clause):
            average = indicator(_average(match.group(3)), int(match.group(2)))
            rules[side].append(_cmp({"price": "close"}, "GT" if _up(match.group(1)) else "LT", average))  # fmt: skip
            families.append(K.TREND_FOLLOWING)
            used = True
        if match := _RSI.search(clause):
            rsi = indicator("RSI", int(match.group(1) or 14))
            up = _up(match.group(2))
            rules[side].append(_cmp(rsi, "GT" if up else "LT", {"value": match.group(3)}))
            families.append(K.MOMENTUM if up and side == "entry" else K.MEAN_REVERSION)
            used = True
        if match := _BREAK.search(clause):
            high = match.group(3) == "high"
            channel = indicator("HIGHEST" if high else "LOWEST", int(match.group(2)), match.group(3))  # fmt: skip
            rules[side].append(_cmp({"price": "close"}, "GT" if match.group(1) == "above" else "LT", {**channel, "offset": 1}))  # fmt: skip
            families.append(K.BREAKOUT)
            used = True
        if used:
            result.understood.append(clause)
        elif len(clause.split()) >= 2:
            result.not_understood.append(clause)

    spec: dict[str, Any] = {"risk": risk}
    if "interval" in extra:
        spec["interval"] = extra["interval"]
    if "dca" in extra:
        result.kind = K.DCA
        spec["params"] = extra["dca"]
        if "take_profit_pct" in risk:
            spec["params"]["take_profit_pct"] = risk.pop("take_profit_pct")
    elif extra.get("grid"):
        result.kind = K.GRID
        spec["params"] = extra["grid"]
    elif rules["entry"]:
        result.kind = kind if kind in RULE_KINDS else next(
            (family for family in families), K.CUSTOM_RULES
        )  # fmt: skip
        params: dict[str, Any] = {
            "indicators": indicators,
            "entry": rules["entry"][0] if len(rules["entry"]) == 1 else {"all": rules["entry"]},
        }
        if rules["exit"]:
            params["exit"] = rules["exit"][0] if len(rules["exit"]) == 1 else {"any": rules["exit"]}
        if "allocation_pct" in extra:
            params["allocation_pct"] = extra["allocation_pct"]
        spec["params"] = params
    else:
        return result  # nothing that says when to buy
    if result.kind in _OBJECTIVES:
        result.goal["objective"] = _OBJECTIVES[result.kind].value
    spec["kind"] = result.kind.value
    result.spec = spec
    return result
