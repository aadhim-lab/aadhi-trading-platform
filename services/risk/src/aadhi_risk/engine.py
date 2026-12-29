"""The risk rules. Pure and deterministic: the same inputs always give the same verdict.

Nothing here reads a clock, a database, a network or a model. ``evaluate`` gets everything
it may use as arguments and returns every check it made, so a decision can be explained and
replayed exactly. A fact the engine needs and does not have is a failed check, never an
assumption: if risk cannot decide, the answer is no (execution plan rule 2).

Exposure per instrument is the worst case of what the account holds and what could still
fill: ``max(|position + pending buys|, |position - pending sells|)``. An order that does not
raise that figure adds no exposure, so the exposure and loss limits never trap an account in
a position it is trying to reduce. A halt is different: it refuses every new order.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from aadhi_contracts import models
from aadhi_sdk import canonical, eligibility
from aadhi_sdk.money import Money, Rounding, divide
from aadhi_sdk.safety import is_simulated

from aadhi_risk import budgets, contracts
from aadhi_risk.budgets import Exposure, worst_case
from aadhi_risk.limits import Limits
from aadhi_risk.triggers import NO_STREAK, Day, Streak, movement_ratio

__all__ = [
    "AccountFacts",
    "Check",
    "Exposure",
    "HaltFacts",
    "Inputs",
    "InstrumentFacts",
    "MandateFacts",
    "PermitFacts",
    "QuoteFacts",
    "Reserve",
    "Verdict",
    "adds_exposure",
    "evaluate",
    "halt_for",
    "intent_hash",
    "legal_subject",
    "only_reduces",
    "parse_time_window",
    "permit_state",
    "permitted",
    "worst_case",
]

CLOCK_SKEW = timedelta(seconds=5)
VENUE = "PAPER"
R = models.ReasonCode
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WINDOW = re.compile(
    r"^(?P<days>[A-Za-z,\-]+) (?P<from>[0-2][0-9]:[0-5][0-9])-(?P<to>[0-2][0-9]:[0-5][0-9]) (?P<zone>[A-Za-z_/+\-0-9]+)$"
)


@dataclass(frozen=True, slots=True)
class InstrumentFacts:
    instrument_id: str
    active: bool
    quote_currency: str
    tick_size: Decimal
    lot_size: Decimal
    min_quantity: Decimal
    min_notional: Decimal | None
    multiplier: Decimal
    asset_class: models.AssetClass
    prices: models.PriceKind
    venue: str
    expiry: datetime | None = None
    """When a future or option ends. None for anything else."""
    underlying_instrument_id: str | None = None
    """What a future or option is a contract on."""
    option_type: str | None = None
    strike: Decimal | None = None


@dataclass(frozen=True, slots=True)
class QuoteFacts:
    bid: Decimal | None
    ask: Decimal | None
    last: Decimal | None
    as_of: datetime
    stale: bool
    bid_size: Decimal | None = None
    ask_size: Decimal | None = None
    volume: Decimal | None = None
    """Displayed size at the bid and the ask, and the volume traded in the session so far,
    all in units of the instrument. None when the feed does not carry them."""
    disputed: bool = False
    """The data service compared this price with a second source and they disagree."""

    @property
    def mark(self) -> Decimal | None:
        if self.bid is not None and self.ask is not None:
            return (self.bid + self.ask) / 2
        return self.last


@dataclass(frozen=True, slots=True)
class AccountFacts:
    """What the account is worth now, and the marks its losses are measured from."""

    currency: str
    equity: Decimal
    day_start_equity: Decimal
    peak_equity: Decimal


@dataclass(frozen=True, slots=True)
class Underlying:
    """The instrument a future or option is a contract on: its finished days and its price
    now. None where the data service did not say."""

    days: Sequence[Day] | None = None
    mark: Decimal | None = None


CONTRACTS: Final = frozenset({models.AssetClass.FUTURE, models.AssetClass.OPTION})
CONTRACT_SOURCES: Final = frozenset({models.IntentSource.MANUAL, models.IntentSource.BOT})
"""Where an order in a future or option may come from: a person, or a bot under its own
permission (ADR 0081). An AI idea and a rebalancing are refused."""


@dataclass(frozen=True, slots=True)
class HaltFacts:
    halt_id: str
    scope: str
    scope_id: str | None
    kill_epoch: int


@dataclass(frozen=True, slots=True)
class PermitFacts:
    """The latest record about one connector or one legal rule (ADR 0049). ``subject`` is a
    venue for a connector, and ``legal_subject`` of a market and its prices for a rule."""

    kind: str  # "CONNECTOR" | "LEGAL_RULE"
    subject: str
    suspended: bool
    valid_until: datetime | None

    def state(self, now: datetime) -> str:
        if self.suspended:
            return "SUSPENDED"
        return "IN_FORCE" if self.valid_until is None or now < self.valid_until else "EXPIRED"


@dataclass(frozen=True, slots=True)
class MandateContracts:
    """What a mandate has in futures and options, from its own orders (ADR 0080)."""

    premiums: Decimal = _ZERO
    """What its open options cost, and what its waiting purchases of options may cost. All
    of it is lost when they end worthless."""
    unsettled: int = 0
    """Contracts of it that have ended and whose result is not counted yet."""
    held: Decimal = _ZERO
    closing: Decimal = _ZERO
    """What it holds itself of the contract of the intent, and what its own waiting sales
    there could still sell."""


@dataclass(frozen=True, slots=True)
class MandateFacts:
    mandate_id: str
    account_id: str
    status: str
    expires_at: datetime
    mode: str
    strategy_version_ids: frozenset[str]
    instrument_ids: frozenset[str]
    venue_ids: frozenset[str]
    currency: str
    max_capital: Decimal
    max_loss: Decimal
    max_leverage: Decimal | None
    time_windows: tuple[str, ...]
    realized_pnl: Decimal
    contracts: MandateContracts | None = None
    """What it has in futures and options. Needed for an order in one."""


@dataclass(frozen=True, slots=True)
class RestingOrder:
    """An order of the same account that is still open in the same instrument. ``price`` is
    the limit it rests at; an order without a limit (a market order, or a stop that sells or
    buys at the market once triggered) rests at no price and cannot be matched now."""

    reservation_id: str
    side: str
    price: Decimal | None


@dataclass(frozen=True, slots=True)
class Conduct:
    """What the account has been doing in the instrument of the intent."""

    resting: Sequence[RestingOrder] = ()
    orders_last_day: int = 0
    unfilled_last_hour: int = 0


@dataclass(frozen=True, slots=True)
class Inputs:
    intent: models.OrderIntent
    now: datetime
    limits: Limits | None
    instrument: InstrumentFacts | None
    quote: QuoteFacts | None
    account: AccountFacts | None
    instrument_answered: bool = True
    """False when the data service did not say whether the instrument exists."""
    exposures: Mapping[str, Exposure] = field(default_factory=dict)
    groups: budgets.Facts | None = None
    """Where the account's other instruments belong, for the budgets. None: nothing is
    known, and everything the account has counts against each budget."""
    underlying: Underlying | None = None
    """For a future or option: what is known of what it is a contract on."""
    contracts: contracts.Facts | None = None
    """What the account has in futures and options, and its free cash. Left out for an
    account without any that does not order one."""
    halts: Sequence[HaltFacts] = ()
    permits: Sequence[PermitFacts] = ()
    """Every connector and legal rule on record. What is not on record permits nothing."""
    held: Decimal = _ZERO
    closing: Decimal = _ZERO
    """The position in the instrument of the intent, signed, and what other open orders on
    the intent's side could still fill. Both are quantities."""
    mandate: MandateFacts | None = None
    orders_last_minute: int = 0
    unknown_orders: int = 0
    duplicate: bool = False
    conduct: Conduct = Conduct()
    streak: Streak = NO_STREAK
    """The run of losing trades the account is in."""
    days: Sequence[Day] | None = None
    """The finished trading days of the instrument, oldest first. None when the data service
    was asked and did not answer."""
    uncounted_external_trades: int = 0
    open_reconciliation_cases: int = 0
    """Differences the ledger found in this account's books and has not resolved."""
    """Imported trades of the account that risk holds but could not count in a position."""


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    passed: bool
    reason: models.ReasonCode
    limit: str | None = None
    observed: str | None = None


