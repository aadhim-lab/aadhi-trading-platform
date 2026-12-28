"""Fee schedules: published rates used to estimate charges a source does not carry.

The one place services read venue fees from. Cost analysis estimates the charges on
imported trades with them and VORO the cost of a candidate, so both show the same rates
under the same version.

A Zerodha tradebook lists trades and no charges. The contract note is the authority for
what was actually charged; until contract notes can be imported, the charges are estimated
from the broker's published rates and labelled as an estimate everywhere they appear.

Every schedule says where its rates come from:

- ``SOURCED``: taken from the named public page on the named date.
- ``ASSUMED``: placeholders.

Neither has been confirmed by the account owner. A schedule version is never changed; new
rates are a new version. One version is applied to trades of any date, so charges on older
trades are estimated at today's rates, which is said with every estimate.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final

from aadhi_sdk.money import Rounding, quantize_to_step

__all__ = [
    "COMPONENTS",
    "CONTRACT_SCHEDULES",
    "SCHEDULES",
    "SIM_CONTRACTS",
    "ZERODHA_EQUITY",
    "ContractSchedule",
    "EquitySchedule",
    "schedule_for",
]

D = Decimal
_PAISA: Final = D("0.01")
COMPONENTS: Final = ("brokerage", "exchange_fees", "taxes", "stamp_duty", "regulatory_fees", "depository")  # fmt: skip


def _round(amount: Decimal) -> Decimal:
    return quantize_to_step(amount, _PAISA, Rounding.HALF_UP)


@dataclass(frozen=True, slots=True)
class EquitySchedule:
    """Charges on Indian cash-equity trades through one broker. Rates are fractions of
    turnover (0.001 is 0.1%)."""

    version: str
    basis: str
    source_url: str | None
    retrieved_on: date | None
    description: str
    currency: str
    venues: dict[str, Decimal]
    """Exchange transaction charge by exchange."""
    intraday_brokerage_rate: Decimal
    intraday_brokerage_cap: Decimal
    """Per executed order."""
    delivery_brokerage_rate: Decimal
    stt_delivery_rate: Decimal
    """Securities transaction tax on delivery, charged on the buy and on the sell."""
    stt_intraday_sell_rate: Decimal
    sebi_rate: Decimal
    stamp_delivery_buy_rate: Decimal
    stamp_intraday_buy_rate: Decimal
    gst_rate: Decimal
    """On brokerage, exchange transaction charges, SEBI charges and the depository charge."""
    depository_charge: Decimal
    """Per security per day on a delivery sale, before GST."""

    def estimate(
        self, *, side: str, venue: str, delivery_turnover: Decimal, intraday_turnover: Decimal,
        depository_sale: bool,
    ) -> dict[str, Decimal]:  # fmt: skip
        """Each charge, rounded half-up to the paisa. ``taxes`` is STT plus GST.

        A contract note rounds STT and stamp duty on the day's total, so a single order's
        estimate can differ from its share of the note by a rupee or so.
        """
        turnover = delivery_turnover + intraday_turnover
        brokerage = min(
            intraday_turnover * self.intraday_brokerage_rate, self.intraday_brokerage_cap
        )
        brokerage += delivery_turnover * self.delivery_brokerage_rate
        exchange = turnover * self.venues[venue]
        sebi = turnover * self.sebi_rate
        depository = self.depository_charge if depository_sale and side == "SELL" else D(0)
        stt = delivery_turnover * self.stt_delivery_rate
        stamp = D(0)
        if side == "SELL":
            stt += intraday_turnover * self.stt_intraday_sell_rate
        else:
            stamp = (
                delivery_turnover * self.stamp_delivery_buy_rate
                + intraday_turnover * self.stamp_intraday_buy_rate
            )
        gst = (brokerage + exchange + sebi + depository) * self.gst_rate
        return {
            "brokerage": _round(brokerage),
            "exchange_fees": _round(exchange),
            "taxes": _round(stt + gst),
            "stamp_duty": _round(stamp),
            "regulatory_fees": _round(sebi),
            "depository": _round(depository),
        }


ZERODHA_EQUITY: Final = EquitySchedule(
    version="zerodha-equity@2026-12-23",
    basis="SOURCED",
    source_url="https://zerodha.com/charges",
    retrieved_on=date(2026, 12, 23),
    description=(
        "Zerodha's published equity delivery and intraday charges, read from its charges page "
        "on 23 December 2026 and applied to trades of any date. Not confirmed by the account "
        "owner. An estimate: the contract note is the authority."
    ),
    currency="INR",
    venues={"NSE": D("0.0000307"), "BSE": D("0.0000375")},
    intraday_brokerage_rate=D("0.0003"),
    intraday_brokerage_cap=D("20"),
    delivery_brokerage_rate=D("0"),
    stt_delivery_rate=D("0.001"),
    stt_intraday_sell_rate=D("0.00025"),
    sebi_rate=D("0.000001"),
    stamp_delivery_buy_rate=D("0.00015"),
    stamp_intraday_buy_rate=D("0.00003"),
    gst_rate=D("0.18"),
    depository_charge=D("13.00"),
)


@dataclass(frozen=True, slots=True)
class ContractSchedule:
    """Charges on futures and options. Rates are fractions (0.0005 is 0.05%) of the traded
    value: quantity x price x contract multiplier, which for an option is its premium."""

    version: str
    basis: str
    source_url: str | None
    retrieved_on: date | None
    description: str
    currency: str
    future_brokerage_rate: Decimal
    future_brokerage_cap: Decimal
    """Per order, however many fills it takes."""
    option_brokerage: Decimal
    """Flat, per order."""
    exchange_rates: dict[str, Decimal]
    """Exchange transaction charge by asset class."""
    stt_sell_rates: dict[str, Decimal]
    """Securities transaction tax on a sale, by asset class."""
    stt_settlement_rates: dict[str, Decimal]
    """Securities transaction tax when a bought contract is held to its end and pays
    something: on the value it is settled at, by asset class."""
    stamp_buy_rates: dict[str, Decimal]
    sebi_rate: Decimal
    gst_rate: Decimal
    """On brokerage, exchange transaction charges and SEBI charges."""

    def brokerage(self, asset_class: str, order_value: Decimal) -> Decimal:
        """Brokerage of a whole order with this much traded so far, not rounded. An order
        that fills in parts is charged the difference each time, so it never pays more
        than one order's brokerage."""
        if order_value <= 0:
            return D(0)
        if asset_class == "OPTION":
            return self.option_brokerage
        return min(order_value * self.future_brokerage_rate, self.future_brokerage_cap)

    def estimate(
        self, *, asset_class: str, side: str, value: Decimal, brokerage: Decimal
    ) -> dict[str, Decimal]:
        """Each charge on one fill of ``value``, rounded half-up to the paisa. ``brokerage``
        is this fill's share of the order's brokerage. ``taxes`` is STT plus GST."""
        exchange = value * self.exchange_rates[asset_class]
        sebi = value * self.sebi_rate
        stt = value * self.stt_sell_rates[asset_class] if side == "SELL" else D(0)
        stamp = value * self.stamp_buy_rates[asset_class] if side == "BUY" else D(0)
        gst = (brokerage + exchange + sebi) * self.gst_rate
        return {
            "brokerage": _round(brokerage),
            "exchange_fees": _round(exchange),
            "taxes": _round(stt + gst),
            "stamp_duty": _round(stamp),
            "regulatory_fees": _round(sebi),
        }

    def settlement_rates(self, asset_class: str) -> tuple[tuple[str, Decimal, Decimal], ...]:
        """Charges when a contract ends, as (component, rate for a bought position, rate
        for a sold one) on the value it is settled at. Nothing is charged on a contract
        that ends worthless, because its value is then zero."""
        return (("taxes", self.stt_settlement_rates[asset_class], D(0)),)


