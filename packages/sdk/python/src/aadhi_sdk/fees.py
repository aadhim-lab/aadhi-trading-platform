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

__all__ = ["COMPONENTS", "SCHEDULES", "ZERODHA_EQUITY", "EquitySchedule", "schedule_for"]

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

SCHEDULES: Final = {ZERODHA_EQUITY.version: ZERODHA_EQUITY}
"""Every schedule version ever used. A version is never changed or removed."""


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