@dataclass(frozen=True, slots=True)
class Reserve:
    """What an approval holds back until the order is done."""

    currency: str
    unit_price: Decimal
    multiplier: Decimal
    quantity: Decimal
    notional: Decimal


@dataclass(frozen=True, slots=True)
class Margin:
    """The account's own money that is tied up, by its leverage limit. Amounts in the
    account's currency."""

    currency: str
    required_by_order: Decimal
    required_in_total: Decimal
    equity: Decimal
    leverage_after: Decimal | None
    max_leverage: Decimal


@dataclass(frozen=True, slots=True)
class Verdict:
    approved: bool
    reason_codes: tuple[models.ReasonCode, ...]
    checks: tuple[Check, ...]
    reserve: Reserve | None
    estimate: Reserve | None = None
    """What the order would hold, worked out even when it is refused. For previews only."""
    margin: Margin | None = None
    """What the order would tie up of the account's own money. For previews only."""
    contract: contracts.Demand | None = None
    """For a future or option: its margin and the most the order can lose. For previews."""


def intent_hash(intent: models.OrderIntent) -> str:
    """SHA-256 of the canonical JSON of every field of the intent except the hash itself."""
    return canonical.hash_excluding(intent, "intent_hash")


def day_loss(account: AccountFacts) -> Decimal:
    """What the account has lost since the day began; below zero when the day is up. New
    exposure is refused once this reaches the daily loss limit."""
    return account.day_start_equity - account.equity


def drawdown_pct(account: AccountFacts) -> Decimal:
    """The fall from the highest equity seen, in percent, rounded up. New exposure is
    refused once this reaches the drawdown limit."""
    if account.peak_equity > 0:
        return divide(
            (account.peak_equity - account.equity) * _HUNDRED, account.peak_equity, 4, Rounding.UP
        )
    return _HUNDRED


def adds_exposure(side: str, quantity: Decimal, held: Decimal) -> bool:
    """Whether an order for ``quantity`` on ``side``, filled in full, leaves the position
    larger than it is. A sale of what is held, or a purchase of what is short, only reduces
    it. The monitor uses it for orders that already rest: one that has become too large for
    the position, such as a stop after part was sold, is not taken away at a loss limit. A
    decision on a new order is stricter: it may not open a position on the other side."""
    after = held + (quantity if side == "BUY" else -quantity)
    return abs(after) > abs(held)


ENDED_ONLY_REDUCES: Final = "ended, only reduces the position"
"""What a decision says it saw when it let an order through on a mandate past its end date.
The monitoring reads it (platform/monitoring/monitors.sql)."""


def only_reduces(side: str, quantity: Decimal, held: Decimal, closing: Decimal) -> bool:
    """Whether an order goes against the position and, with ``closing`` (what is still open on
    the same side), is no larger than it: it can never open a position on the other side. The
    stricter rule while a connector or legal rule is not in force (ADR 0049)."""
    against = held > 0 if side == "SELL" else held < 0
    return against and quantity + closing <= abs(held)


