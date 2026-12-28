"""Versioned cost models.

A backtest names one model by its version. The model, with every number in it, is stored
with the result and hashed, so that the same result can be reproduced later even after the
defaults have moved on (AT-04). A published version is never edited: new rates mean a new
version.

Rates here are assumptions for research. They follow published charge lists where one is
named, as checked on the date given, and the spread and slippage figures are deliberately
on the cautious side. The TCA service (WP-08) replaces the assumptions with measured costs
once there are reconciled fills to measure.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from aadhi_contracts import models
from aadhi_sdk.canonical import sha256_hex
from aadhi_sdk.money import Rounding, currency_exponent, quantize_to_step

__all__ = ["ANY_CURRENCY", "COST_MODELS", "Component", "CostModel", "get_cost_model"]

Bucket = Literal["BROKERAGE", "EXCHANGE_FEES", "TAXES", "STAMP_DUTY", "REGULATORY_FEES"]
ANY_CURRENCY: Final = "ANY"
_FEE_BUCKETS: Final = ("BROKERAGE", "EXCHANGE_FEES", "REGULATORY_FEES")
_HUNDRED = Decimal(100)
A = models.AssetClass


@dataclass(frozen=True, slots=True)
class Component:
    """One explicit charge. ``rate_pct`` is a percentage of the traded value."""

    name: str
    bucket: Bucket
    applies_to: Literal["BUY", "SELL", "BOTH"] = "BOTH"
    rate_pct: Decimal | None = None
    cap_per_order: Decimal | None = None
    flat_per_order: Decimal | None = None
    on_fees_only: bool = False
    """A tax on the brokerage, exchange and regulatory fees of the order, not on its value."""


@dataclass(frozen=True, slots=True)
class CostModel:
    version: str
    title: str
    currency: str
    asset_classes: tuple[models.AssetClass, ...]
    components: tuple[Component, ...]
    half_spread_pct: Decimal
    """Half the bid-ask spread: what a market order loses against the mid price."""
    slippage_pct: Decimal
    """Price movement against the order between decision and fill."""
    impact_pct: Decimal
    """Extra slippage for an order as large as the whole bar's volume; scaled by the share taken."""
    participation_cap_pct: Decimal
    """Largest share of a bar's volume one order may take. The rest is not filled."""
    assumptions: tuple[str, ...]
    source_note: str = ""
    checked_on: str = ""
    settlement_tax_pct: Decimal = Decimal(0)
    """On the value a bought future or option is settled at when it reaches its end."""

    def settlement_tax(self, notional: Decimal, currency: str) -> Decimal:
        step = Decimal(1).scaleb(-currency_exponent(currency))
        return quantize_to_step(notional * self.settlement_tax_pct / _HUNDRED, step, Rounding.UP)

    def explicit(self, side: str, notional: Decimal, currency: str) -> dict[str, Decimal]:
        """Fees and taxes of one fill by bucket, each rounded up to the smallest money unit."""
        step = Decimal(1).scaleb(-currency_exponent(currency))
        out: dict[str, Decimal] = {}

        def add(bucket: str, amount: Decimal) -> None:
            if amount > 0:
                rounded = quantize_to_step(amount, step, Rounding.UP)
                out[bucket] = out.get(bucket, Decimal(0)) + rounded

        applicable = [c for c in self.components if c.applies_to in ("BOTH", side)]
        for component in (c for c in applicable if not c.on_fees_only):
            amount = Decimal(0)
            if component.rate_pct is not None:
                amount = notional * component.rate_pct / _HUNDRED
                if component.cap_per_order is not None:
                    amount = min(amount, component.cap_per_order)
            if component.flat_per_order is not None:
                amount += component.flat_per_order
            add(component.bucket, amount)
        fees = sum((out.get(bucket, Decimal(0)) for bucket in _FEE_BUCKETS), Decimal(0))
        for component in (c for c in applicable if c.on_fees_only):
            assert component.rate_pct is not None
            add(component.bucket, fees * component.rate_pct / _HUNDRED)
        return out

    def scaled(self, factor: Decimal) -> CostModel:
        """The same model with every cost multiplied, for the cost stress test."""

        def scale(value: Decimal | None) -> Decimal | None:
            return value * factor if value is not None else None

        components = tuple(
            c if c.on_fees_only else dataclasses.replace(
                c, rate_pct=scale(c.rate_pct), cap_per_order=scale(c.cap_per_order),
                flat_per_order=scale(c.flat_per_order),
            )
            for c in self.components
        )  # fmt: skip
        return dataclasses.replace(
            self,
            version=f"{self.version}*{factor}",
            components=components,
            half_spread_pct=self.half_spread_pct * factor,
            slippage_pct=self.slippage_pct * factor,
            impact_pct=self.impact_pct * factor,
            settlement_tax_pct=self.settlement_tax_pct * factor,
        )

    def accepts(self, asset_class: models.AssetClass, currency: str) -> bool:
        return asset_class in self.asset_classes and self.currency in (ANY_CURRENCY, currency)

    def to_contract(self) -> models.CostModel:
        components = [
            models.CostComponent(
                name=c.name, bucket=c.bucket, applies_to=c.applies_to, rate_pct=c.rate_pct,
                cap_per_order=c.cap_per_order, flat_per_order=c.flat_per_order,
                on_fees_only=c.on_fees_only,
            )
            for c in self.components
        ]  # fmt: skip
        components.append(
            models.CostComponent(name="Half the bid-ask spread on market and stop orders",
                                 bucket="SPREAD", applies_to="BOTH", rate_pct=self.half_spread_pct)
        )  # fmt: skip
        components.append(
            models.CostComponent(name="Slippage between decision and fill",
                                 bucket="SLIPPAGE", applies_to="BOTH", rate_pct=self.slippage_pct)
        )  # fmt: skip
        body = models.CostModel(
            version=self.version,
            title=self.title,
            currency=self.currency,
            asset_classes=list(self.asset_classes),
            components=components,
            assumptions=[
                *self.assumptions,
                *(
                    [
                        f"A contract held to its end is charged {self.settlement_tax_pct}% of what it is settled at."
                    ]
                    if self.settlement_tax_pct
                    else []
                ),
                f"An order takes at most {self.participation_cap_pct}% of a bar's volume; the rest is not filled.",
                f"Slippage grows by {self.impact_pct}% of price for an order the size of the whole bar's volume, in proportion to the share taken.",
                "Limit orders fill at their price only when the market trades through it, and pay fees but no spread.",
                "Every fee is rounded up to the smallest unit of the currency.",
            ],
            source_note=self.source_note,
            checked_on=self.checked_on,
            model_hash="0" * 64,
        )
        body.model_hash = sha256_hex({k: v for k, v in body.to_wire().items() if k != "model_hash"})
        return body


