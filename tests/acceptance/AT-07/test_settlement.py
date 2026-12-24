"""AT-07, settlement: what is settled and what is still pending, against a calendar and sums
worked out by hand.

The simulated exchange trades on weekdays and settles shares on the next trading day, from
midnight in India (18:30 UTC the day before). Crypto settles with the trade. These are the
platform's own rules for simulated trading; no broker has confirmed them for real products.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

pytestmark = pytest.mark.at("AT-07")
D = Decimal

# December 2026: the 4th is a Friday, the 7th a Monday.
FRIDAY = datetime(2026, 12, 4, 5, 0, tzinfo=UTC)  # 10:30 in India
MONDAY_STARTS = datetime(2026, 12, 6, 18, 30, tzinfo=UTC)
MONDAY = datetime(2026, 12, 7, 5, 0, tzinfo=UTC)
TUESDAY_STARTS = datetime(2026, 12, 7, 18, 30, tzinfo=UTC)


@pytest.mark.scenario("AT-07.06")
@pytest.mark.req("V3-12.01")
def test_cash_and_holdings_settle_on_the_dates_and_amounts_of_the_hand_calculation(
    ledger_books: Callable[[datetime], Any],
) -> None:
    """Shares bought on a Friday settle when Monday starts in India and not a second earlier; shares sold on Monday settle on Tuesday; crypto settles with its trade. At each moment the settled and pending cash and quantities equal the sums worked out by hand and add up to the balance."""
    books = ledger_books(FRIDAY)
    books.trade("SIMBANK", "BUY", "10", "1500", fee="20")  # 15,000 + 20 to pay on Monday
    books.trade("BTCINR", "BUY", "0.001", "8000000", fee="8")  # 8,000 + 8 paid at once
    assert books.cash() == (D("991992"), D("-15020"), MONDAY_STARTS)
    assert books.holding("SIMBANK") == (D(0), D(10))
    assert books.holding("BTCINR") == (D("0.001"), D(0))

    books.now = MONDAY_STARTS - timedelta(seconds=1)
    assert books.cash() == (D("991992"), D("-15020"), MONDAY_STARTS)
    books.now = MONDAY_STARTS
    assert books.cash() == (D("976972"), D(0), None)
    assert books.holding("SIMBANK") == (D(10), D(0))

    books.now = MONDAY
    books.trade("SIMBANK", "SELL", "4", "1520", fee="5")  # 6,080 - 5 to receive on Tuesday
    assert books.cash() == (D("976972"), D("6075"), TUESDAY_STARTS)
    assert books.holding("SIMBANK") == (D(10), D(-4))
    assert books.settlements() == [
        ("2026-12-04", "2026-12-04", "-8008.00", "SETTLED"),
        ("2026-12-04", "2026-12-07", "-15020.00", "SETTLED"),
        ("2026-12-07", "2026-12-08", "6075.00", "PENDING"),
    ]
    books.now = TUESDAY_STARTS
    assert books.cash() == (D("983047"), D(0), None)
    assert books.holding("SIMBANK") == (D(6), D(0))
    assert {status for *_, status in books.settlements()} == {"SETTLED"}