def legal_subject(asset_class: models.AssetClass, prices: models.PriceKind) -> str:
    return f"{asset_class.value}:{prices.value}"


def permit_state(
    permits: Sequence[PermitFacts], kind: str, subjects: Sequence[str], now: datetime
) -> tuple[bool, str]:
    """Whether every one of ``subjects`` is in force, and what was found: the first one that
    is not, with its state, or all of them."""
    known = {p.subject: p.state(now) for p in permits if p.kind == kind}
    for subject in subjects:
        state = known.get(subject, "NOT_ON_RECORD")
        if state != "IN_FORCE":
            return False, f"{subject} {state}"
    return True, ", ".join(f"{subject} IN_FORCE" for subject in subjects)


def permitted(
    permits: Sequence[PermitFacts], venue: str | None, legal: str | None, now: datetime
) -> bool:
    """Whether an order already approved may still add exposure. Where it trades is not known
    for one approved before risk kept that: then nothing on record may be out of force."""
    if venue is None or legal is None:
        return all(p.state(now) == "IN_FORCE" for p in permits)
    return (
        permit_state(permits, "CONNECTOR", (venue, VENUE), now)[0]
        and permit_state(permits, "LEGAL_RULE", (legal,), now)[0]
    )


def parse_time_window(text: str) -> tuple[frozenset[int], int, int, ZoneInfo]:
    """Read ``Mon-Fri 09:15-15:30 Asia/Kolkata`` into weekdays, minutes of the day and zone."""
    match = _WINDOW.match(text)
    if match is None:
        raise ValueError("expected a window such as 'Mon-Fri 09:15-15:30 Asia/Kolkata'")
    days: set[int] = set()
    for part in match["days"].lower().split(","):
        first, dash, last = part.partition("-")
        if first not in _DAYS or (dash and last not in _DAYS):
            raise ValueError("days are Mon, Tue, Wed, Thu, Fri, Sat or Sun")
        start, end = _DAYS.index(first), _DAYS.index(last if dash else first)
        if end < start:
            raise ValueError("a range of days runs forward, for example Mon-Fri")
        days.update(range(start, end + 1))

    def minutes(clock: str) -> int:
        hours, mins = clock.split(":")
        if int(hours) > 23:
            raise ValueError("hours run from 00 to 23")
        return int(hours) * 60 + int(mins)

    opens, closes = minutes(match["from"]), minutes(match["to"])
    if closes <= opens:
        raise ValueError("a window closes after it opens, on the same day")
    try:
        zone = ZoneInfo(match["zone"])
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("unknown time zone") from exc
    return frozenset(days), opens, closes, zone


def _in_window(text: str, now: datetime) -> bool:
    try:
        days, opens, closes, zone = parse_time_window(text)
    except ValueError:
        return False  # a window that cannot be read permits nothing
    local = now.astimezone(zone)
    return local.weekday() in days and opens <= local.hour * 60 + local.minute < closes


def _text(value: Decimal | int | None) -> str | None:
    if value is None:
        return None
    return format(value, "f") if isinstance(value, Decimal) else str(value)


def _multiple(value: Decimal, step: Decimal) -> bool:
    return step > 0 and (value % step).is_zero()


class _Run:
    def __init__(self) -> None:
        self.checks: list[Check] = []

    def add(
        self,
        name: str,
        passed: bool,
        reason: models.ReasonCode,
        *,
        limit: Decimal | int | str | None = None,
        observed: Decimal | int | str | None = None,
    ) -> bool:
        self.checks.append(
            Check(
                name=name,
                passed=passed,
                reason=reason,
                limit=limit if isinstance(limit, str) else _text(limit),
                observed=observed if isinstance(observed, str) else _text(observed),
            )
        )
        return passed


def _terms_ok(intent: models.OrderIntent) -> bool:
    kind = intent.type.value
    has_limit, has_stop = intent.limit_price is not None, intent.stop_price is not None
    wanted = {
        "MARKET": (False, False),
        "LIMIT": (True, False),
        "STOP": (False, True),
        "STOP_LIMIT": (True, True),
    }[kind]
    prices_ok = all(p is None or p > 0 for p in (intent.limit_price, intent.stop_price))
    return intent.quantity > 0 and (has_limit, has_stop) == wanted and prices_ok


def halt_for(
    halts: Sequence[HaltFacts],
    *,
    account_id: str,
    strategy_version_id: str | None,
    bot_id: str | None,
) -> HaltFacts | None:
    """The oldest active halt that covers an order of this account, strategy and bot,
    whatever order the halts come in."""
    targets = {"ACCOUNT": account_id, "STRATEGY": strategy_version_id, "BOT": bot_id}

    def covers(halt: HaltFacts) -> bool:
        target = targets.get(halt.scope)
        return halt.scope in ("PLATFORM", "TENANT") or (target is not None and target == halt.scope_id)  # fmt: skip

    return min(filter(covers, halts), key=lambda h: (h.kill_epoch, h.halt_id), default=None)