def _d(text: str) -> Decimal:
    return Decimal(text)


_MODELS: Final = (
    CostModel(
        version="in-equity-delivery-v1",
        title="Indian equity, delivery",
        currency="INR",
        asset_classes=(A.EQUITY, A.ETF),
        components=(
            Component("Securities transaction tax", "TAXES", "BOTH", _d("0.1")),
            Component("Exchange transaction charge", "EXCHANGE_FEES", "BOTH", _d("0.00307")),
            Component("Regulator turnover fee", "REGULATORY_FEES", "BOTH", _d("0.0001")),
            Component("Stamp duty", "STAMP_DUTY", "BUY", _d("0.015")),
            Component(
                "Depository charge per sale", "BROKERAGE", "SELL", flat_per_order=_d("13.00")
            ),
            Component("GST on fees", "TAXES", "BOTH", _d("18"), on_fees_only=True),
        ),
        half_spread_pct=_d("0.02"),
        slippage_pct=_d("0.03"),
        impact_pct=_d("1"),
        participation_cap_pct=_d("10"),
        assumptions=(
            "Zero brokerage on delivery trades, as discount brokers charge.",
            "The depository charge is taken on every sale, although it is charged once per stock per day.",
            "Exchange-traded funds are charged the full equity transaction tax, which overstates their cost.",
            "Positions are held overnight. Same-day trades have different taxes and are not modelled.",
            "Capital gains tax is not included.",
        ),
        source_note="Zerodha published charge list for equity delivery on NSE.",
        checked_on="2026-12-22",
    ),
    CostModel(
        version="in-crypto-spot-v1",
        title="Crypto spot in rupees on an Indian exchange",
        currency="INR",
        asset_classes=(A.CRYPTO_SPOT,),
        components=(
            Component("Trading fee", "BROKERAGE", "BOTH", _d("0.5")),
            Component("GST on fees", "TAXES", "BOTH", _d("18"), on_fees_only=True),
            Component("Tax deducted at source on sale", "TAXES", "SELL", _d("1")),
        ),
        half_spread_pct=_d("0.05"),
        slippage_pct=_d("0.05"),
        impact_pct=_d("1"),
        participation_cap_pct=_d("10"),
        assumptions=(
            "The lowest volume tier: the same fee for maker and taker orders.",
            "The 1% tax deducted on every sale is counted in full as a cost. It can be set against tax due, so this overstates the cost for a taxpayer who claims it.",
            "The 30% tax on gains from virtual digital assets is not included.",
        ),
        source_note="CoinDCX published spot fee table for rupee markets, regular tier.",
        checked_on="2026-12-05",
    ),
    CostModel(
        version="sim-conservative-v1",
        title="Generic cautious costs for simulated markets",
        currency=ANY_CURRENCY,
        asset_classes=(A.EQUITY, A.ETF, A.CRYPTO_SPOT, A.COMMODITY, A.FOREX, A.BOND, A.FUND),
        components=(Component("Trading fee", "BROKERAGE", "BOTH", _d("0.1")),),
        half_spread_pct=_d("0.05"),
        slippage_pct=_d("0.05"),
        impact_pct=_d("1"),
        participation_cap_pct=_d("10"),
        assumptions=(
            "Not the charge list of any venue. For synthetic instruments and first looks only.",
            "Taxes are not included.",
        ),
    ),
)

