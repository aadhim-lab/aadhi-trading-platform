"""Reading the money and the largest loss of a strategy from plain words.

A sum is taken only when everything from the words that announce it to the end of the
statement is understood. "Up to 5000 per order" is not a budget of 5,000, and "5,000 to
10,000" is not one sum, so neither is read, and the caller lists the clause as not understood.
The same holds when the text states two different sums for one thing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Final

__all__ = [
    "CRYPTO_WORDS",
    "FILLER",
    "SHARE_WORDS",
    "Sums",
    "form_currency",
    "in_currency",
    "read_sums",
]

SHARE_WORDS: Final = r"\b(?:shares?|stocks?|equit(?:y|ies)|nse|bse|etfs?|nifty)\b"
CRYPTO_WORDS: Final = (
    r"\b(?:crypto(?:currency|currencies)?|coins?|bitcoin|btc|ethereum|eth|solana)\b"
)
FILLER: Final = r"\b(?:trade|trading|only|for|on|in|the|indian|exchange traded|market)\b"

_SCALES: Final = {
    "k": 1_000, "thousand": 1_000, "l": 100_000, "lac": 100_000, "lacs": 100_000,
    "lakh": 100_000, "lakhs": 100_000, "mn": 1_000_000, "million": 1_000_000,
    "cr": 10_000_000, "crs": 10_000_000, "crore": 10_000_000, "crores": 10_000_000,
}  # fmt: skip
_SCALE = "|".join(sorted(_SCALES, key=len, reverse=True))
_BEFORE = r"rs|inr|₹|usdt|usd|\$"
_AFTER = r"/-|rupees?|rs|inr|₹|usdt|usd|dollars?|\$"
_LINK = r"(?:\s*(?::|=)|\s+(?:of|is))*\s*"
_PART = re.compile(rf"(\d+(?:\.\d+)?)\s*(?:({_SCALE})\b)?")
_SUM = re.compile(
    rf"{_LINK}(?P<before>{_BEFORE})?\s*(?P<parts>\d+(?:\.\d+)?\s*(?:(?:{_SCALE})\b)?"
    rf"(?:\s+\d+(?:\.\d+)?\s*(?:{_SCALE})\b)*)\s*(?:(?P<after>{_AFTER})(?!\w)|(?P<percent>%|percent\b|per cent\b))?"
)
_OF_IT = re.compile(r"\s*of (?:it|that|(?:the |my |this )?(?:capital|money|budget))\b")
# What may follow a sum without changing what it means.
_TAIL = re.compile(rf"{FILLER}|{SHARE_WORDS}|{CRYPTO_WORDS}|\b(?:total|all|altogether|overall)\b")
_COUNT = re.compile(rf"\s*(?:{SHARE_WORDS}|{CRYPTO_WORDS})")  # "20 shares" is not money
_NEXT = re.compile(r"(?:^|\s+)(?:when|and(?!\s*(?:\d|₹|\$|rs\b|inr\b|usd)))\b.*")
_RATE = re.compile(
    r"\b(?:per|each|every|daily|weekly|monthly|yearly|an? (?:day|week|month|year|trade|order|time)|at a time|at once|only)\b"
)
# A number follows at once or after a word or two, such as "budget around 5000".
_AHEAD = r"(?=[\s:=]*(?:(?!when|if|and|but)[a-z]+\s+){0,2}[₹$]?\s*\d)"
_MENTION = re.compile(r"\b(?:capital|budget|lose|losing|(?:maximum|max|largest|biggest) loss)\b")
_SHARE_OF = re.compile(r"(?:%|percent|per cent)\s*of\s+(?:the |my |this )?(?:capital|budget)\b")
_START = re.compile(rf"\bstart(?:ing)? with\b{_AHEAD}")
_CAPITAL = re.compile(
    rf"\b(?:capital|budget|set(?:ting)? aside|(?:use|invest|spend)\s+(?:up to|at most|no more than))\b{_AHEAD}"
)
_LOSS = re.compile(
    rf"\b(?:lose\s+(?:at most|no more than|up to|not more than)|(?:maximum|max|largest|biggest)\s+loss|stop\s+(?:altogether\s+)?after\s+losing)\b{_AHEAD}"
)


@dataclass(slots=True)
class Sums:
    goal: dict[str, dict[str, str]] = field(default_factory=dict)
    """``capital`` and ``max_loss``, where the text states them once and clearly."""
    unsaid: set[str] = field(default_factory=set)
    """The ones whose currency the text does not name."""
    read: set[str] = field(default_factory=set)
    """The clauses a sum was taken from."""
    unread: list[str] = field(default_factory=list)
    """The clauses that speak of a sum that could not be taken."""


@dataclass(frozen=True, slots=True)
class _Said:
    amount: Decimal
    currency: str | None  # None when it is not named
    percent: bool


def _read(rest: str, *, conditional: bool = False) -> _Said | None:
    """The one sum that ``rest`` starts with, or None when there is any doubt about it.
    ``conditional``: a "when" after it says when to spend it, not when to buy."""
    match = _SUM.match(rest)
    if match is None:
        return None
    if match["percent"] is None and _COUNT.match(rest, match.end()):
        return None
    amount, last = Decimal(0), None
    for digits, scale in _PART.findall(match["parts"]):
        size = _SCALES.get(scale, 1)
        if last is not None and size >= last:
            return None
        amount, last = amount + Decimal(digits) * size, size
    percent = match["percent"] is not None
    tail = rest[match.end() :]
    if percent:
        tail = _OF_IT.sub("", tail, count=1)
    if (more := _NEXT.search(tail)) is not None:
        if conditional or _RATE.search(more[0]):
            return None
        tail = tail[: more.start()]
    if _TAIL.sub("", tail).strip():
        return None
    said = f"{match['before'] or ''}{match['after'] or ''}"
    if percent:
        return None if said else _Said(amount, None, True)
    foreign = "usd" in said or "$" in said or "dollar" in said
    if foreign and re.search("rs|inr|₹|rupee|/-", said):
        return None
    return _Said(amount, ("USDT" if foreign else "INR") if said else None, False)


def _money(amount: Decimal, currency: str) -> dict[str, str]:
    return {"amount": format(amount.normalize(), "f"), "currency": currency}


def read_sums(clauses: Sequence[str]) -> Sums:
    """Every statement about the money and the largest loss in these clauses."""
    found: dict[str, list[tuple[str, _Said | None]]] = {"capital": [], "max_loss": []}
    for clause in clauses:
        for name, lead in (("capital", _CAPITAL), ("max_loss", _LOSS)):
            for match in lead.finditer(clause):
                spend = match[0].startswith(("use", "invest", "spend"))
                found[name].append((clause, _read(clause[match.end() :], conditional=spend)))
        for match in _START.finditer(clause):
            # "Start with the 20-day average" is not about money, so it is no failed sum.
            if (said := _read(clause[match.end() :])) and not said.percent:
                found["capital"].append((clause, said))

    sums = Sums()
    for name, statements in found.items():
        if not statements:
            continue
        said = statements[0][1]
        capital = sums.goal.get("capital")
        if (
            said is None
            or any(other != said for _, other in statements)
            or (said.percent and (name == "capital" or capital is None))
        ):
            sums.unread += [clause for clause, _ in statements if clause not in sums.unread]
            continue
        if said.percent:
            assert capital is not None
            sums.goal[name] = _money(Decimal(capital["amount"]) * said.amount / 100, capital["currency"])  # fmt: skip
            unsaid = "capital" in sums.unsaid
        else:
            sums.goal[name] = _money(said.amount, said.currency or "INR")
            unsaid = said.currency is None
        if unsaid:
            sums.unsaid.add(name)
        sums.read |= {clause for clause, _ in statements}
    for clause in clauses:
        # Money is spoken of, but not in a way this module knows. That is said too.
        if clause in sums.read or clause in sums.unread or not re.search(r"\d", clause):
            continue
        if _MENTION.search(_SHARE_OF.sub("", clause)):
            sums.unread.append(clause)
    named = {v["currency"] for k, v in sums.goal.items() if k not in sums.unsaid}
    return in_currency(sums, named.pop()) if len(named) == 1 else sums


def in_currency(sums: Sums, currency: str) -> Sums:
    """The sums without a named currency, in the one that is named elsewhere."""
    for name in sums.unsaid:
        sums.goal[name] = {**sums.goal[name], "currency": currency}
    return sums


def form_currency(form: Mapping[str, Any]) -> str | None:
    """The currency a form states, when it states one."""
    stated = {v["currency"] for v in form.values() if isinstance(v, Mapping) and "currency" in v}
    return stated.pop() if len(stated) == 1 else None