def evaluate(inputs: Inputs) -> Verdict:
    """Check one intent against everything that may refuse it. Every check is recorded."""
    intent, now, limits = inputs.intent, inputs.now, inputs.limits
    run = _Run()

    # Identity of the request ---------------------------------------------------------
    run.add("simulated_mode", is_simulated(intent.mode), R.LIVE_TRADING_DISABLED,
            limit="RESEARCH or PAPER", observed=intent.mode.value)  # fmt: skip
    run.add("intent_hash", intent.intent_hash == intent_hash(intent), R.INELIGIBLE)
    run.add(
        "intent_not_expired",
        intent.decision_time <= now + CLOCK_SKEW and now < intent.expires_at,
        R.EXPIRED,
        limit=intent.expires_at.isoformat(),
        observed=now.isoformat(),
    )
    terms_ok = run.add("order_terms", _terms_ok(intent), R.INELIGIBLE)
    run.add("duplicate_order", not inputs.duplicate, R.INELIGIBLE, observed=intent.client_order_id)

    # Halts ---------------------------------------------------------------------------
    halt = halt_for(
        inputs.halts,
        account_id=intent.account_id,
        strategy_version_id=intent.strategy_version_id,
        bot_id=intent.bot_id,
    )
    run.add("kill_switch", halt is None, R.HALTED, observed=halt.halt_id if halt else None)

    # Facts the decision needs. A missing one is a refusal. ------------------------------
    have_policy = run.add("risk_policy", limits is not None, R.INCOMPLETE_EVIDENCE)
    account = inputs.account
    have_account = run.add("account_state", account is not None, R.INCOMPLETE_EVIDENCE)
    instrument = inputs.instrument
    have_instrument = run.add(
        "instrument_active", instrument is not None and instrument.active,
        # Not having been told is no verdict on the instrument. One that does not exist is.
        R.INELIGIBLE if inputs.instrument_answered else R.INCOMPLETE_EVIDENCE,
        observed=intent.instrument_id,
    )  # fmt: skip

    reserve: Reserve | None = None
    if not (terms_ok and have_policy and have_instrument and limits and instrument):
        return _verdict(run, None)

    allowed = eligibility.rule(instrument.asset_class, intent.mode, instrument.prices)
    run.add("market_eligible", allowed.allowed, R.INELIGIBLE, limit=allowed.reason_code,
            observed=f"{instrument.asset_class.value} {instrument.prices.value}")  # fmt: skip

    currency_ok = run.add(
        "currency_supported",
        instrument.quote_currency == limits.currency
        and (account is None or account.currency == limits.currency),
        R.INELIGIBLE,
        limit=limits.currency,
        observed=instrument.quote_currency,
    )

    # Order integrity -----------------------------------------------------------------
    run.add("lot_size", _multiple(intent.quantity, instrument.lot_size), R.INELIGIBLE,
            limit=instrument.lot_size, observed=intent.quantity)  # fmt: skip
    run.add("min_quantity", intent.quantity >= instrument.min_quantity, R.INELIGIBLE,
            limit=instrument.min_quantity, observed=intent.quantity)  # fmt: skip
    prices = [p for p in (intent.limit_price, intent.stop_price) if p is not None]
    run.add("tick_size", all(_multiple(p, instrument.tick_size) for p in prices), R.INELIGIBLE,
            limit=instrument.tick_size)  # fmt: skip
    run.add("orders_per_minute", inputs.orders_last_minute < limits.max_orders_per_minute,
            R.RISK_LIMIT, limit=limits.max_orders_per_minute, observed=inputs.orders_last_minute)  # fmt: skip

    # Market data ---------------------------------------------------------------------
    quote = inputs.quote
    _market_conduct(run, inputs, limits)
    age_ms = None if quote is None else int((now - quote.as_of) / timedelta(milliseconds=1))
    fresh = run.add(
        "quote_fresh",
        quote is not None
        and not quote.stale
        and age_ms is not None
        and -CLOCK_SKEW / timedelta(milliseconds=1) <= age_ms <= limits.max_quote_age_ms,
        R.STALE_DATA,
        limit=limits.max_quote_age_ms,
        observed=age_ms,
    )
    # Two sources that disagree about the price: neither is believed. The data service also
    # marks such a quote stale, so this check names the cause and never decides alone.
    agreed = run.add("feeds_agree", quote is None or not quote.disputed, R.STALE_DATA)
    mark = quote.mark if (fresh and agreed and quote) else None
    if mark is None or mark <= 0:
        if fresh:
            run.add("reference_price", False, R.STALE_DATA)
        return _verdict(run, None)

    collar = limits.price_collar_pct / _HUNDRED
    buying = intent.side is models.Side.BUY
    if intent.limit_price is not None:
        bound = mark * (1 + collar) if buying else mark * (1 - collar)
        inside = intent.limit_price <= bound if buying else intent.limit_price >= bound
        run.add("price_collar", inside, R.RISK_LIMIT, limit=bound, observed=intent.limit_price)
        unit_price = intent.limit_price
    else:
        # A market or stop order has no price of its own: hold back the worst price the
        # collar allows, so a fill inside the collar is never more than was reserved.
        touch = (quote.ask if buying else quote.bid) if quote else None
        base = max(p for p in (touch, intent.stop_price, mark) if p is not None)
        unit_price = base * (1 + collar)

    exact = (
        Money.of(unit_price, limits.currency).times(intent.quantity).times(instrument.multiplier)
    )
    notional = exact.round(Rounding.UP).amount
    reserve = Reserve(
        currency=limits.currency,
        unit_price=unit_price,
        multiplier=instrument.multiplier,
        quantity=intent.quantity,
        notional=notional,
    )
    if instrument.min_notional is not None:
        run.add("min_notional", notional >= instrument.min_notional, R.INELIGIBLE,
                limit=instrument.min_notional, observed=notional)  # fmt: skip

    demand: contracts.Demand | None = None
    lines: Sequence[contracts.Line] = ()
    if inputs.contracts is not None and inputs.contracts.lines is not None:
        lines = inputs.contracts.lines
    if instrument.asset_class in CONTRACTS:
        terms = _contract(instrument)
        # Who may order contracts (ADR 0078, ADR 0081). The order manager states the source;
        # a person's request has no field for it. A bot that is no longer let in may still sell
        # what its own permission holds: switching bots off locks nobody in.
        may_order = _may_order_contracts(intent) or (
            intent.source is models.IntentSource.BOT and _names_all(intent)
            and inputs.mandate is not None and _leaves(inputs, inputs.mandate)
        )  # fmt: skip
        run.add("contract_by_person", may_order, R.INELIGIBLE,
                limit=", ".join(sorted(s.value for s in CONTRACT_SOURCES)),
                observed=intent.source.value)  # fmt: skip
        demand = contracts.check(
            run.add, buying=buying, quantity=intent.quantity, unit_price=unit_price,
            contract=terms, facts=inputs.contracts, now=now,
        )  # fmt: skip
        near = contracts.sold_loss(lines, terms)
    else:
        near = _ZERO
        if buying and inputs.contracts is not None:
            contracts.cash_kept(run.add, cost=notional, facts=inputs.contracts)
    # What a sold option can lose counts as exposure beside the value of the position, which
    # is only its premium. A covered sale that brings in little can still lose a lot.
    at_risk = demand.margin if demand and instrument.asset_class is models.AssetClass.OPTION else _ZERO  # fmt: skip

    # Exposure ------------------------------------------------------------------------
    before = inputs.exposures.get(intent.instrument_id, Exposure())
    after = Exposure(
        position=before.position,
        pending_buys=before.pending_buys + (notional if buying else _ZERO),
        pending_sells=before.pending_sells + (_ZERO if buying else notional),
    )
    worst_before = worst_case(before) + near
    worst_after = worst_case(after) + near + at_risk
    # An order that is larger than what it goes against opens a position on the other side.
    # That is new exposure, also when the account is no larger after it than before.
    adds_exposure = worst_after > worst_before or not only_reduces(
        intent.side.value, intent.quantity, inputs.held, _ZERO
    )
    way_out = only_reduces(intent.side.value, intent.quantity, inputs.held, inputs.closing)
    if instrument.asset_class in CONTRACTS and way_out and at_risk == 0:
        # Buying back a cheap option can cost more than twice what it is marked at, and still
        # only closes it.
        adds_exposure = False
    gross_before = sum((worst_case(e) for e in inputs.exposures.values()), contracts.sold_loss(lines))  # fmt: skip
    gross_after = gross_before - worst_before + worst_after

    if quote is not None:
        option = instrument.asset_class is models.AssetClass.OPTION
        _liquidity(run, intent, quote, limits, adds_exposure, option=option)
    if instrument.asset_class in CONTRACTS:
        # A contract is judged on what it is a contract on, never on its own short and
        # leveraged history (ADR 0071). If that cannot be judged, nothing is added.
        known = inputs.underlying
        moving = None
        if known is not None and known.days is not None and known.mark is not None:
            moving = movement_ratio(known.days, known.mark)
        run.add("max_volatility_ratio",
                not adds_exposure or (moving is not None and moving < limits.max_volatility_ratio),
                R.RISK_LIMIT if moving is not None else R.STALE_DATA,
                limit=limits.max_volatility_ratio,
                observed=moving if moving is not None else "the underlying cannot be judged")  # fmt: skip
    elif inputs.days is None:
        run.add("max_volatility_ratio", not adds_exposure, R.INCOMPLETE_EVIDENCE,
                limit=limits.max_volatility_ratio, observed="not answered")  # fmt: skip
    else:
        moving = movement_ratio(inputs.days, mark)
        run.add("max_volatility_ratio",
                not adds_exposure or moving is None or moving < limits.max_volatility_ratio,
                R.RISK_LIMIT, limit=limits.max_volatility_ratio,
                observed=moving if moving is not None else "too few days")  # fmt: skip
    connected, seen = permit_state(inputs.permits, "CONNECTOR", (instrument.venue, VENUE), now)
    run.add("connector_in_force", way_out or connected, R.INELIGIBLE, observed=seen)
    legal = legal_subject(instrument.asset_class, instrument.prices)
    lawful, seen = permit_state(inputs.permits, "LEGAL_RULE", (legal,), now)
    run.add("legal_rule_in_force", way_out or lawful, R.INELIGIBLE, observed=seen)
    run.add("external_trades_counted",
            not adds_exposure or inputs.uncounted_external_trades == 0, R.INCOMPLETE_EVIDENCE,
            limit=0, observed=inputs.uncounted_external_trades)  # fmt: skip
    run.add("books_reconciled",
            not adds_exposure or inputs.open_reconciliation_cases == 0, R.INCOMPLETE_EVIDENCE,
            limit=0, observed=inputs.open_reconciliation_cases)  # fmt: skip
    run.add("unknown_orders", not adds_exposure or inputs.unknown_orders == 0, R.UNKNOWN_ORDER,
            limit=0, observed=inputs.unknown_orders)  # fmt: skip
    order_size = max(notional, at_risk)
    run.add("max_order_notional", order_size <= limits.max_order_notional, R.RISK_LIMIT,
            limit=limits.max_order_notional, observed=order_size)  # fmt: skip
    run.add("max_position_notional",
            not adds_exposure or worst_after <= limits.max_position_notional, R.RISK_LIMIT,
            limit=limits.max_position_notional, observed=worst_after)  # fmt: skip
    run.add("max_gross_exposure",
            not adds_exposure or gross_after <= limits.max_gross_exposure, R.RISK_LIMIT,
            limit=limits.max_gross_exposure, observed=gross_after)  # fmt: skip
    budgets.check(
        run.add,
        budgets=limits.budgets,
        gross_limit=limits.max_gross_exposure,
        instrument_id=intent.instrument_id,
        member=budgets.Member(
            venue=instrument.venue,
            asset_class=instrument.asset_class.value,
            currency=instrument.quote_currency,
        ),
        strategy_id=intent.strategy_version_id,
        before=inputs.exposures,
        after=after,
        adds_exposure=adds_exposure,
        only_reduces=way_out,
        facts=inputs.groups,
    )

    margin: Margin | None = None
    if have_account and account is not None and currency_ok:
        equity = account.equity
        concentration: Decimal | None = None
        leverage: Decimal | None = None
        if equity > 0:
            concentration = divide(worst_after * _HUNDRED, equity, 4, Rounding.UP)
            leverage = divide(gross_after, equity, 6, Rounding.UP)
        run.add("max_concentration_pct",
                not adds_exposure
                or (concentration is not None and concentration <= limits.max_concentration_pct),
                R.RISK_LIMIT, limit=limits.max_concentration_pct, observed=concentration)  # fmt: skip
        run.add("max_leverage",
                not adds_exposure or (leverage is not None and leverage <= limits.max_leverage),
                R.RISK_LIMIT, limit=limits.max_leverage, observed=leverage)  # fmt: skip
        ceiling = limits.max_leverage
        if inputs.mandate is not None and inputs.mandate.max_leverage is not None:
            ceiling = min(ceiling, inputs.mandate.max_leverage)
        required_before, required_after = (
            Money.of(divide(gross, ceiling, 8, Rounding.UP), limits.currency).round(Rounding.UP).amount
            for gross in (gross_before, gross_after)
        )  # fmt: skip
        margin = Margin(
            currency=limits.currency,
            required_by_order=required_after - required_before,
            required_in_total=required_after,
            equity=equity,
            leverage_after=leverage,
            max_leverage=ceiling,
        )
        lost = day_loss(account)
        run.add("max_daily_loss", not adds_exposure or lost < limits.max_daily_loss,
                R.RISK_LIMIT, limit=limits.max_daily_loss, observed=lost)  # fmt: skip
        drawdown = drawdown_pct(account)
        run.add("max_drawdown_pct", not adds_exposure or drawdown < limits.max_drawdown_pct,
                R.RISK_LIMIT, limit=limits.max_drawdown_pct, observed=drawdown)  # fmt: skip
        run.add("max_losing_streak",
                not adds_exposure or not inputs.streak.pauses(limits.max_losing_streak, now),
                R.RISK_LIMIT, limit=limits.max_losing_streak, observed=inputs.streak.losses)  # fmt: skip
        if inputs.mandate is not None:
            leaves = _leaves(inputs, inputs.mandate)
            more = adds_exposure or (instrument.asset_class in CONTRACTS and not leaves)
            _mandate_limits(run, inputs, inputs.mandate, after, more, gross_after, equity)
            _mandate_contracts(run, inputs.mandate, instrument, notional, buying, more, leaves)

    _mandate_scope(run, inputs)
    return replace(_verdict(run, reserve, margin), contract=demand)


