"""Price history across a split or bonus issue (Version 3.0 section 7, scenario AT-03.04).

A two-for-one split halves the price overnight although nothing was lost. Two views of the
same history exist, and the caller chooses:

- **raw** (the default): prices as they traded on the day. This is what was always served
  and it is never rewritten, so earlier backtest results stay reproducible.
- **split-adjusted**: every candle before an ex-date that has been reached is restated in
  the shares that trade today. An action whose ex-date is still ahead is not applied. Its
  prices are divided by the share factor of the actions after it and its volume is
  multiplied by it, so the series has no jump that is only a change of unit.

The factor is the exact fraction on the corporate action record
(``factor_numerator / factor_denominator``), the same one the ledger applies to the shares
held, so a holding is worth the same in either view: shares before times raw price equals
shares after times adjusted price. Dividends are not applied. Nothing here is stored.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_EVEN, Decimal
from fractions import Fraction

from aadhi_contracts import models
from aadhi_sdk.canonical import sha256_hex

from aadhi_data.calendars import get_calendar

__all__ = ["ShareChanges", "share_changes"]

_PRICES = ("open", "high", "low", "close")


def _times(value: Decimal, ratio: Fraction, step: Decimal) -> Decimal:
    """``value * ratio`` exactly, then rounded half-even to a multiple of ``step``."""
    exact_num = value * ratio.numerator
    return (exact_num / ratio.denominator / step).quantize(
        Decimal(1), rounding=ROUND_HALF_EVEN
    ) * step


def _finer(step: Decimal) -> Decimal:
    """Two more decimal places than ``step`` has: 0.05 gives 0.0001, 1 gives 0.01."""
    exponent = step.normalize().as_tuple().exponent
    assert isinstance(exponent, int)
    return Decimal(1).scaleb(min(exponent, 0) - 2)


@dataclass(frozen=True, slots=True)
class ShareChanges:
    """The splits and bonus issues of one instrument, oldest first."""

    instrument: models.Instrument
    actions: tuple[models.CorporateAction, ...]

    def __bool__(self) -> bool:
        return bool(self.actions)

    def factor_after(self, day: date) -> Fraction:
        """How many of today's shares one share held on ``day`` has become: the product of
        the factors of every action with an ex-date after ``day``."""
        factor = Fraction(1)
        for action in self.actions:
            if action.ex_date > day:
                factor *= Fraction(action.factor_numerator, action.factor_denominator)
        return factor

    def _day(self, candle: models.Candle) -> date:
        return get_calendar(self.instrument.calendar or "24x7").local_date(candle.start)

    def _restate(
        self, candle: models.Candle, price_ratio: Fraction, price_step: Decimal, size_step: Decimal
    ) -> models.Candle:
        if price_ratio == 1:
            return candle
        changed = {name: _times(getattr(candle, name), price_ratio, price_step) for name in _PRICES}
        changed["volume"] = _times(candle.volume, 1 / price_ratio, size_step)
        return candle.model_copy(update=changed)

    def adjusted(self, candles: Iterable[models.Candle]) -> list[models.Candle]:
        """Raw candles restated in today's shares. Prices keep two more decimal places than
        the tick, because a restated price need not be a price anyone could have traded."""
        price_step = _finer(self.instrument.tick_size)
        size_step = _finer(self.instrument.lot_size)
        return [
            self._restate(c, 1 / self.factor_after(self._day(c)), price_step, size_step)
            for c in candles
        ]

    def as_traded(self, candles: Iterable[models.Candle]) -> list[models.Candle]:
        """The reverse, for the simulated market: a series generated in today's shares,
        restated as it would have traded before each ex-date, on the tick and in lots."""
        return [
            self._restate(
                c, self.factor_after(self._day(c)), self.instrument.tick_size, self.instrument.lot_size
            )
            for c in candles
        ]  # fmt: skip

    def quote_as_traded(self, quote: models.Quote) -> models.Quote:
        """A generated quote as it trades on its own day. Unchanged once every ex-date on
        the schedule has passed."""
        calendar = get_calendar(self.instrument.calendar or "24x7")
        factor = self.factor_after(calendar.local_date(quote.as_of))
        if factor == 1:
            return quote
        tick, lot = self.instrument.tick_size, self.instrument.lot_size
        changed: dict[str, Decimal] = {}
        for name in ("bid", "ask", "last"):
            if (price := getattr(quote, name)) is not None:
                changed[name] = _times(price, factor, tick)
        for name in ("bid_size", "ask_size", "volume"):
            if (size := getattr(quote, name)) is not None:
                changed[name] = _times(size, 1 / factor, lot)
        return quote.model_copy(update=changed)

    def record(self) -> models.PriceAdjustment:
        """Which actions an adjusted answer was built on. The hash changes when an action
        is added, removed or corrected, so a stored result can tell that its basis moved."""
        basis = [
            {
                "corporate_action_id": a.corporate_action_id,
                "ex_date": a.ex_date.isoformat(),
                "factor_numerator": a.factor_numerator,
                "factor_denominator": a.factor_denominator,
            }
            for a in self.actions
        ]
        return models.PriceAdjustment(
            corporate_action_ids=[a.corporate_action_id for a in self.actions],
            hash=sha256_hex(basis),
        )


def share_changes(
    instrument: models.Instrument, actions: Sequence[models.CorporateAction]
) -> ShareChanges:
    kept = [
        a
        for a in actions
        if a.instrument_id == instrument.instrument_id
        and (a.factor_numerator, a.factor_denominator) != (1, 1)
    ]
    kept.sort(key=lambda a: (a.ex_date, a.corporate_action_id))
    return ShareChanges(instrument, tuple(kept))
