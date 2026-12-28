"""The simulated venue.

Orders are matched against the quotes the platform already holds. Nothing leaves the
process: there is no network client here and no broker or exchange address.

How an order fills (schedule ``paper-v1``):

- A buy trades at the ask and a sell at the bid, so the spread is paid in the price.
- The quoted size is all that trades at the quoted price. A market order takes further
  slices, each one ``impact_bps`` worse than the last, up to ``max_slices``. What is still
  unfilled after that is cancelled, as on a real book with no more depth.
- A limit order takes the quoted size whenever the quote crosses its price, once per
  ``advance()``, so a large order fills in parts. The rest waits.
- A stop waits until the last price reaches the stop, then acts as a market order;
  a stop-limit then acts as a limit order.
- IOC cancels what did not trade at once. FOK trades in full at once or is rejected.
- A DAY order ends at the close of the session it was placed in, or of the next one when the
  market was closed. A market that never closes ends its day at midnight UTC. What had not
  traded by then is EXPIRED, before anything else is matched.
- A stale or missing quote never fills anything.

Futures and options (when the venue is given the instruments' terms):

- An order in a contract that has ended is rejected, and an order still open when its
  contract ends is expired by the next ``advance()``. Nothing fills so late that the fill
  would be timed at or after the end.
- If the terms of an instrument cannot be read, its orders are rejected: the venue does not
  guess whether something is a contract or when it ends.
- Charges follow ``aadhi_sdk.fees.SIM_CONTRACTS`` on quantity x price x contract
  multiplier. Brokerage is per order: an order that fills in parts pays it once.

The same orders against the same quotes always give the same fills and the same
execution identifiers, so a run can be replayed.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Literal

from aadhi_contracts import models
from aadhi_sdk import calendars
from aadhi_sdk import fees as fee_schedules
from aadhi_sdk.adapters import CapabilityManifest, ExecutionVenue
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Rounding, currency_exponent, quantize_to_step
from aadhi_sdk.safety import assert_simulated_mode

from . import ADAPTER, KIND, __version__

__all__ = [
    "CONTRACT_FEE_SCHEDULE",
    "FEE_SCHEDULE",
    "VENUE",
    "CalendarSource",
    "ContractTerms",
    "PaperConfig",
    "PaperVenue",
    "QuoteSource",
    "TermsSource",
    "estimate_contract_fees",
    "estimate_fees",
]

log = logging.getLogger("aadhi.paper")

VENUE = "PAPER"
FEE_SCHEDULE = "paper-v1"

CONTRACT_FEE_SCHEDULE = fee_schedules.SIM_CONTRACTS.version

QuoteSource = Callable[[str, str], Awaitable[models.Quote | None]]
"""``(tenant_id, instrument_id) -> latest quote``. Returns None when there is none."""

CalendarSource = Callable[[str, str], Awaitable[str | None]]
"""``(tenant_id, instrument_id) -> trading calendar ID``. None means the market never closes."""
_CONTRACTS = ("FUTURE", "OPTION")


@dataclass(frozen=True, slots=True)
class ContractTerms:
    """What the venue needs to know about an instrument, as the instrument list states it."""

    asset_class: str
    multiplier: Decimal = Decimal(1)
    expiry: datetime | None = None
    """When a future or option ends. None for anything else."""
    currency: str | None = None
    """The currency the instrument is quoted in. A contract needs it: its charges are set
    in one currency, and a contract quoted in another is not taken."""

    @property
    def contract(self) -> bool:
        return self.asset_class in _CONTRACTS


TermsSource = Callable[[str, str], Awaitable[ContractTerms | None]]
"""``(tenant_id, instrument_id) -> terms``. Returns None when the instrument is not known."""

_OPEN = {"ACKNOWLEDGED", "WORKING", "PARTIALLY_FILLED"}
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class PaperConfig:
    brokerage_bps: Decimal = Decimal("3")  # 0.03 % of traded value
    brokerage_cap: Decimal = Decimal("20")  # per fill, in the quote currency
    exchange_fee_bps: Decimal = Decimal("0.325")
    impact_bps: Decimal = Decimal("5")  # each further slice of a market order is this much worse
    max_slices: int = 5
    latency: timedelta = timedelta(milliseconds=120)


def estimate_fees(notional: Decimal, currency: str, config: PaperConfig | None = None) -> models.CostBreakdown:  # fmt: skip
    """Explicit charges on one fill of this traded value. Spread and impact are in the price."""
    cfg = config or PaperConfig()
    step = Decimal(1).scaleb(-currency_exponent(currency))
    brokerage = min(notional * cfg.brokerage_bps / Decimal(10000), cfg.brokerage_cap)
    brokerage = quantize_to_step(brokerage, step, Rounding.HALF_UP)
    exchange = quantize_to_step(notional * cfg.exchange_fee_bps / Decimal(10000), step, Rounding.HALF_UP)  # fmt: skip
    return models.CostBreakdown.model_validate(
        {
            "currency": currency,
            "brokerage": brokerage,
            "exchange_fees": exchange,
            "total": brokerage + exchange,
            "fee_schedule_version": FEE_SCHEDULE,
        }
    )


def estimate_contract_fees(
    asset_class: str,
    side: str,
    value: Decimal,
    currency: str,
    *,
    order_value_before: Decimal = _ZERO,
) -> models.CostBreakdown:
    """Explicit charges on one fill of a future or option worth ``value`` (quantity x price
    x contract multiplier), in an order of which ``order_value_before`` had traded already.
    Brokerage is the order's, so a later fill pays only what the order has not yet paid.
    The schedule is in one currency; a value in another has no charges here (ValueError)."""
    schedule = fee_schedules.SIM_CONTRACTS
    if currency != schedule.currency:
        raise ValueError(f"contract charges are set in {schedule.currency}, not {currency}")
    brokerage = schedule.brokerage(asset_class, order_value_before + value) - schedule.brokerage(
        asset_class, order_value_before
    )
    parts = schedule.estimate(asset_class=asset_class, side=side, value=value, brokerage=brokerage)
    return models.CostBreakdown.model_validate(
        {
            "currency": schedule.currency,
            **parts,
            "total": sum(parts.values(), _ZERO),
            "fee_schedule_version": schedule.version,
        }
    )


@dataclass(slots=True)
class _Book:
    """One order as the venue sees it."""

    order: models.Order
    tenant_id: str
    quantity: Decimal
    limit_price: Decimal | None
    stop_price: Decimal | None
    state: str = "ACKNOWLEDGED"
    triggered: bool = False
    filled: Decimal = _ZERO
    value: Decimal = _ZERO
    currency: str | None = None
    fills: list[models.Fill] = field(default_factory=list)
    reason: str | None = None
    day_ends: datetime | None = None
    """When a resting DAY order ends. Looked up once, when it is first needed."""
    terms: ContractTerms | None = None


class PaperVenue:
    """In-memory simulated venue. ``restore`` reloads open orders after a restart."""

    def __init__(
        self,
        quotes: QuoteSource,
        *,
        calendar_of: CalendarSource | None = None,
        config: PaperConfig | None = None,
        clock: Callable[[], datetime] | None = None,
        terms: TermsSource | None = None,
    ) -> None:
        self._quotes = quotes
        self._calendar_of = calendar_of
        self._terms = terms
        self._config = config or PaperConfig()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._books: dict[tuple[str, str], _Book] = {}
        self.fail_next_submit: Literal["before", "after"] | None = None
        """Test hook: time out the next submit before or after the venue has taken the order."""

    # Protocol ------------------------------------------------------------------------

    @property
    def manifest(self) -> CapabilityManifest:
        return CapabilityManifest(
            adapter=ADAPTER,
            version=__version__,
            venue=VENUE,
            kind=KIND,
            asset_classes=frozenset(models.AssetClass),
            order_types=frozenset(models.OrderType),
            time_in_force=frozenset(models.TimeInForce),
            simulated=True,
            notes="Simulated fills from platform quotes. No order leaves the server.",
            extra={"fee_schedule": FEE_SCHEDULE, "contract_fee_schedule": CONTRACT_FEE_SCHEDULE},
        )

    async def health(self) -> bool:
        return True

    async def submit(self, order: models.Order) -> models.Order:
        assert_simulated_mode(order.mode)
        intent = order.intent
        key = (order.account_id, intent.client_order_id)
        if self.fail_next_submit == "before":
            self.fail_next_submit = None
            raise TimeoutError("simulated timeout before the venue took the order")
        book = self._books.get(key)
        if book is None:  # a second submit of the same order changes nothing
            book = _Book(
                order=order,
                tenant_id=intent.tenant_id,
                quantity=intent.quantity,
                limit_price=intent.limit_price,
                stop_price=intent.stop_price,
            )
            self._books[key] = book
            problem = self._terms_problem(book) or await self._contract_problem(book)
            if problem:
                book.state, book.reason = "REJECTED", problem
            else:
                await self._match(book, first=True)
        if self.fail_next_submit == "after":
            self.fail_next_submit = None
            raise TimeoutError("simulated timeout after the venue took the order")
        return self._view(book)

    async def query(self, account_id: str, client_order_id: str) -> models.Order | None:
        book = self._books.get((account_id, client_order_id))
        return self._view(book) if book else None

    async def cancel(self, order: models.Order) -> models.Order:
        book = self._require(order)
        if book.state in _OPEN:
            book.state = "CANCELED"
        return self._view(book)

    async def replace(self, order: models.Order, change: models.OrderReplace) -> models.Order:
        """Change quantity or prices of a resting order. A refused change leaves it as it was."""
        book = self._require(order)
        if book.state not in _OPEN:
            raise ValueError("order is no longer open")
        if change.quantity is not None:
            if change.quantity <= book.filled:
                raise ValueError("new quantity is not more than what already filled")
            book.quantity = change.quantity
        if change.limit_price is not None:
            if book.limit_price is None:
                raise ValueError("order has no limit price")
            book.limit_price = change.limit_price
        if change.stop_price is not None:
            if book.stop_price is None or book.triggered:
                raise ValueError("order has no pending stop price")
            book.stop_price = change.stop_price
        await self._match(book, first=False)
        return self._view(book)

    async def stream_fills(self, account_id: str) -> AsyncIterator[models.Fill]:
        """Every fill of the account so far, oldest first. The consumer deduplicates."""
        fills = [f for (acct, _), b in self._books.items() if acct == account_id for f in b.fills]
        for fill in sorted(fills, key=lambda f: (f.executed_at, f.venue_execution_id)):
            yield fill

    # Simulation control ----------------------------------------------------------------

    async def advance(self) -> list[models.Order]:
        """Match every open order against the current quotes. Returns the orders that changed."""
        changed = []
        for book in list(self._books.values()):
            if book.state in _OPEN:
                before = (book.state, book.filled)
                over = await self._day_is_over(book)
                if book.state not in _OPEN:
                    continue  # cancelled while the calendar was asked for: that answer stands
                if over:
                    book.state = "EXPIRED"
                elif over is not None:
                    await self._match(book, first=False)
                if (book.state, book.filled) != before:
                    changed.append(self._view(book))
        return changed

    def forget(self) -> None:
        """Drop every order, before ``restore``: another order manager acted in the meantime,
        and what is stored is what counts."""
        self._books.clear()

    def restore(self, orders: list[models.Order]) -> None:
        """Take back orders the order manager still holds as open, after a restart."""
        for order in orders:
            key = (order.account_id, order.intent.client_order_id)
            if key in self._books:
                continue
            fills = list(order.fills or [])
            self._books[key] = _Book(
                order=order,
                tenant_id=order.intent.tenant_id,
                quantity=order.filled_quantity + order.remaining_quantity,
                limit_price=order.intent.limit_price,
                stop_price=order.intent.stop_price,
                state="PARTIALLY_FILLED" if order.filled_quantity > 0 else "WORKING",
                filled=order.filled_quantity,
                value=sum((f.quantity * f.price.amount for f in fills), _ZERO),
                currency=fills[0].price.currency if fills else None,
                fills=fills,
            )

    # Matching ------------------------------------------------------------------------

    async def _day_is_over(self, book: _Book) -> bool | None:
        """Whether a DAY order has reached the end of its day. None while nobody can say when
        that is: such an order waits and does not trade."""
        intent = book.order.intent
        if intent.time_in_force.value != "DAY":
            return False
        if book.day_ends is None:
            try:
                name = await self._calendar_of(book.tenant_id, intent.instrument_id) if self._calendar_of else None  # fmt: skip
                book.day_ends = calendars.get_calendar(name or "24x7").day_ends(
                    intent.decision_time
                )
            except Exception as exc:  # out of reach or unknown: asked again on the next pass
                log.warning("order %s: end of day unknown: %s", book.order.order_id, type(exc).__name__)  # fmt: skip
                return None
        return self._clock() >= book.day_ends

    @staticmethod
    def _terms_problem(book: _Book) -> str | None:
        kind = book.order.intent.type.value
        if book.quantity <= 0:
            return "quantity must be positive"
        if kind in ("LIMIT", "STOP_LIMIT") and (book.limit_price is None or book.limit_price <= 0):
            return "limit price required"
        if kind in ("STOP", "STOP_LIMIT") and (book.stop_price is None or book.stop_price <= 0):
            return "stop price required"
        return None

    async def _contract_problem(self, book: _Book) -> str | None:
        """Read the instrument's terms once, when the order arrives. Without a terms source
        the venue fills from quotes alone, as it always has."""
        if self._terms is None:
            return None
        await self._load_terms(book)
        if book.terms is None:
            return "the instrument's terms cannot be read"
        if not book.terms.contract:
            return None
        if book.terms.expiry is None or book.terms.multiplier <= 0:
            return "the contract's terms are incomplete"
        if book.terms.currency != fee_schedules.SIM_CONTRACTS.currency:
            # Charges worked out on an amount in another currency would be wrong figures
            # under the wrong label. Such a contract is not traded here.
            return "the contract is not quoted in the currency of the venue's charges"
        if self._ended(book):
            return "the contract has ended"
        return None

    async def _load_terms(self, book: _Book) -> None:
        assert self._terms is not None
        try:
            book.terms = await self._terms(book.tenant_id, book.order.intent.instrument_id)
        except Exception:  # terms out of reach are no terms
            book.terms = None

    def _ended(self, book: _Book) -> bool:
        """True from the moment a fill could no longer be timed before the contract's end."""
        terms = book.terms
        if terms is None or not terms.contract or terms.expiry is None:
            return False
        return self._clock() + self._config.latency >= terms.expiry

    async def _match(self, book: _Book, *, first: bool) -> None:
        if self._terms is not None and book.terms is None:
            # An order taken back after a restart: its terms are read again before anything
            # fills. While they cannot be read the order waits.
            await self._load_terms(book)
            if book.terms is None:
                return
        if self._ended(book):
            book.state, book.reason = "EXPIRED", "the contract has ended"
            return
        intent = book.order.intent
        kind, tif, buy = intent.type.value, intent.time_in_force.value, intent.side.value == "BUY"
        try:
            quote = await self._quotes(book.tenant_id, intent.instrument_id)
        except Exception:  # prices out of reach are no prices: nothing fills
            quote = None
        if book.state not in _OPEN:
            return  # cancelled while the prices were asked for: nothing trades after that
        usable = quote is not None and not quote.stale
        if usable and book.terms is not None and book.terms.contract:
            assert quote is not None
            # A contract fills only on a price in the currency its terms state.
            usable = (quote.currency or book.terms.currency) == book.terms.currency
        slices: list[tuple[Decimal, Decimal]] = []
        if usable and quote is not None:
            if kind in ("STOP", "STOP_LIMIT") and not book.triggered and quote.last is not None:
                assert book.stop_price is not None
                book.triggered = quote.last >= book.stop_price if buy else quote.last <= book.stop_price  # fmt: skip
            waiting_for_stop = kind in ("STOP", "STOP_LIMIT") and not book.triggered
            if not waiting_for_stop:
                as_market = kind in ("MARKET", "STOP")
                slices = self._slices(book, quote, buy=buy, as_market=as_market)
        remaining = book.quantity - book.filled
        available = sum((q for q, _ in slices), _ZERO)
        if tif == "FOK" and first and available < remaining:
            book.state, book.reason = "REJECTED", "cannot fill in full at once"
            return
        for quantity, price in slices:
            assert quote is not None
            self._fill(book, quantity, price, quote.currency or "INR")
        remaining = book.quantity - book.filled
        market_now = kind == "MARKET" or (kind == "STOP" and book.triggered)
        if remaining == 0:
            book.state = "FILLED"
        elif market_now and (slices or book.filled > 0):
            book.state = "CANCELED"  # no more depth to trade against
        elif market_now:
            book.state, book.reason = "REJECTED", "no usable quote for a market order"
        elif first and tif == "IOC":
            book.state = "CANCELED"
        else:
            book.state = "PARTIALLY_FILLED" if book.filled > 0 else "WORKING"

    def _slices(self, book: _Book, quote: models.Quote, *, buy: bool, as_market: bool) -> list[tuple[Decimal, Decimal]]:  # fmt: skip
        """(quantity, price) pieces this order can trade right now."""
        top = quote.ask if buy else quote.bid
        size = quote.ask_size if buy else quote.bid_size
        if top is None or top <= 0:
            return []
        remaining = book.quantity - book.filled
        if size is None or size <= 0:
            size = remaining  # no size published: the whole order trades at the quote
        if not as_market:
            assert book.limit_price is not None
            crosses = top <= book.limit_price if buy else top >= book.limit_price
            return [(min(remaining, size), top)] if crosses else []
        out: list[tuple[Decimal, Decimal]] = []
        step = self._config.impact_bps / Decimal(10000)
        exponent = top.as_tuple().exponent
        places = max(-exponent, 0) if isinstance(exponent, int) else 2
        tick = Decimal(1).scaleb(-places)
        for level in range(self._config.max_slices):
            if remaining <= 0:
                break
            factor = Decimal(1) + step * level if buy else Decimal(1) - step * level
            price = quantize_to_step(top * factor, tick, Rounding.CEILING if buy else Rounding.FLOOR)  # fmt: skip
            quantity = min(remaining, size)
            out.append((quantity, price))
            remaining -= quantity
        return out

    def _fill(self, book: _Book, quantity: Decimal, price: Decimal, currency: str) -> None:
        intent = book.order.intent
        number = len(book.fills) + 1
        venue_order_id = self._venue_order_id(book)
        book.fills.append(
            models.Fill.model_validate(
                {
                    "fill_id": new_id("fill"),
                    "order_id": book.order.order_id,
                    "account_id": book.order.account_id,
                    "instrument_id": intent.instrument_id,
                    "venue": VENUE,
                    "venue_execution_id": f"{venue_order_id}-{number:04d}",
                    "side": intent.side.value,
                    "quantity": quantity,
                    "price": {"amount": price, "currency": currency},
                    "fees": self._fees(book, quantity, price, currency),
                    "liquidity": "TAKER",
                    "executed_at": self._clock() + self._config.latency,
                    "simulated": True,
                }
            )
        )
        book.filled += quantity
        book.value += quantity * price
        book.currency = currency

    def _fees(
        self, book: _Book, quantity: Decimal, price: Decimal, currency: str
    ) -> models.CostBreakdown:
        terms = book.terms
        if terms is None or not terms.contract:
            return estimate_fees(quantity * price, currency, self._config)
        return estimate_contract_fees(
            terms.asset_class, book.order.intent.side.value,
            quantity * price * terms.multiplier, currency,
            order_value_before=book.value * terms.multiplier,
        )  # fmt: skip

    # Views ---------------------------------------------------------------------------

    @staticmethod
    def _venue_order_id(book: _Book) -> str:
        raw = f"{book.order.account_id}|{book.order.intent.client_order_id}".encode()
        return "PAPER-" + hashlib.sha256(raw).hexdigest()[:20]

    def _require(self, order: models.Order) -> _Book:
        book = self._books.get((order.account_id, order.intent.client_order_id))
        if book is None:
            raise LookupError("the venue does not know this order")
        return book

    def _view(self, book: _Book) -> models.Order:
        average: dict[str, Any] | None = None
        if book.filled > 0 and book.currency:
            places = currency_exponent(book.currency) + 4
            amount = quantize_to_step(book.value / book.filled, Decimal(1).scaleb(-places), Rounding.HALF_EVEN)  # fmt: skip
            average = {"amount": amount, "currency": book.currency}
        data = book.order.model_dump()
        data.update(
            state=book.state,
            filled_quantity=book.filled,
            remaining_quantity=book.quantity - book.filled if book.state in _OPEN else _ZERO,
            average_fill_price=average,
            venue=VENUE,
            venue_order_id=self._venue_order_id(book),
            fills=[f.model_dump() for f in book.fills],
            updated_at=self._clock(),
            simulated=True,
        )
        return models.Order.model_validate(data)


_: type[ExecutionVenue] = PaperVenue  # the venue implements the SDK protocol