def _may_order_contracts(intent: models.OrderIntent) -> bool:
    """A person's order names nothing that acts for them. A bot's names all of it."""
    if intent.source not in CONTRACT_SOURCES:
        return False
    if intent.source is models.IntentSource.MANUAL:
        return not any((intent.bot_id, intent.mandate_id, intent.strategy_version_id))
    return _names_all(intent)


def _names_all(intent: models.OrderIntent) -> bool:
    return all((intent.bot_id, intent.mandate_id, intent.strategy_version_id))


def _contract(instrument: InstrumentFacts) -> contracts.Contract:
    return contracts.Contract(
        instrument_id=instrument.instrument_id,
        asset_class=instrument.asset_class.value,
        multiplier=instrument.multiplier,
        currency=instrument.quote_currency,
        underlying_id=instrument.underlying_instrument_id,
        expiry=instrument.expiry,
        option_type=instrument.option_type,
        strike=instrument.strike,
    )


def crossing(intent: models.OrderIntent, quote: QuoteFacts | None, resting: Sequence[RestingOrder]) -> RestingOrder | None:  # fmt: skip
    """The first open order of the account that this order could trade against: an order on
    the other side whose limit the new order reaches. A new order reaches its own limit; a
    market order reaches the far side of the quote, and anything when there is no quote. A
    stop without a limit is not in the market until it is triggered, so it reaches nothing."""
    buying = intent.side is models.Side.BUY
    if intent.limit_price is not None:
        reach: Decimal | None = intent.limit_price
    elif intent.stop_price is not None:
        return None
    else:
        reach = None if quote is None else (quote.ask if buying else quote.bid)
    other = "SELL" if buying else "BUY"
    for order in resting:
        if order.side != other or order.price is None:
            continue
        if reach is None or (reach >= order.price if buying else reach <= order.price):
            return order
    return None


