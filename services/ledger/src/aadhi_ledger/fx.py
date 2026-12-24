"""Converting another currency into an account's base currency (V3-12.04).

The stated formulas:

- Realized P&L: each closure's profit or loss, in the trade's currency, times the rate in
  force when the closing trade executed.
- Fees: each trade's fees times the rate in force when that trade executed.
- Unrealized P&L, market value, cost of open positions and cash: the amount in its own
  currency times the newest rate.

The rate in force at a time is the recorded rate with the latest ``as_of`` not after that
time; of two with the same ``as_of`` the one recorded later. Products are exact: nothing is
rounded. Without a rate nothing is converted. The gain or loss from holding a balance in
another currency while the rate moves is not part of realized or unrealized P&L; it shows
only in equity.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

from aadhi_contracts import models

from aadhi_ledger import book

__all__ = ["STALE_AFTER", "Rates", "converted"]

STALE_AFTER: Final = timedelta(days=4)
"""A rate older than this is still used, and marked stale. Four days covers a long weekend."""
_ZERO: Final = Decimal(0)


class Rates:
    """The rates recorded for one account, into its base currency."""

    def __init__(self, records: Sequence[models.FxRate], base: str) -> None:
        self.base = base
        self._by_currency: dict[str, list[models.FxRate]] = {}
        for record in sorted(records, key=lambda r: (r.as_of, r.recorded_at, r.fx_rate_id)):
            if record.to_currency == base:
                self._by_currency.setdefault(record.from_currency, []).append(record)

    def at(self, currency: str, moment: datetime) -> models.FxRate | None:
        """The rate in force at ``moment``; None when none was recorded by then."""
        found = None
        for record in self._by_currency.get(currency, ()):
            if record.as_of > moment:
                break
            found = record
        return found


def converted(
    replay: book.Replay, trades: Sequence[book.Trade], currency: str, rates: Rates
) -> tuple[Decimal, Decimal] | None:
    """Realized P&L and fees of one instrument in the base currency, each part at the rate
    in force when it arose. None when any part has no rate: a total with a hole in it is
    not a total."""
    realized = fees = _ZERO
    with book.exact():
        for closure in replay.closures:
            rate = rates.at(currency, closure.closed_at)
            if rate is None:
                return None
            realized += closure.pnl * rate.rate
        for trade in book.effective_trades(trades):
            paid = sum((amount for _, amount in trade.fees), _ZERO)
            if paid == 0:
                continue
            rate = rates.at(currency, trade.executed_at)
            if rate is None:
                return None
            fees += paid * rate.rate
    return realized, fees