_CONTRACT_NOTES: Final = (
    "The simulated exchange is fictional. Its charges are placeholders with the shape of what one Indian broker publishes for index futures and options.",
    "Contract prices are worked out from the underlying by a formula with one fixed volatility and one fixed interest rate, both assumed. They are not market prices, also when the underlying's candles are real.",
    "This tests when the rules buy and sell. It says nothing about whether an option was cheap or dear, because volatility never moves here.",
    "The result to beat is buying and holding the underlying with the same money, at the costs of sim-conservative-v1.",
)
_CONTRACT_SOURCE: Final = (
    "The platform's own schedule sim-contracts@2026-12-24, which is marked as assumed."
)
_MODELS_FOR_CONTRACTS: Final = (
    CostModel(
        version="sim-futures-v1",
        title="Simulated index futures",
        currency="INR",
        asset_classes=(A.FUTURE,),
        components=(
            Component("Brokerage", "BROKERAGE", "BOTH", _d("0.03"), cap_per_order=_d("20")),
            Component("Exchange transaction charge", "EXCHANGE_FEES", "BOTH", _d("0.00183")),
            Component("Regulator turnover fee", "REGULATORY_FEES", "BOTH", _d("0.0001")),
            Component("Securities transaction tax", "TAXES", "SELL", _d("0.05")),
            Component("Stamp duty", "STAMP_DUTY", "BUY", _d("0.002")),
            Component("GST on fees", "TAXES", "BOTH", _d("18"), on_fees_only=True),
        ),
        half_spread_pct=_d("0.05"),
        slippage_pct=_d("0.05"),
        impact_pct=_d("1"),
        participation_cap_pct=_d("10"),
        settlement_tax_pct=_d("0.05"),
        assumptions=(
            "A future is bought with its full value set aside, so nothing is borrowed.",
            *_CONTRACT_NOTES,
        ),
        source_note=_CONTRACT_SOURCE,
        checked_on="2026-12-24",
    ),
    CostModel(
        version="sim-options-v1",
        title="Simulated index options, bought only",
        currency="INR",
        asset_classes=(A.OPTION,),
        components=(
            Component("Brokerage", "BROKERAGE", "BOTH", flat_per_order=_d("20")),
            Component("Exchange transaction charge", "EXCHANGE_FEES", "BOTH", _d("0.03553")),
            Component("Regulator turnover fee", "REGULATORY_FEES", "BOTH", _d("0.0001")),
            Component("Securities transaction tax", "TAXES", "SELL", _d("0.15")),
            Component("Stamp duty", "STAMP_DUTY", "BUY", _d("0.003")),
            Component("GST on fees", "TAXES", "BOTH", _d("18"), on_fees_only=True),
        ),
        half_spread_pct=_d("0.5"),
        slippage_pct=_d("0.5"),
        impact_pct=_d("5"),
        participation_cap_pct=_d("10"),
        settlement_tax_pct=_d("0.15"),
        assumptions=(
            "A bought option can end worthless. All that was paid for it is then lost.",
            *_CONTRACT_NOTES,
        ),
        source_note=_CONTRACT_SOURCE,
        checked_on="2026-12-24",
    ),
)

COST_MODELS: Final[dict[str, CostModel]] = {
    model.version: model for model in (*_MODELS, *_MODELS_FOR_CONTRACTS)
}


def get_cost_model(version: str) -> CostModel | None:
    return COST_MODELS.get(version)