def _market_conduct(run: _Run, inputs: Inputs, limits: Limits) -> None:
    """An account does not trade with itself, stack orders or churn one instrument."""
    conduct = inputs.conduct
    own = crossing(inputs.intent, inputs.quote, conduct.resting)
    run.add("self_trade", own is None, R.INELIGIBLE,
            observed=own.reservation_id if own else None)  # fmt: skip
    run.add("open_orders_per_instrument",
            len(conduct.resting) < limits.max_open_orders_per_instrument, R.RISK_LIMIT,
            limit=limits.max_open_orders_per_instrument, observed=len(conduct.resting))  # fmt: skip
    run.add("orders_per_instrument_per_day",
            conduct.orders_last_day < limits.max_orders_per_instrument_per_day, R.RISK_LIMIT,
            limit=limits.max_orders_per_instrument_per_day, observed=conduct.orders_last_day)  # fmt: skip
    run.add("unfilled_orders_per_hour",
            conduct.unfilled_last_hour < limits.max_unfilled_orders_per_hour, R.RISK_LIMIT,
            limit=limits.max_unfilled_orders_per_hour, observed=conduct.unfilled_last_hour)  # fmt: skip


def _liquidity(
    run: _Run, intent: models.OrderIntent, quote: QuoteFacts, limits: Limits, adds_exposure: bool,
    *, option: bool = False,
) -> None:  # fmt: skip
    """An order that adds exposure needs a market that is tight and large enough for it.
    An order that only reduces a position is never held back here: getting out stays
    possible in a thin market."""
    buying = intent.side is models.Side.BUY
    need = limits.require_liquidity_data
    missing = "not provided"

    spread: Decimal | None = None
    if quote.bid is not None and quote.ask is not None and quote.bid > 0 and quote.ask >= quote.bid:
        spread = divide((quote.ask - quote.bid) * 200, quote.ask + quote.bid, 4, Rounding.UP)
    # An option has a limit of its own, and one that is quoted on one side only is refused.
    widest = limits.max_option_spread_pct if option else limits.max_spread_pct
    run.add("max_spread_pct",
            not adds_exposure or (spread <= widest if spread is not None else not (need or option)),
            R.RISK_LIMIT if spread is not None else R.STALE_DATA,
            limit=widest, observed=spread if spread is not None else missing)  # fmt: skip

    # Only an order that trades at once takes the displayed size: a market order, or a limit
    # at or through the far side of the quote. A limit that rests adds size instead.
    touch = quote.ask if buying else quote.bid
    takes = intent.stop_price is None and (
        intent.limit_price is None
        or (touch is not None and (intent.limit_price >= touch if buying else intent.limit_price <= touch))
    )  # fmt: skip
    size = quote.ask_size if buying else quote.bid_size
    if takes:
        of_depth = None if size is None or size <= 0 else divide(intent.quantity * _HUNDRED, size, 4, Rounding.UP)  # fmt: skip
        if size is not None and size <= 0:
            run.add("min_depth", not adds_exposure, R.RISK_LIMIT, limit=intent.quantity, observed=size)  # fmt: skip
        else:
            run.add("max_depth_participation_pct",
                    not adds_exposure
                    or (of_depth <= limits.max_depth_participation_pct if of_depth is not None else not need),
                    R.RISK_LIMIT if of_depth is not None else R.STALE_DATA,
                    limit=limits.max_depth_participation_pct,
                    observed=of_depth if of_depth is not None else missing)  # fmt: skip

    volume = quote.volume
    if volume is not None and volume <= 0:
        run.add("min_volume", not adds_exposure, R.RISK_LIMIT, limit=intent.quantity, observed=volume)  # fmt: skip
        return
    of_volume = None if volume is None else divide(intent.quantity * _HUNDRED, volume, 4, Rounding.UP)  # fmt: skip
    run.add("max_volume_participation_pct",
            not adds_exposure
            or (of_volume <= limits.max_volume_participation_pct if of_volume is not None else not need),
            R.RISK_LIMIT if of_volume is not None else R.STALE_DATA,
            limit=limits.max_volume_participation_pct,
            observed=of_volume if of_volume is not None else missing)  # fmt: skip


