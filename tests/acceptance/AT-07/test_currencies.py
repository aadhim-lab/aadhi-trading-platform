"""AT-07, currencies: profit and loss made in another currency, stated in the account's own.

The rates are recorded by a person, as the platform has no licensed currency feed. Every
expected figure below is worked out by hand from the stated formulas.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

pytestmark = pytest.mark.at("AT-07")
D = Decimal
START = datetime(2026, 12, 4, 5, 0, tzinfo=UTC)
HOUR = timedelta(hours=1)
FIGURES = ("realized_pnl", "fees_paid", "unrealized_pnl", "net_pnl", "positions_value", "equity")


def figures(books: Any) -> dict[str, Decimal]:
    portfolio = books.read("portfolio")
    assert portfolio["valuation_complete"] is True, portfolio["absences"]
    assert {portfolio[f]["currency"] for f in FIGURES} == {"INR"}
    return {f: D(portfolio[f]["amount"]) for f in FIGURES}


@pytest.mark.scenario("AT-07.04")
@pytest.mark.req("V3-12.04")
def test_profit_in_two_currencies_matches_the_hand_calculation(
    ledger_books: Callable[[datetime], Any],
) -> None:
    """Bitcoin is bought and partly sold for USDT, at a loss and then at a profit, while the rate moves from 80 to 90 to 85.5, beside a purchase in rupees. Each closure and fee is converted at the rate of its own trade and what is still held at the newest rate, so two closures that cancel in USDT leave a profit in rupees."""
    books = ledger_books(START)
    books.rate("80")
    books.trade("BTCUSDT", "BUY", "0.3", "60000", fee="18", currency="USDT")
    books.now += HOUR
    books.trade("BTCUSDT", "SELL", "0.1", "58000", fee="5.8", currency="USDT")  # loses 200
    books.now += HOUR
    books.rate("90")
    books.trade("BTCUSDT", "SELL", "0.1", "62000", fee="6.2", currency="USDT")  # gains 200
    books.trade("BTCINR", "BUY", "0.01", "5000000", fee="50")
    books.now += HOUR
    books.rate("85.5")
    books.price("BTCUSDT", "61000", "USDT")
    books.price("BTCINR", "5100000", "INR")

    realized = D(-200) * 80 + D(200) * 90  # 2,000
    fees = D(18) * 80 + D("5.8") * 80 + D("6.2") * 90 + 50  # 2,512
    unrealized = D(100) * D("85.5") + 1000  # 9,550
    held = D(6100) * D("85.5") + 51000  # 572,550
    usdt = D(-18000) - 18 + 5800 - D("5.8") + 6200 - D("6.2")  # -6,030
    assert (realized, fees, unrealized, held, usdt) == (2000, 2512, 9550, 572550, -6030)
    assert figures(books) == {
        "realized_pnl": realized, "fees_paid": fees, "unrealized_pnl": unrealized,
        "net_pnl": realized - fees + unrealized, "positions_value": held,
        "equity": D(1000000) - 50050 + usdt * D("85.5") + held,
    }  # fmt: skip


@pytest.mark.scenario("AT-07.04")
@pytest.mark.req("V3-12.04")
def test_without_a_rate_no_converted_figure_is_made_up(
    ledger_books: Callable[[datetime], Any],
) -> None:
    """Before any rate is known, the profit in USDT is left out of the rupee totals, and the portfolio names the missing rate and says it is incomplete. A rate that starts after the trade does not fill the gap for the fee paid then."""
    books = ledger_books(START)
    books.trade("BTCUSDT", "BUY", "0.1", "60000", fee="6", currency="USDT")
    books.price("BTCUSDT", "61000", "USDT")
    for rated_too_late in (False, True):
        if rated_too_late:
            books.now += HOUR
            books.rate("85")
        portfolio = books.read("portfolio")
        assert portfolio["valuation_complete"] is False
        assert "fx:USDT" in {a["field"] for a in portfolio["absences"]}
        assert D(portfolio["fees_paid"]["amount"]) == 0
        assert D(portfolio["unrealized_pnl"]["amount"]) == 0