SIM_CONTRACTS: Final = ContractSchedule(
    version="sim-contracts@2026-12-24",
    basis="ASSUMED",
    source_url="https://zerodha.com/charges",
    retrieved_on=date(2026, 12, 24),
    description=(
        "Charges on the simulated exchange's futures and options. The simulated exchange is "
        "fictional and has no charges of its own, so these are placeholders with the shape of "
        "the charges one Indian broker publishes for index futures and options, read from its "
        "charges page on 24 December 2026. They are not the charges of any real account. "
        "Brokerage on a contract that expires or is exercised is not charged here."
    ),
    currency="INR",
    future_brokerage_rate=D("0.0003"),
    future_brokerage_cap=D("20"),
    option_brokerage=D("20"),
    exchange_rates={"FUTURE": D("0.0000183"), "OPTION": D("0.0003553")},
    stt_sell_rates={"FUTURE": D("0.0005"), "OPTION": D("0.0015")},
    # A bought future that is held to its end is closed by the settlement, which is taken
    # here as a sale. A bought option that ends in the money pays on what it is worth.
    stt_settlement_rates={"FUTURE": D("0.0005"), "OPTION": D("0.0015")},
    stamp_buy_rates={"FUTURE": D("0.00002"), "OPTION": D("0.00003")},
    sebi_rate=D("0.000001"),
    gst_rate=D("0.18"),
)

SCHEDULES: Final = {ZERODHA_EQUITY.version: ZERODHA_EQUITY}
"""Every schedule version ever used. A version is never changed or removed."""
CONTRACT_SCHEDULES: Final = {SIM_CONTRACTS.version: SIM_CONTRACTS}
"""Every futures and options schedule version ever used. Never changed or removed."""


def schedule_for(
    *, imported: bool, venue: str, asset_class: str, currency: str
) -> EquitySchedule | None:
    """The schedule for an imported trade, or None when no published schedule covers it.

    Only Zerodha tradebooks can be imported today, so an imported NSE or BSE share or ETF
    trade is estimated at Zerodha's rates. Derivatives, other brokers and other markets have
    no schedule yet and get no estimate.
    """
    if (
        imported
        and asset_class in ("EQUITY", "ETF")
        and venue in ZERODHA_EQUITY.venues
        and currency == ZERODHA_EQUITY.currency
    ):
        return ZERODHA_EQUITY
    return None