def mandate_ended(mandate: MandateFacts, now: datetime, *, way_out: bool = False) -> R | None:
    """Why the mandate of an order that was approved a moment ago no longer lets it go, or
    None while it does. What the order itself is was checked when it was approved. Reaching
    its end date never holds back the ``way_out``, an order that only reduces the position."""
    if now >= mandate.expires_at and not way_out:
        return R.EXPIRED
    windows = mandate.time_windows
    if mandate.status != "APPROVED" or (windows and not any(_in_window(w, now) for w in windows)):
        return R.INELIGIBLE
    return None


def _mandate_scope(run: _Run, inputs: Inputs) -> None:
    """An automated order needs an approved mandate that covers exactly what it does. One
    that reached its end date still covers an order that only reduces the position, so that
    a stop loss outlives the permission (ADR 0055). One that a person withdrew covers nothing."""
    intent, mandate = inputs.intent, inputs.mandate
    automated = intent.bot_id is not None or intent.source in (
        models.IntentSource.BOT,
        models.IntentSource.REBALANCE,
    )
    if mandate is None:
        if automated or intent.mandate_id is not None:
            run.add("mandate_approved", False, R.INELIGIBLE, observed=intent.mandate_id)
        return
    run.add("mandate_approved",
            mandate.status == "APPROVED" and mandate.mandate_id == intent.mandate_id,
            R.INELIGIBLE, limit="APPROVED", observed=mandate.status)  # fmt: skip
    ended = inputs.now >= mandate.expires_at
    way_out = _leaves(inputs, mandate)
    run.add("mandate_not_expired", way_out or not ended, R.EXPIRED,
            limit=mandate.expires_at.isoformat(),
            observed=ENDED_ONLY_REDUCES if ended and way_out else None)  # fmt: skip
    in_scope = (
        mandate.account_id == intent.account_id
        and _covers(mandate, inputs)
        and intent.strategy_version_id in mandate.strategy_version_ids
        and mandate.mode == intent.mode.value
        and (not mandate.venue_ids or VENUE in mandate.venue_ids)
    )
    run.add("mandate_scope", in_scope, R.INELIGIBLE)
    run.add("mandate_time_window",
            not mandate.time_windows or any(_in_window(w, inputs.now) for w in mandate.time_windows),
            R.INELIGIBLE, limit="; ".join(mandate.time_windows) or None)  # fmt: skip


