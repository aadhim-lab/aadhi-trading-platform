"""What may be traded with each kind of market, and why not (ADR 0033).

One table for the whole platform: the risk engine refuses by it and the control service
publishes it, so what people are told is what is enforced. Anything not in it is refused.

Two kinds of answer must not be confused. Whether the simulator models a market correctly is
an engineering fact, decided here. Whether an order, or a simulated order at real prices, may
lawfully be offered to a person in a country is a legal question, and nobody qualified has
answered it. So every row is marked ``UNCONFIRMED``, real money is refused everywhere, and
``needs`` lists what somebody must confirm first. It is a list of open questions, not advice.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from aadhi_contracts import models

from aadhi_sdk.safety import LIVE_TRADING_ENABLED, is_simulated

__all__ = ["ORDER_MODES", "VERSION", "Rule", "has_real_prices", "matrix", "rule"]

VERSION: Final = 3
"""Goes up with every change of the table."""

A = models.AssetClass
M = models.ExecutionMode
P = models.PriceKind

ORDER_MODES: Final = tuple(mode for mode in M if mode is not M.RESEARCH)

_CONTRACTS: Final = frozenset({A.FUTURE, A.OPTION})
"""Modelled for the generated index only: margin, expiry and cash settlement (ADR 0078)."""

_MODELLED: Final = frozenset({A.EQUITY, A.ETF, A.CRYPTO_SPOT}) | _CONTRACTS
"""What the simulated venue, risk and the ledger model correctly."""

_NOT_MODELLED: Final = {
    A.COMMODITY: "Contract terms and delivery are not simulated.",
    A.FOREX: "Swaps and rollover are not simulated.",
    A.CRYPTO_DERIVATIVE: "Funding, margin and liquidation are not simulated.",
    A.BOND: "Accrued interest and settlement are not simulated.",
    A.FUND: "Subscription and redemption windows are not simulated.",
}

_REAL_PRICES_WAIT: Final = dict.fromkeys(
    (A.EQUITY, A.ETF, *sorted(_CONTRACTS)),
    "The regulator in India has warned against simulated trading at the real prices of "
    "listed companies. Closed until a lawyer has confirmed it.",
)
"""SEBI press release of 4 November 2024; sources in ADR 0033."""

_BEFORE_PUBLIC: Final = "A lawyer's confirmation before the simulation is offered to the public."
_BEFORE_REAL_MONEY: Final = (
    "Broker or exchange approval for this platform.",
    "A lawyer's confirmation for the country of the workspace and of the person.",
    "An independent review of the risk controls and of security.",
)
_ALSO: Final = {
    A.FUTURE: "Approval to offer derivatives.",
    A.OPTION: "Approval to offer options.",
    A.COMMODITY: "Approval for each venue and contract.",
    A.FOREX: "Confirmation of the authorised routes in each country.",
    A.CRYPTO_SPOT: "Confirmation that the venue may serve the person's country.",
    A.CRYPTO_DERIVATIVE: "Specific approval for crypto derivatives in each country.",
    A.FUND: "An agreement with a distribution partner.",
}


@dataclass(frozen=True, slots=True)
class Rule:
    asset_class: models.AssetClass
    mode: models.ExecutionMode
    prices: models.PriceKind
    allowed: bool
    reason_code: str | None
    """Why it is refused. None when it is allowed."""
    explanation: str
    needs: tuple[str, ...]
    legal_review: models.LegalReview = models.LegalReview.UNCONFIRMED


def has_real_prices(source: models.DataSource) -> bool:
    """Only the platform's own generated market is not real."""
    return source is not models.DataSource.SYNTHETIC


def rule(
    asset_class: models.AssetClass, mode: models.ExecutionMode, prices: models.PriceKind
) -> Rule:
    """The one answer for a kind of market, a mode and a kind of price."""

    def no(code: str, why: str, *needs: str) -> Rule:
        return Rule(asset_class, mode, prices, False, code, why, needs)

    if not is_simulated(mode):
        if LIVE_TRADING_ENABLED:  # pragma: no cover - unreachable while the lock holds
            raise AssertionError("live trading must not be enabled in this build")
        extra = (_ALSO[asset_class],) if asset_class in _ALSO else ()
        why = "Orders with real money are not possible on this platform."
        return no("LIVE_TRADING_DISABLED", why, *_BEFORE_REAL_MONEY, *extra)
    if asset_class not in _MODELLED:
        why = _NOT_MODELLED.get(asset_class, "This kind of market is not supported.")
        return no("UNSUPPORTED_OPERATION", why, _BEFORE_PUBLIC)
    if prices is P.REAL and asset_class in _REAL_PRICES_WAIT:
        why = _REAL_PRICES_WAIT[asset_class]
        return no("NOT_CONFIRMED", why, _BEFORE_PUBLIC, "The right to show the exchange's prices.")
    if prices is P.REAL:
        why = "Simulated orders at real prices, for our own testers only."
    elif asset_class in _CONTRACTS:
        why = (
            "Simulated orders at generated prices, of a person or a bot. Only positions whose "
            "largest loss is known: no short futures, and no option sold without a bought one."
        )
    else:
        why = "Simulated orders at generated prices."
    return Rule(asset_class, mode, prices, True, None, why, (_BEFORE_PUBLIC,))


def matrix() -> tuple[Rule, ...]:
    """Every kind of market, order mode and kind of price. Real money has real prices."""
    return tuple(
        rule(asset_class, mode, prices)
        for asset_class in A
        for mode in ORDER_MODES
        for prices in P
        if is_simulated(mode) or prices is P.REAL
    )
