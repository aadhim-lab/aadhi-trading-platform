"""The risk rules on their own: every check, and the invariants they must keep."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk import engine
from aadhi_risk.limits import Limits, effective, validate
from aadhi_risk.testing import limits as limit_wire
from aadhi_risk.testing import make_intent
from aadhi_risk.triggers import Day
from aadhi_sdk import eligibility
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

NOW = datetime(2026, 12, 23, 6, 0, tzinfo=UTC)  # a Wednesday, 11:30 in India
TENANT, ACCOUNT, INSTRUMENT = new_id("tenant"), new_id("account"), new_id("instrument")
D = Decimal

LIMITS = Limits(
    currency="INR",
    max_order_notional=D("100000"),
    max_position_notional=D("200000"),
    max_gross_exposure=D("500000"),
    max_concentration_pct=D("50"),
    max_daily_loss=D("20000"),
    max_drawdown_pct=D("20"),
    max_leverage=D("1"),
    max_orders_per_minute=60,
    max_quote_age_ms=5000,
    price_collar_pct=D("5"),
    max_losing_streak=3,
    max_volatility_ratio=D("4"),
)
INSTRUMENT_FACTS = engine.InstrumentFacts(
    instrument_id=INSTRUMENT, active=True, quote_currency="INR", tick_size=D("0.05"),
    lot_size=D("1"), min_quantity=D("1"), min_notional=None, multiplier=D("1"),
    asset_class=models.AssetClass.EQUITY, prices=models.PriceKind.GENERATED, venue="SIM",
)  # fmt: skip
QUOTE = engine.QuoteFacts(bid=D("99.95"), ask=D("100.05"), last=D("100"), as_of=NOW, stale=False)
PERMITS = tuple(
    engine.PermitFacts(kind, subject, False, None)
    for kind, subject in (("CONNECTOR", "SIM"), ("CONNECTOR", "PAPER"), ("LEGAL_RULE", "EQUITY:GENERATED"))
)  # fmt: skip
ACCOUNT_FACTS = engine.AccountFacts(
    currency="INR", equity=D("1000000"), day_start_equity=D("1000000"), peak_equity=D("1000000")
)


def intent(**fields: Any) -> models.OrderIntent:
    base = {"tenant_id": TENANT, "account_id": ACCOUNT, "instrument_id": INSTRUMENT, "now": NOW}
    return make_intent(**(base | fields))


def inputs(order: models.OrderIntent | None = None, **changes: Any) -> engine.Inputs:
    base = engine.Inputs(
        intent=order or intent(), now=NOW, limits=LIMITS, instrument=INSTRUMENT_FACTS,
        quote=QUOTE, account=ACCOUNT_FACTS, permits=PERMITS, days=(),
    )  # fmt: skip
    return replace(base, **changes)


def failed(verdict: engine.Verdict) -> set[str]:
    return {check.name for check in verdict.checks if not check.passed}


@pytest.mark.req("V3-11.01")
def test_a_clean_order_is_approved_and_reserves_its_notional() -> None:
    verdict = engine.evaluate(inputs())
    assert verdict.approved and verdict.reason_codes == (models.ReasonCode.OK,)
    assert failed(verdict) == set()
    assert verdict.reserve is not None and verdict.reserve.notional == D("1000.00")


@pytest.mark.req("V3-11.01")
def test_the_same_inputs_always_give_the_same_verdict() -> None:
    case = inputs(intent(quantity="7", limit_price="101.35"))
    assert engine.evaluate(case) == engine.evaluate(case)


@pytest.mark.req("V3-11.03")
@pytest.mark.parametrize(
    ("fields", "check"),
    [
        ({"quantity": "1.5"}, "lot_size"),
        ({"quantity": "0"}, "order_terms"),
        ({"limit_price": "100.02"}, "tick_size"),
        ({"limit_price": "106.00"}, "price_collar"),
        ({"side": "SELL", "limit_price": "94.00"}, "price_collar"),
        ({"type": "LIMIT", "limit_price": None}, "order_terms"),
        ({"type": "MARKET", "stop_price": "100.00"}, "order_terms"),
        ({"type": "STOP", "limit_price": None, "stop_price": None}, "order_terms"),
        ({"mode": "AUTONOMOUS"}, "simulated_mode"),
        ({"expires_at": NOW - timedelta(seconds=1)}, "intent_not_expired"),
        ({"decision_time": NOW + timedelta(minutes=1)}, "intent_not_expired"),
    ],
)
def test_order_integrity_checks(fields: dict[str, Any], check: str) -> None:
    verdict = engine.evaluate(inputs(intent(**fields)))
    assert not verdict.approved and check in failed(verdict)
    assert verdict.reserve is None


@pytest.mark.req("V3-11.03")
def test_minimum_quantity_and_notional() -> None:
    small = replace(INSTRUMENT_FACTS, min_quantity=D("20"), min_notional=D("5000"))
    assert failed(engine.evaluate(inputs(instrument=small))) == {"min_quantity", "min_notional"}


@pytest.mark.req("V3-11.03")
def test_a_changed_intent_no_longer_matches_its_hash() -> None:
    tampered = intent().model_copy(update={"quantity": D("11")})
    assert "intent_hash" in failed(engine.evaluate(inputs(tampered)))


@pytest.mark.req("V3-11.03")
def test_duplicate_and_too_many_orders_are_refused() -> None:
    assert "duplicate_order" in failed(engine.evaluate(inputs(duplicate=True)))
    assert "orders_per_minute" in failed(engine.evaluate(inputs(orders_last_minute=60)))


@pytest.mark.req("V3-11.09")
@pytest.mark.parametrize(
    "quote",
    [
        None,
        replace(QUOTE, stale=True),
        replace(QUOTE, as_of=NOW - timedelta(seconds=6)),
        replace(QUOTE, as_of=NOW + timedelta(seconds=30)),
    ],
)
def test_missing_stale_or_old_prices_refuse_the_order(quote: engine.QuoteFacts | None) -> None:
    verdict = engine.evaluate(inputs(quote=quote))
    assert "quote_fresh" in failed(verdict)
    assert models.ReasonCode.STALE_DATA in verdict.reason_codes


@pytest.mark.req("V3-11.09", "V3-07.04")
def test_a_price_two_sources_disagree_about_is_refused_and_the_cause_is_named() -> None:
    """A disputed price is refused whether or not the data service also marked it stale,
    and it is never used to value the order: buying and getting out are refused alike."""
    for quote in (replace(QUOTE, disputed=True), replace(QUOTE, disputed=True, stale=True)):
        for side in ("BUY", "SELL"):
            verdict = engine.evaluate(inputs(intent(side=side), quote=quote))
            assert not verdict.approved and "feeds_agree" in failed(verdict)
            assert models.ReasonCode.STALE_DATA in verdict.reason_codes
    assert "feeds_agree" not in failed(engine.evaluate(inputs(quote=QUOTE)))
    assert "feeds_agree" not in failed(engine.evaluate(inputs(quote=None))), (
        "no price is another check's refusal"
    )


@pytest.mark.req("V3-12.02")
@given(cases=st.integers(0, 5), held=st.integers(-50, 50), side=st.sampled_from(["BUY", "SELL"]),
       quantity=st.integers(1, 60))  # fmt: skip
@settings(max_examples=150, deadline=None)
def test_unreconciled_books_refuse_exactly_the_orders_that_add_exposure(
    cases: int, held: int, side: str, quantity: int
) -> None:
    """With an open case, an order passes this check only if it goes against the position and
    is no larger than it; with none, the check never refuses. It is never the way out that is
    closed, and turning a position round is no way out."""
    position = engine.Exposure(position=D(held) * 100)
    verdict = engine.evaluate(
        inputs(intent(side=side, quantity=str(quantity)), open_reconciliation_cases=cases,
               exposures={INSTRUMENT: position}, held=D(held))
    )  # fmt: skip
    gets_out = (held < 0 if side == "BUY" else held > 0) and quantity <= abs(held)
    refused = "books_reconciled" in failed(verdict)
    assert refused is (cases > 0 and not gets_out)
    if refused:
        assert models.ReasonCode.INCOMPLETE_EVIDENCE in verdict.reason_codes


@pytest.mark.req("V3-11.01")
@pytest.mark.parametrize("missing", ["limits", "instrument", "account"])
def test_a_missing_fact_is_a_refusal_never_an_assumption(missing: str) -> None:
    verdict = engine.evaluate(inputs(**{missing: None}))
    assert not verdict.approved and verdict.reserve is None


@pytest.mark.req("V3-11.02")
def test_inactive_instrument_and_foreign_currency_are_ineligible() -> None:
    suspended = replace(INSTRUMENT_FACTS, active=False)
    assert "instrument_active" in failed(engine.evaluate(inputs(instrument=suspended)))
    dollars = replace(INSTRUMENT_FACTS, quote_currency="USD")
    assert "currency_supported" in failed(engine.evaluate(inputs(instrument=dollars)))


@pytest.mark.req("V3-11.04")
def test_exposure_limits() -> None:
    big = intent(quantity="1001")  # 100,100 notional
    assert "max_order_notional" in failed(engine.evaluate(inputs(big)))
    held = {INSTRUMENT: engine.Exposure(position=D("150000"), pending_buys=D("49500"))}
    assert "max_position_notional" in failed(engine.evaluate(inputs(exposures=held)))
    other = {new_id("instrument"): engine.Exposure(position=D("-499500"))}
    assert "max_gross_exposure" in failed(engine.evaluate(inputs(exposures=other)))


@pytest.mark.req("V3-11.04")
def test_concentration_and_leverage_are_measured_against_equity() -> None:
    poor = replace(ACCOUNT_FACTS, equity=D("1500"), day_start_equity=D("1500"), peak_equity=D("1500"))  # fmt: skip
    assert "max_concentration_pct" in failed(engine.evaluate(inputs(account=poor)))
    broke = replace(poor, equity=D("900"), day_start_equity=D("900"), peak_equity=D("900"))
    assert {"max_concentration_pct", "max_leverage"} <= failed(engine.evaluate(inputs(account=broke)))  # fmt: skip
    nothing = replace(poor, equity=D("0"))
    assert "max_leverage" in failed(engine.evaluate(inputs(account=nothing)))


@pytest.mark.req("V3-13.08", "V3-11.04")
@given(
    leverage=st.decimals(min_value="0.5", max_value="5", places=2),
    equity=st.integers(min_value=1, max_value=20_000),
    held=st.integers(min_value=0, max_value=20_000),
    waiting=st.integers(min_value=0, max_value=20_000),
    quantity=st.integers(min_value=1, max_value=200),
    side=st.sampled_from(["BUY", "SELL"]),
)
def test_the_margin_a_person_is_shown_is_the_one_that_is_enforced(
    leverage: Decimal, equity: int, held: int, waiting: int, quantity: int, side: str
) -> None:
    """The order fits in the account's own money exactly when the leverage check says so, and
    an order that only reduces what is held needs none."""
    facts = replace(ACCOUNT_FACTS, equity=D(equity))
    seen = engine.evaluate(
        inputs(
            intent(side=side, quantity=str(quantity)), account=facts,
            limits=replace(LIMITS, max_leverage=leverage),
            exposures={INSTRUMENT: engine.Exposure(position=D(held), pending_buys=D(waiting))},
            held=D(held) / 100,
        )
    )  # fmt: skip
    margin = seen.margin
    assert margin is not None and seen.estimate is not None
    fits = margin.required_in_total <= margin.equity
    if side == "BUY" or quantity > D(held) / 100:
        assert fits is ("max_leverage" not in failed(seen))
    else:
        assert "max_leverage" not in failed(seen)
    gross = D(held + waiting) + (seen.estimate.notional if side == "BUY" else 0)
    if side == "BUY":
        cent = D("0.01")
        assert 0 <= margin.required_in_total - gross / leverage < cent
        assert abs(margin.required_by_order - seen.estimate.notional / leverage) <= cent


def test_a_mandates_own_leverage_limit_counts_when_it_is_lower() -> None:
    order = bot_intent()
    for own, counted in [(D("0.5"), D("0.5")), (D("3"), D("1")), (None, D("1"))]:
        seen = engine.evaluate(inputs(order, mandate=replace(MANDATE, max_leverage=own)))
        assert seen.margin is not None and seen.margin.max_leverage == counted


@pytest.mark.req("V3-11.07")
def test_loss_and_drawdown_block_new_exposure_but_not_a_reduction() -> None:
    lost_today = replace(ACCOUNT_FACTS, equity=D("980000"))
    assert "max_daily_loss" in failed(engine.evaluate(inputs(account=lost_today)))
    off_the_peak = replace(ACCOUNT_FACTS, equity=D("800000"), day_start_equity=D("800000"))
    assert "max_drawdown_pct" in failed(engine.evaluate(inputs(account=off_the_peak)))
    # Selling part of a long position adds no exposure: the account is never trapped.
    long_position = {INSTRUMENT: engine.Exposure(position=D("50000"))}
    closing = intent(side="SELL", quantity="100")
    verdict = engine.evaluate(inputs(closing, account=lost_today, exposures=long_position, held=D(500)))  # fmt: skip
    assert verdict.approved


@pytest.mark.req("V3-11.07", "V3-11.08")
@pytest.mark.parametrize(("side", "held"), [("SELL", D(300)), ("BUY", D(-300))])
def test_turning_a_position_round_is_new_exposure_at_every_pause(side: str, held: Decimal) -> None:
    """From 300 long to 250 short, or the other way: the account ends smaller, but with a new
    position that it may not open while it is paused. Closing all 300 is allowed."""
    paused: dict[str, Any] = {
        "account": replace(ACCOUNT_FACTS, equity=D("800000")), "unknown_orders": 1,
        "open_reconciliation_cases": 1, "held": held,
        "exposures": {INSTRUMENT: engine.Exposure(position=held * 100)},
    }  # fmt: skip
    price = "100.00"
    turned = engine.evaluate(inputs(intent(side=side, quantity="550", limit_price=price), **paused))
    assert {"max_daily_loss", "max_drawdown_pct", "unknown_orders", "books_reconciled"} <= failed(turned)  # fmt: skip
    closed = engine.evaluate(inputs(intent(side=side, quantity="300", limit_price=price), **paused))
    assert closed.approved, failed(closed)


@pytest.mark.req("V3-11.10")
@pytest.mark.parametrize(
    ("scope", "scope_id", "halted"),
    [
        ("PLATFORM", None, True),
        ("TENANT", None, True),
        ("ACCOUNT", ACCOUNT, True),
        ("ACCOUNT", new_id("account"), False),
        ("BOT", new_id("bot"), False),
    ],
)
def test_a_halt_refuses_every_order_in_its_scope(scope: str, scope_id: str | None, halted: bool) -> None:  # fmt: skip
    halts = [engine.HaltFacts(new_id("halt"), scope, scope_id, 7)]
    # Even an order that only reduces a position is refused: a halt stops everything new.
    long_position = {INSTRUMENT: engine.Exposure(position=D("50000"))}
    verdict = engine.evaluate(inputs(intent(side="SELL"), halts=halts, exposures=long_position))
    assert ("kill_switch" in failed(verdict)) is halted
    assert (models.ReasonCode.HALTED in verdict.reason_codes) is halted


@pytest.mark.req("V3-11.09")
def test_an_unknown_order_blocks_new_exposure() -> None:
    verdict = engine.evaluate(inputs(unknown_orders=1))
    assert "unknown_orders" in failed(verdict)
    assert models.ReasonCode.UNKNOWN_ORDER in verdict.reason_codes


# Mandates ------------------------------------------------------------------------------

STRATEGY = new_id("strategy_version")
MANDATE = engine.MandateFacts(
    mandate_id=new_id("mandate"), account_id=ACCOUNT, status="APPROVED",
    expires_at=NOW + timedelta(days=30), mode="PAPER",
    strategy_version_ids=frozenset({STRATEGY}), instrument_ids=frozenset({INSTRUMENT}),
    venue_ids=frozenset(), currency="INR", max_capital=D("50000"), max_loss=D("5000"),
    max_leverage=None, time_windows=(), realized_pnl=D("0"),
)  # fmt: skip


def bot_intent(**fields: Any) -> models.OrderIntent:
    base = {"source": "BOT", "bot_id": new_id("bot"), "strategy_version_id": STRATEGY,
            "mandate_id": MANDATE.mandate_id}  # fmt: skip
    return intent(**(base | fields))


@pytest.mark.req("V3-11.02")
def test_an_automated_order_needs_an_approved_mandate_that_covers_it() -> None:
    assert engine.evaluate(inputs(bot_intent(), mandate=MANDATE)).approved
    assert "mandate_approved" in failed(engine.evaluate(inputs(bot_intent(mandate_id=None))))
    assert "mandate_approved" in failed(engine.evaluate(inputs(bot_intent())))
    cases = {
        "mandate_approved": replace(MANDATE, status="REVOKED"),
        "mandate_not_expired": replace(MANDATE, expires_at=NOW),
        "mandate_scope": replace(MANDATE, instrument_ids=frozenset({new_id("instrument")})),
        "mandate_time_window": replace(MANDATE, time_windows=("Sat-Sun 09:15-15:30 Asia/Kolkata",)),
        "mandate_max_loss": replace(MANDATE, realized_pnl=D("-5000")),
        "mandate_max_capital": replace(MANDATE, max_capital=D("999")),
        "mandate_max_leverage": replace(MANDATE, max_leverage=D("0.0001")),
    }
    for check, mandate in cases.items():
        assert check in failed(engine.evaluate(inputs(bot_intent(), mandate=mandate))), check
    for change in ({"strategy_version_id": new_id("strategy_version")}, {"account_id": new_id("account")}):  # fmt: skip
        assert "mandate_scope" in failed(engine.evaluate(inputs(bot_intent(**change), mandate=MANDATE)))  # fmt: skip
    inside = replace(MANDATE, time_windows=("Mon-Fri 09:15-15:30 Asia/Kolkata",))
    assert engine.evaluate(inputs(bot_intent(), mandate=inside)).approved


@pytest.mark.req("V3-11.02")
@pytest.mark.parametrize(
    "text", ["Mon-Fri 09:15-15:30 Mars/Olympus", "Fri-Mon 09:00-10:00 UTC", "Mon 10:00-09:00 UTC",
             "Mon-Fri 9-5 UTC", "Funday 09:00-10:00 UTC", "Mon 25:00-26:00 UTC"],
)  # fmt: skip
def test_a_time_window_that_cannot_be_read_is_refused(text: str) -> None:
    with pytest.raises(ValueError):
        engine.parse_time_window(text)


# Limits --------------------------------------------------------------------------------


@pytest.mark.req("V3-11.01")
def test_missing_limits_take_the_platform_default_and_ceilings_cannot_be_exceeded() -> None:
    sparse = models.RiskLimits.model_validate(
        limit_wire(max_concentration_pct=None, max_orders_per_minute=None)
    )
    applied = effective(sparse)
    assert applied.max_concentration_pct == D("25") and applied.max_orders_per_minute == 60
    assert applied.max_quote_age_ms == 5000 and applied.price_collar_pct == D("5")
    for change in (
        {"max_leverage": "50"}, {"max_drawdown_pct": "90"}, {"price_collar_pct": "0"},
        {"max_quote_age_ms": 3_600_000}, {"max_order_notional": "-1"},
        {"max_order_notional": "300000"}, {"max_position_notional": "600000"},
    ):  # fmt: skip
        with pytest.raises(ApiError):
            validate(models.RiskLimits.model_validate(limit_wire(**change)))
    mixed = limit_wire()
    mixed["max_daily_loss"]["currency"] = "USD"
    with pytest.raises(ApiError):
        validate(models.RiskLimits.model_validate(mixed))


# Properties ----------------------------------------------------------------------------

amounts = st.decimals(min_value=0, max_value=600000, places=2)
quantities = st.integers(min_value=1, max_value=5000)
prices = st.integers(min_value=1900, max_value=2100).map(lambda ticks: D(ticks) * D("0.05"))


@pytest.mark.req("V3-11.04", "V3-11.11")
@settings(max_examples=300, deadline=None)
@given(
    side=st.sampled_from(["BUY", "SELL"]),
    quantity=quantities,
    price=prices,
    position=st.decimals(min_value=-600000, max_value=600000, places=2),
    pending_buys=amounts,
    pending_sells=amounts,
    elsewhere=amounts,
    equity=st.decimals(min_value=0, max_value=2000000, places=2),
)
def test_an_approval_never_takes_exposure_past_a_limit(
    side: str, quantity: int, price: Decimal, position: Decimal, pending_buys: Decimal,
    pending_sells: Decimal, elsewhere: Decimal, equity: Decimal,
) -> None:  # fmt: skip
    """Whatever the account already holds, an approved order either adds no exposure or
    leaves the position, the gross exposure, the concentration and the leverage within
    their limits. The amount held back is never less than price times quantity."""
    before = engine.Exposure(position, pending_buys, pending_sells)
    exposures = {INSTRUMENT: before, new_id("instrument"): engine.Exposure(position=elsewhere)}
    account = engine.AccountFacts("INR", equity, equity, equity)
    order = intent(side=side, quantity=str(quantity), limit_price=format(price, "f"))
    verdict = engine.evaluate(inputs(order, exposures=exposures, account=account))
    if not verdict.approved:
        assert verdict.reserve is None and verdict.reason_codes
        return
    assert verdict.reserve is not None
    notional = verdict.reserve.notional
    assert notional >= price * quantity
    assert notional <= LIMITS.max_order_notional
    after = engine.Exposure(
        position,
        pending_buys + (notional if side == "BUY" else 0),
        pending_sells + (notional if side == "SELL" else 0),
    )
    if engine.worst_case(after) > engine.worst_case(before):
        gross = engine.worst_case(after) + elsewhere
        assert engine.worst_case(after) <= LIMITS.max_position_notional
        assert gross <= LIMITS.max_gross_exposure
        assert equity > 0 and gross <= LIMITS.max_leverage * equity
        assert engine.worst_case(after) * 100 <= LIMITS.max_concentration_pct * equity


@pytest.mark.req("V3-11.11")
@settings(max_examples=100, deadline=None)
@given(
    orders=st.lists(st.tuples(st.sampled_from(["BUY", "SELL"]), quantities, prices), max_size=40)
)
def test_a_stream_of_orders_never_reserves_more_than_the_budget(
    orders: list[tuple[str, int, Decimal]],
) -> None:
    """Feeding each approval back in as a pending order, the worst case of the book never
    passes the position limit, however many orders arrive and in whatever order."""
    book = engine.Exposure()
    for side, quantity, price in orders:
        order = intent(side=side, quantity=str(quantity), limit_price=format(price, "f"))
        verdict = engine.evaluate(inputs(order, exposures={INSTRUMENT: book}))
        if verdict.approved and verdict.reserve is not None:
            held = verdict.reserve.notional
            book = engine.Exposure(
                book.position,
                book.pending_buys + (held if side == "BUY" else 0),
                book.pending_sells + (held if side == "SELL" else 0),
            )
        assert engine.worst_case(book) <= LIMITS.max_position_notional


# Market conduct ------------------------------------------------------------------------


def resting(side: str, price: str | None) -> engine.RestingOrder:
    return engine.RestingOrder(new_id("reservation"), side, None if price is None else D(price))


@pytest.mark.req("V3-11.08")
def test_an_order_that_would_trade_against_the_accounts_own_order_is_refused() -> None:
    own_sell = engine.Conduct(resting=(resting("SELL", "100.00"),))
    crossing = engine.evaluate(inputs(intent(side="BUY", limit_price="100.00"), conduct=own_sell))
    assert not crossing.approved and failed(crossing) == {"self_trade"}
    assert crossing.reason_codes == (models.ReasonCode.INELIGIBLE,)
    # A buy below the account's own sell cannot meet it, and orders on one side never do.
    assert engine.evaluate(inputs(intent(side="BUY", limit_price="99.95"), conduct=own_sell)).approved  # fmt: skip
    assert engine.evaluate(inputs(intent(side="SELL", limit_price="100.00"), conduct=own_sell)).approved  # fmt: skip
    # A market order reaches the far side of the quote (ask 100.05, bid 99.95).
    market_buy = intent(side="BUY", type="MARKET")
    assert "self_trade" in failed(engine.evaluate(inputs(market_buy, conduct=own_sell)))
    far = engine.Conduct(resting=(resting("SELL", "100.10"),))
    assert "self_trade" not in failed(engine.evaluate(inputs(market_buy, conduct=far)))
    own_buy = engine.Conduct(resting=(resting("BUY", "99.95"),))
    assert "self_trade" in failed(engine.evaluate(inputs(intent(side="SELL", type="MARKET"), conduct=own_buy)))  # fmt: skip
    # Without a quote nobody can say what a market order reaches, so it is taken to cross.
    assert "self_trade" in failed(engine.evaluate(inputs(market_buy, conduct=far, quote=None)))
    # An open order without a limit rests at no price and is not matched against.
    unpriced = engine.Conduct(resting=(resting("SELL", None),))
    assert engine.evaluate(inputs(intent(side="BUY", limit_price="100.00"), conduct=unpriced)).approved  # fmt: skip


@pytest.mark.req("V3-11.08")
@settings(max_examples=200, deadline=None)
@given(
    side=st.sampled_from(["BUY", "SELL"]),
    price=st.integers(min_value=1900, max_value=2100),
    book=st.lists(
        st.tuples(st.sampled_from(["BUY", "SELL"]), st.integers(min_value=1900, max_value=2100)),
        max_size=8,
    ),
)
def test_no_approved_limit_order_can_ever_meet_an_own_order(
    side: str, price: int, book: list[tuple[str, int]]
) -> None:
    tick = D("0.05")
    conduct = engine.Conduct(resting=tuple(resting(s, format(p * tick, "f")) for s, p in book))
    verdict = engine.evaluate(inputs(intent(side=side, limit_price=format(price * tick, "f")), conduct=conduct))  # fmt: skip
    meets = any(s != side and (price >= p if side == "BUY" else price <= p) for s, p in book)
    assert ("self_trade" in failed(verdict)) is meets
    assert not (verdict.approved and meets)


@pytest.mark.req("V3-11.08")
def test_stacked_orders_and_churn_in_one_instrument_are_refused() -> None:
    tight = replace(LIMITS, max_open_orders_per_instrument=3, max_orders_per_instrument_per_day=10, max_unfilled_orders_per_hour=5)  # fmt: skip
    layers = engine.Conduct(resting=tuple(resting("BUY", "99.00") for _ in range(3)))
    assert failed(engine.evaluate(inputs(limits=tight, conduct=layers))) == {"open_orders_per_instrument"}  # fmt: skip
    busy = engine.Conduct(orders_last_day=10)
    assert failed(engine.evaluate(inputs(limits=tight, conduct=busy))) == {"orders_per_instrument_per_day"}  # fmt: skip
    cancelling = engine.Conduct(unfilled_last_hour=5)
    refused = engine.evaluate(inputs(limits=tight, conduct=cancelling))
    assert failed(refused) == {"unfilled_orders_per_hour"}
    assert refused.reason_codes == (models.ReasonCode.RISK_LIMIT,)
    below = engine.Conduct(resting=layers.resting[:2], orders_last_day=9, unfilled_last_hour=4)
    assert engine.evaluate(inputs(limits=tight, conduct=below)).approved


@pytest.mark.req("V3-11.08")
def test_conduct_limits_are_the_platforms_and_no_policy_can_loosen_them() -> None:
    applied = effective(models.RiskLimits.model_validate(limit_wire()))
    assert (applied.max_open_orders_per_instrument, applied.max_orders_per_instrument_per_day, applied.max_unfilled_orders_per_hour) == (50, 500, 60)  # fmt: skip
    with pytest.raises(ValueError):
        models.RiskLimits.model_validate(limit_wire(max_unfilled_orders_per_hour=10_000))


# Liquidity -----------------------------------------------------------------------------


def market(**fields: Any) -> engine.QuoteFacts:
    known = {"bid_size": D("500"), "ask_size": D("500"), "volume": D("100000")}
    return replace(QUOTE, **(known | fields))


@pytest.mark.req("V3-11.06")
def test_a_wide_spread_refuses_new_exposure() -> None:
    assert engine.evaluate(inputs(quote=market())).approved
    wide = market(bid=D("98.95"), ask=D("101.05"))  # 2.1% of the mid price
    refused = engine.evaluate(inputs(quote=wide))
    assert failed(refused) == {"max_spread_pct"} and refused.reason_codes == (models.ReasonCode.RISK_LIMIT,)  # fmt: skip
    at_limit = market(bid=D("99.00"), ask=D("101.00"))  # exactly 2%
    assert engine.evaluate(inputs(quote=at_limit)).approved


@pytest.mark.req("V3-11.06")
def test_an_order_cannot_take_more_than_is_displayed_or_too_much_of_the_volume() -> None:
    taking = intent(type="MARKET", quantity="501")
    assert failed(engine.evaluate(inputs(taking, quote=market()))) == {"max_depth_participation_pct"}  # fmt: skip
    assert engine.evaluate(inputs(intent(type="MARKET", quantity="500"), quote=market())).approved
    # A limit through the ask takes the displayed size as well; one that rests does not.
    through = intent(quantity="501", limit_price="100.05")
    assert "max_depth_participation_pct" in failed(engine.evaluate(inputs(through, quote=market())))
    assert engine.evaluate(inputs(intent(quantity="501", limit_price="100.00"), quote=market())).approved  # fmt: skip
    # A sell takes the bid side.
    thin_bid = market(bid_size=D("5"))
    short = intent(side="SELL", type="MARKET", quantity="6")
    assert "max_depth_participation_pct" in failed(engine.evaluate(inputs(short, quote=thin_bid)))
    assert failed(engine.evaluate(inputs(intent(type="MARKET"), quote=market(ask_size=D("0"))))) == {"min_depth"}  # fmt: skip
    # No more than a tenth of what has traded, whether the order rests or not.
    quiet = market(volume=D("90"))
    assert failed(engine.evaluate(inputs(quote=quiet))) == {"max_volume_participation_pct"}
    assert engine.evaluate(inputs(quote=market(volume=D("100")))).approved
    assert failed(engine.evaluate(inputs(quote=market(volume=D("0"))))) == {"min_volume"}


@pytest.mark.req("V3-11.06")
def test_a_thin_market_never_stops_an_order_that_only_reduces_a_position() -> None:
    held = {INSTRUMENT: engine.Exposure(position=D("100000"))}
    awful = market(bid=D("90.00"), ask=D("110.00"), bid_size=D("1"), volume=D("1"))
    out = intent(side="SELL", type="MARKET", quantity="10")
    relaxed = replace(LIMITS, price_collar_pct=D("20"))
    verdict = engine.evaluate(
        inputs(out, quote=awful, exposures=held, held=D(1000), limits=relaxed)
    )
    assert verdict.approved, failed(verdict)
    recorded = {c.name: c for c in verdict.checks}
    assert recorded["max_spread_pct"].observed == "20.0000"
    assert "max_spread_pct" in failed(engine.evaluate(inputs(intent(quantity="1", limit_price="100.00"), quote=awful, limits=relaxed)))  # fmt: skip


@pytest.mark.req("V3-11.06")
def test_a_feed_without_size_or_volume_is_recorded_and_refused_only_when_required() -> None:
    order = intent(type="MARKET")
    silent = engine.evaluate(inputs(order))  # the plain quote carries no size and no volume
    assert silent.approved
    recorded = {c.name: c.observed for c in silent.checks}
    assert recorded["max_depth_participation_pct"] == recorded["max_volume_participation_pct"] == "not provided"  # fmt: skip
    strict = replace(LIMITS, require_liquidity_data=True)
    refused = engine.evaluate(inputs(order, limits=strict))
    assert failed(refused) == {"max_depth_participation_pct", "max_volume_participation_pct"}
    assert refused.reason_codes == (models.ReasonCode.STALE_DATA,)
    assert engine.evaluate(inputs(order, limits=strict, quote=market())).approved


@pytest.mark.req("V3-11.06")
@settings(max_examples=200, deadline=None)
@given(
    quantity=st.integers(min_value=1, max_value=900),
    size=st.integers(min_value=0, max_value=1000),
    volume=st.integers(min_value=0, max_value=20000),
)
def test_no_approved_market_order_is_larger_than_the_market_allows(quantity: int, size: int, volume: int) -> None:  # fmt: skip
    quote = market(ask_size=D(size), volume=D(volume))
    verdict = engine.evaluate(inputs(intent(type="MARKET", quantity=str(quantity)), quote=quote))
    if verdict.approved:
        assert quantity <= size and quantity * 10 <= volume


@pytest.mark.req("V3-11.01")
def test_a_float_can_never_reach_the_engine() -> None:
    with pytest.raises(ValueError):
        intent(quantity=10.5)


@pytest.mark.req("V3-06.02", "V3-02.01")
@pytest.mark.at("AT-08")
def test_a_market_that_is_not_eligible_is_refused_whatever_else_is_right() -> None:
    kinds, prices = models.AssetClass, models.PriceKind
    for asset_class, price in [(k, p) for k in kinds for p in prices]:
        facts = replace(INSTRUMENT_FACTS, asset_class=asset_class, prices=price)
        # Even with its legal rule in force on the register, the table has the last word.
        legal = engine.PermitFacts("LEGAL_RULE", engine.legal_subject(asset_class, price), False, None)  # fmt: skip
        # A future or option is judged on what it is a contract on, which here is calm.
        calm = engine.Underlying(days=[Day(D(101), D(99), D(100))] * 21, mark=D(100))
        verdict = engine.evaluate(inputs(instrument=facts, permits=(*PERMITS, legal), underlying=calm))  # fmt: skip
        rule = eligibility.rule(asset_class, models.ExecutionMode.PAPER, price)
        # A future or option without terms is refused by its own rules as well (ADR 0076).
        own = {"contract_open", "contract_positions"} if asset_class in engine.CONTRACTS else set()  # fmt: skip
        assert failed(verdict) == own | (set() if rule.allowed else {"market_eligible"})
        assert verdict.approved is (rule.allowed and not own)
        if not verdict.approved:
            assert verdict.reason_codes[0] == models.ReasonCode.INELIGIBLE
            assert verdict.reserve is None


@pytest.mark.req("V3-02.01", "V3-23.11")
@pytest.mark.at("AT-15")
@given(
    held=st.integers(min_value=-500, max_value=500),
    quantity=st.integers(min_value=1, max_value=900),
    closing=st.integers(min_value=0, max_value=300),
    side=st.sampled_from(["BUY", "SELL"]),
    subject=st.sampled_from([p.subject for p in PERMITS]),
    how=st.sampled_from(["suspended", "ended", "not on record"]),
)
def test_what_is_not_in_force_refuses_new_exposure_and_never_the_way_out(
    held: int, quantity: int, closing: int, side: str, subject: str, how: str
) -> None:
    changed = []
    for permit in PERMITS:
        if permit.subject != subject:
            changed.append(permit)
        elif how == "suspended":
            changed.append(replace(permit, suspended=True, valid_until=NOW + timedelta(days=1)))
        elif how == "ended":  # the end itself is already too late
            changed.append(replace(permit, valid_until=NOW))
    verdict = engine.evaluate(
        inputs(intent(side=side, quantity=str(quantity)), permits=changed, held=D(held), closing=D(closing),
               exposures={INSTRUMENT: engine.Exposure(position=D(held) * 100)})
    )  # fmt: skip
    refused = failed(verdict) & {"connector_in_force", "legal_rule_in_force"}
    against = held > 0 if side == "SELL" else held < 0
    if against and quantity + closing <= abs(held):
        assert not refused
    else:
        assert refused == {"legal_rule_in_force" if ":" in subject else "connector_in_force"}
        assert models.ReasonCode.INELIGIBLE in verdict.reason_codes


# After the end date ----------------------------------------------------------------------


@pytest.mark.req("V3-11.02")
@settings(max_examples=200, deadline=None)
@given(
    held=st.integers(min_value=-500, max_value=500),
    closing=st.integers(min_value=0, max_value=500),
    quantity=st.integers(min_value=1, max_value=600),
    side=st.sampled_from(["BUY", "SELL"]),
)
def test_past_its_end_date_a_mandate_covers_an_order_that_only_reduces_and_no_other(
    held: int, closing: int, quantity: int, side: str
) -> None:
    ended = replace(MANDATE, expires_at=NOW)
    order = bot_intent(side=side, quantity=str(quantity))
    verdict = engine.evaluate(inputs(order, mandate=ended, held=D(held), closing=D(closing)))
    left = held + (quantity + closing) * (1 if side == "BUY" else -1)
    reduces = abs(left) < abs(held) and left * held >= 0
    assert ("mandate_not_expired" in failed(verdict)) is not reduces
    [check] = [c for c in verdict.checks if c.name == "mandate_not_expired"]
    assert (check.observed == engine.ENDED_ONLY_REDUCES) is reduces
    assert engine.mandate_ended(ended, NOW, way_out=reduces) == (
        None if reduces else models.ReasonCode.EXPIRED
    )


@pytest.mark.req("V3-11.02")
def test_the_way_out_after_the_end_date_is_only_the_mandates_own() -> None:
    ended = replace(MANDATE, expires_at=NOW)
    sell = bot_intent(side="SELL", quantity="10")
    assert engine.evaluate(inputs(sell, mandate=ended, held=D(10))).approved
    for check, mandate in {
        "mandate_approved": replace(ended, status="REVOKED"),
        "mandate_scope": replace(ended, instrument_ids=frozenset({new_id("instrument")})),
        "mandate_time_window": replace(ended, time_windows=("Sat-Sun 09:15-15:30 Asia/Kolkata",)),
    }.items():
        assert failed(engine.evaluate(inputs(sell, mandate=mandate, held=D(10)))) == {check}
    for status in ("REVOKED", "PROPOSED"):
        why = engine.mandate_ended(replace(ended, status=status), NOW, way_out=True)
        assert why == models.ReasonCode.INELIGIBLE
    # Within its dates a decision says nothing about the end.
    [check] = [c for c in engine.evaluate(inputs(sell, mandate=MANDATE, held=D(10))).checks
               if c.name == "mandate_not_expired"]  # fmt: skip
    assert check.passed and check.observed is None