def _covers(mandate: MandateFacts, inputs: Inputs) -> bool:
    """A mandate for an instrument covers the futures and options on it as well. Whether a
    strategy trades those is part of the strategy version, and the mandate names that too."""
    listed = inputs.instrument
    return inputs.intent.instrument_id in mandate.instrument_ids or (
        listed is not None
        and listed.asset_class in CONTRACTS
        and listed.underlying_instrument_id in mandate.instrument_ids
    )


def leaves_own(side: str, quantity: Decimal, own: MandateContracts) -> bool:
    """Whether an order sells no more of a contract than the mandate has left to sell. It only
    ever buys to open, so a purchase is never a way out."""
    return side == "SELL" and only_reduces(side, quantity, own.held, own.closing)


def _leaves(inputs: Inputs, mandate: MandateFacts) -> bool:
    """Whether an order under a mandate only takes it out of a position. In a contract that is
    judged on what the mandate itself holds: a person may hold or have sold the same contract
    in the same account, and an order that closes theirs is no way out for the mandate."""
    intent, listed = inputs.intent, inputs.instrument
    if listed is None or listed.asset_class not in CONTRACTS:
        return only_reduces(intent.side.value, intent.quantity, inputs.held, inputs.closing)
    own = mandate.contracts
    return (
        own is not None
        and leaves_own(intent.side.value, intent.quantity, own)
        and only_reduces("SELL", intent.quantity, inputs.held, inputs.closing)
    )


def _mandate_contracts(
    run: _Run, mandate: MandateFacts, instrument: InstrumentFacts, notional: Decimal,
    buying: bool, adds: bool, leaves: bool,
) -> None:  # fmt: skip
    """What a mandate that has futures or options, or orders one, is asked beyond its usual
    limits.

    An option often ends worthless, so its whole price counts as lost from the moment it is
    ordered: with every option the mandate has open at zero, no purchase of an option takes it
    past its largest loss. A future moves like the instrument itself and counts by what it has
    realised, as shares do.
    """
    known = mandate.contracts
    in_contract = instrument.asset_class in CONTRACTS
    if in_contract or (known is not None and known.unsettled):
        run.add("mandate_contracts_settled",
                not adds or (known is not None and known.unsettled == 0), R.INCOMPLETE_EVIDENCE,
                limit=0, observed=known.unsettled if known is not None else "not known")  # fmt: skip
    if not in_contract:
        return
    run.add("mandate_only_buys", buying or leaves, R.INELIGIBLE)
    if buying and instrument.asset_class is models.AssetClass.OPTION:
        most = None if known is None else notional + known.premiums - mandate.realized_pnl
        run.add("mandate_options_at_zero",
                most is not None and most <= mandate.max_loss, R.RISK_LIMIT,
                limit=mandate.max_loss, observed=most if most is not None else "not known")  # fmt: skip


def _mandate_limits(
    run: _Run,
    inputs: Inputs,
    mandate: MandateFacts,
    after: Exposure,
    adds_exposure: bool,
    gross_after: Decimal,
    equity: Decimal,
) -> None:
    """Capital in the mandate's instruments, its own loss budget and its leverage cap."""
    target = inputs.intent.instrument_id
    lines = inputs.contracts.lines if inputs.contracts is not None else None
    # Futures and options on its instruments use the same capital, whatever is ordered first.
    covered = mandate.instrument_ids | {
        line.contract.instrument_id for line in lines or ()
        if line.contract.underlying_id in mandate.instrument_ids
    }  # fmt: skip
    used = worst_case(after) + sum(
        (worst_case(exposure) for key, exposure in inputs.exposures.items()
         if key in covered and key != target),
        _ZERO,
    )  # fmt: skip
    currency = inputs.limits.currency if inputs.limits else ""
    run.add("mandate_max_capital",
            not adds_exposure or (mandate.currency == currency and used <= mandate.max_capital),
            R.RISK_LIMIT, limit=mandate.max_capital, observed=used)  # fmt: skip
    # An open option counts as lost, so that nothing is bought on money it may still lose.
    loss = -mandate.realized_pnl + (mandate.contracts.premiums if mandate.contracts else _ZERO)
    run.add("mandate_max_loss", not adds_exposure or loss < mandate.max_loss, R.RISK_LIMIT,
            limit=mandate.max_loss, observed=loss)  # fmt: skip
    if mandate.max_leverage is not None:
        leverage = divide(gross_after, equity, 6, Rounding.UP) if equity > 0 else None
        run.add("mandate_max_leverage",
                not adds_exposure or (leverage is not None and leverage <= mandate.max_leverage),
                R.RISK_LIMIT, limit=mandate.max_leverage, observed=leverage)  # fmt: skip


def _verdict(run: _Run, reserve: Reserve | None, margin: Margin | None = None) -> Verdict:
    failed = [check for check in run.checks if not check.passed]
    if failed:
        reasons = tuple(dict.fromkeys(check.reason for check in failed))
        return Verdict(False, reasons, tuple(run.checks), None, reserve, margin)
    if reserve is None:  # pragma: no cover - every path without a reserve has a failed check
        return Verdict(False, (R.INCOMPLETE_EVIDENCE,), tuple(run.checks), None)
    return Verdict(True, (R.OK,), tuple(run.checks), reserve, reserve, margin)
