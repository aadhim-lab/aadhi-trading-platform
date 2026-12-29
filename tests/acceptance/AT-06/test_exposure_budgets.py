"""AT-06.21 to AT-06.24 and AT-06.26, budgets inside the exposure limit: a venue, a strategy, a kind of
market, a currency and the positions that move together may each take only their share of the
account's gross limit. The shares are checked by the risk service on the whole platform's own
path for an order, and never hold back an order that only gets out. Everything here is simulated."""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Any

import pytest
from aadhi_risk.testing import limits
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.at("AT-06"), pytest.mark.req("V3-11.04")]


def failed(decision: dict[str, Any]) -> set[str]:
    return {check["check"] for check in decision["checks"] if not check["passed"]}


@pytest.mark.scenario("AT-06.21")
async def test_a_venue_takes_no_more_than_its_share_of_the_exposure_limit(
    platform: Any, organisation: Any
) -> None:
    ws, p = organisation, platform
    bought = await p.call("submitOrder", ws.manager, json=await ws.order())
    ws.own(bought["order_id"], bought["intent"]["intent_id"], bought["intent"]["decision_id"])
    assert bought["state"] == "FILLED" and bought["simulated"] is True, bought
    await p.deliver()
    held = Decimal(bought["filled_quantity"]) * Decimal(bought["average_fill_price"]["amount"])

    # Another instrument of the same simulated venue, in the same currency.
    listed = await p.call("listInstruments", ws.manager, params={"venue": "SIM", "limit": 100})
    first = await p.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    other = next(
        i for i in listed["items"]
        if i["instrument_id"] != ws.instrument and i["asset_class"] == first["asset_class"]
        and i["quote_currency"] == first["quote_currency"] and i["status"] == "ACTIVE"
    )  # fmt: skip
    quote = (await p.call("getQuotes", ws.manager, params={"instrument_ids": other["instrument_id"]}))["items"][0]  # fmt: skip
    step = Decimal(other["min_quantity"])
    lots = (held / Decimal(quote["ask"]) / step).to_integral_value(ROUND_CEILING)
    as_large = {"instrument_id": other["instrument_id"], "limit_price": quote["ask"], "quantity": str(lots * step)}  # fmt: skip

    # With no budget set, the venue may take the whole limit.
    free = await ws.reserve(**as_large)
    assert free["outcome"] == "APPROVED", failed(free)
    assert not {c["check"] for c in free["checks"] if c["check"].endswith("_budget")}
    oms = await p.service("oms", ws.tenant_id)
    await p.call(
        "releaseRiskReservation", oms, reservation_id=free["reservation"]["reservation_id"],
        json={"reason": "CANCELED"},
    )  # fmt: skip

    # The venue's share is now one and a half times what is held: a second position as
    # large as the first does not fit.
    gross = Decimal(limits()["max_gross_exposure"]["amount"])
    share = (held * 150 / gross).quantize(Decimal("0.0001"), ROUND_CEILING)
    set_ = await p.call(
        "updateRiskPolicy", ws.officer, account_id=ws.account,
        json=limits(budgets={"max_venue_exposure_pct": str(share)}), headers={"If-Match": '"1"'},
    )  # fmt: skip
    assert Decimal(set_["budgets"]["max_venue_exposure_pct"]) == share and set_["version"] == 2

    refused = await ws.reserve(**as_large)
    assert refused["outcome"] == "REJECTED" and failed(refused) == {"venue_budget"}, refused
    assert refused["reason_codes"] == ["RISK_LIMIT"] and refused["policy_version"] == 2
    order = await p.call(
        "submitOrder", ws.manager,
        json=await ws.order(instrument_id=other["instrument_id"], quantity=as_large["quantity"]),
    )  # fmt: skip
    ws.own(order["order_id"], order["intent"]["intent_id"], order["intent"]["decision_id"])
    assert order["state"] == "RISK_REJECTED" and order["venue_order_id"] is None, order
    assert "RISK_LIMIT" in order["reason_codes"] and order["simulated"] is True

    # Getting out is never held back by a budget.
    sale = await ws.reserve(side="SELL", quantity=bought["filled_quantity"], limit_price=None, type="MARKET")  # fmt: skip
    assert sale["outcome"] == "APPROVED", failed(sale)
    await p.call(
        "releaseRiskReservation", oms, reservation_id=sale["reservation"]["reservation_id"],
        json={"reason": "CANCELED"},
    )  # fmt: skip

    # Only a new version of the policy changes the share.
    await p.call(
        "updateRiskPolicy", ws.officer, account_id=ws.account,
        json=limits(budgets={"max_venue_exposure_pct": "100"}), headers={"If-Match": '"2"'},
    )  # fmt: skip
    again = await ws.reserve(**as_large)
    assert again["outcome"] == "APPROVED" and again["policy_version"] == 3, failed(again)


CENT = Decimal("0.01")
GROSS = Decimal(limits()["max_gross_exposure"]["amount"])


def seen(decision: dict[str, Any], name: str) -> dict[str, Any]:
    """One check of a decision, which must be there once."""
    [check] = [c for c in decision["checks"] if c["check"] == name]
    return dict(check)


def part(amount: Decimal) -> str:
    """The share of the gross limit that ``amount`` is, in percent."""
    return str((amount * 100 / GROSS).quantize(Decimal("0.0001"), ROUND_CEILING))


async def buy(ws: Any, p: Any) -> Decimal:
    """Buy a little of the workspace's instrument and return what it cost."""
    bought = await p.call("submitOrder", ws.manager, json=await ws.order())
    ws.own(bought["order_id"], bought["intent"]["intent_id"], bought["intent"]["decision_id"])
    assert bought["state"] == "FILLED" and bought["simulated"] is True, bought
    await p.deliver()
    return Decimal(bought["filled_quantity"]) * Decimal(bought["average_fill_price"]["amount"])


async def as_large_as(ws: Any, p: Any, amount: Decimal, symbol: str) -> dict[str, str]:
    """An order in another simulated instrument worth at least ``amount``."""
    listed = await p.call("listInstruments", ws.manager, params={"q": symbol, "venue": "SIM"})
    [found] = [i for i in listed["items"] if i["symbol"] == symbol]
    chosen = {"instrument_ids": found["instrument_id"]}
    [quote] = (await p.call("getQuotes", ws.manager, params=chosen))["items"]
    step = Decimal(found["min_quantity"])
    lots = (amount / Decimal(quote["ask"]) / step).to_integral_value(ROUND_CEILING)
    return {
        "instrument_id": found["instrument_id"], "limit_price": quote["ask"],
        "quantity": str(lots * step),
    }  # fmt: skip


async def set_budgets(ws: Any, p: Any, version: int, budgets: dict[str, Any] | None) -> Any:
    changes: dict[str, Any] = {} if budgets is None else {"budgets": budgets}
    # A generated coin has a wild day now and then. That limit has its own test, test_jump.py.
    changes["max_volatility_ratio"] = "20"
    return await p.call(
        "updateRiskPolicy", ws.officer, account_id=ws.account, json=limits(**changes),
        headers={"If-Match": f'"{version}"'},
    )  # fmt: skip


@pytest.mark.scenario("AT-06.22")
async def test_a_strategy_takes_no_more_than_its_share(platform: Any, organisation: Any) -> None:
    ws, p = organisation, platform
    sample = await ws.intent()
    one = Decimal(sample["limit_price"]) * Decimal(sample["quantity"])
    first, second = new_id("strategy_version"), new_id("strategy_version")
    acting = {}
    for strategy in (first, second):
        made = await p.call("createMandate", ws.manager, json={
            "account_id": ws.account, "strategy_version_ids": [strategy],
            "instrument_ids": [ws.instrument], "venue_ids": ["PAPER"], "mode": "PAPER",
            "max_capital": {"amount": "90000", "currency": "INR"},
            "max_loss": {"amount": "1000", "currency": "INR"},
            "expires_at": (p.market_clock() + timedelta(hours=1)).isoformat(),
        })  # fmt: skip
        await p.call("approveMandate", ws.officer, mandate_id=made["mandate_id"])
        acting[strategy] = {
            "source": "BOT", "bot_id": new_id("bot"), "strategy_version_id": strategy,
            "mandate_id": made["mandate_id"],
        }  # fmt: skip
    # Two and a half orders for any strategy, one and a half for the second.
    await set_budgets(ws, p, 1, {
        "max_strategy_exposure_pct": part(one * Decimal("2.5")),
        "strategy_budgets": [{"strategy_version_id": second, "max_exposure_pct": part(one * Decimal("1.5"))}],
    })  # fmt: skip

    # One order filled and one pending: a third does not fit.
    oms = await p.service("oms", ws.tenant_id)
    filled = await ws.reserve(**acting[first])
    assert filled["outcome"] == "APPROVED", failed(filled)
    held = {"reservation_id": filled["reservation"]["reservation_id"]}
    await p.call("confirmRiskReservation", oms, **held, json={"intent_hash": filled["intent_hash"]})
    await p.call("releaseRiskReservation", oms, **held, json={
        "reason": "FILLED", "fill_quantity": filled["reservation"]["reserved_quantity"],
        "fill_price": sample["limit_price"], "venue_execution_id": new_id("fill"),
    })  # fmt: skip
    pending = await ws.reserve(**acting[first])
    assert pending["outcome"] == "APPROVED", failed(pending)
    refused = await ws.reserve(**acting[first])
    assert refused["outcome"] == "REJECTED" and failed(refused) == {"strategy_budget"}, refused
    assert refused["reason_codes"] == ["RISK_LIMIT"]

    # The second strategy has room of its own, and a smaller share.
    other = await ws.reserve(**acting[second])
    assert other["outcome"] == "APPROVED", failed(other)
    assert failed(await ws.reserve(**acting[second])) == {"strategy_budget"}
    # An order by hand belongs to no strategy.
    by_hand = await ws.reserve()
    assert by_hand["outcome"] == "APPROVED", failed(by_hand)
    assert "strategy_budget" not in {c["check"] for c in by_hand["checks"]}
    # With its purchases out of the way, since it may not trade with itself, a strategy that
    # has used its share can still sell.
    for waiting in (pending, other, by_hand):
        await p.call(
            "releaseRiskReservation", oms, json={"reason": "CANCELED"},
            reservation_id=waiting["reservation"]["reservation_id"],
        )  # fmt: skip
    out = await ws.reserve(**acting[first], side="SELL", limit_price=None, type="MARKET")
    assert out["outcome"] == "APPROVED", failed(out)


@pytest.mark.scenario("AT-06.23")
async def test_a_kind_of_market_and_a_currency_take_no_more_than_their_shares(
    platform: Any, organisation: Any
) -> None:
    ws, p = organisation, platform
    # Shares trade in their session only: go to a Monday, 10:30 in India.
    midnight = p.market_clock().replace(hour=0, minute=0, second=0, microsecond=0)
    monday = midnight + timedelta(days=(7 - midnight.weekday()) or 7, hours=5)
    p.advance(seconds=(monday - p.market_clock()).total_seconds())
    held = await buy(ws, p)
    coin = await as_large_as(ws, p, held, "ETHINR")
    share = await as_large_as(ws, p, held, "SIMBANK")
    room = part(held * Decimal("1.5"))

    await set_budgets(ws, p, 1, {"max_asset_class_exposure_pct": room})
    refused = await ws.reserve(**coin)
    assert refused["outcome"] == "REJECTED" and failed(refused) == {"asset_class_budget"}, refused
    assert seen(refused, "asset_class_budget")["observed"].startswith("CRYPTO_SPOT ")
    # A share is another kind of market, with room of its own.
    allowed = await ws.reserve(**share)
    assert allowed["outcome"] == "APPROVED", failed(allowed)
    assert seen(allowed, "asset_class_budget")["observed"].startswith("EQUITY ")

    # Limits saved without a word about budgets keep the ones that are set.
    kept = await set_budgets(ws, p, 2, None)
    assert kept["version"] == 3 and kept["budgets"]["max_asset_class_exposure_pct"] == room
    assert failed(await ws.reserve(**coin)) == {"asset_class_budget"}

    # Both instruments are quoted in rupees, so together they are over that currency's share.
    await set_budgets(ws, p, 3, {"max_currency_exposure_pct": room})
    refused = await ws.reserve(**coin)
    assert refused["outcome"] == "REJECTED" and failed(refused) == {"currency_budget"}, refused
    assert seen(refused, "currency_budget")["observed"].startswith("INR ")
    out = await ws.reserve(side="SELL", limit_price=None, type="MARKET")
    assert out["outcome"] == "APPROVED", failed(out)

    await set_budgets(ws, p, 4, {})
    assert (await ws.reserve(**coin))["outcome"] == "APPROVED"


def moves_like(
    ws: Any, p: Any, monkeypatch: pytest.MonkeyPatch, twin: str, without_history: str = ""
) -> None:
    """The simulated coins move independently. From here on the market is one in which ``twin``
    has moved with the workspace's instrument every day."""
    real = p.feed.get_candles_page

    async def candles(instrument_id: str, *args: Any, **more: Any) -> Any:
        if instrument_id == without_history:
            return [], None
        if instrument_id != twin:
            return await real(instrument_id, *args, **more)
        items, following = await real(ws.instrument, *args, **more)
        own, _ = await real(instrument_id, *args, **more)
        scale = own[-1].close / items[-1].close  # the same moves, at the second coin's price
        return [
            c.model_copy(update={
                "instrument_id": instrument_id,
                **{n: (getattr(c, n) * scale).quantize(CENT) for n in ("open", "high", "low", "close")},
            })
            for c in items
        ], following  # fmt: skip

    monkeypatch.setattr(p.feed, "get_candles_page", candles, raising=False)


@pytest.mark.scenario("AT-06.24")
async def test_positions_that_move_together_share_one_part_of_the_limit(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, p = organisation, platform
    held = await buy(ws, p)
    twin, apart, new = [await as_large_as(ws, p, held, s) for s in ("ETHINR", "SOLINR", "XRPINR")]

    # The last one was only just listed.
    moves_like(ws, p, monkeypatch, twin["instrument_id"], without_history=new["instrument_id"])

    await set_budgets(ws, p, 1, {"max_correlated_exposure_pct": part(held * Decimal("1.5"))})
    refused = await ws.reserve(**twin)
    assert refused["outcome"] == "REJECTED" and failed(refused) == {"correlated_budget"}, refused
    assert Decimal(seen(refused, "correlated_budget")["observed"]) > held * Decimal("1.9")
    # One that goes its own way has the whole share to itself.
    free = await ws.reserve(**apart)
    assert free["outcome"] == "APPROVED", failed(free)
    # One that cannot be compared is counted with everything held.
    assert failed(await ws.reserve(**new)) == {"correlated_budget"}
    out = await ws.reserve(side="SELL", limit_price=None, type="MARKET")
    assert out["outcome"] == "APPROVED", failed(out)


async def filled(ws: Any, p: Any, price: str, **order: Any) -> None:
    """Take an order through risk to its fill, as the order manager does."""
    decision = await ws.reserve(**order)
    assert decision["outcome"] == "APPROVED", failed(decision)
    oms = await p.service("oms", ws.tenant_id)
    held = {"reservation_id": decision["reservation"]["reservation_id"]}
    await p.call("confirmRiskReservation", oms, **held, json={"intent_hash": decision["intent_hash"]})  # fmt: skip
    await p.call("releaseRiskReservation", oms, **held, json={
        "reason": "FILLED", "fill_quantity": decision["reservation"]["reserved_quantity"],
        "fill_price": price, "venue_execution_id": new_id("fill"),
    })  # fmt: skip


@pytest.mark.scenario("AT-06.26")
async def test_an_order_that_turns_a_position_round_is_held_to_the_budgets(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account is no larger after such an order than before it, only on the other side. The
    strategy that sends it, or the group it belongs to, is."""
    ws, p = organisation, platform
    sample = await ws.intent()
    price, quantity = sample["limit_price"], Decimal(sample["quantity"])
    one = Decimal(price) * quantity
    market: dict[str, Any] = {"limit_price": None, "type": "MARKET"}

    strategy = new_id("strategy_version")
    made = await p.call("createMandate", ws.manager, json={
        "account_id": ws.account, "strategy_version_ids": [strategy],
        "instrument_ids": [ws.instrument], "venue_ids": ["PAPER"], "mode": "PAPER",
        "max_capital": {"amount": "90000", "currency": "INR"},
        "max_loss": {"amount": "1000", "currency": "INR"},
        "expires_at": (p.market_clock() + timedelta(hours=1)).isoformat(),
    })  # fmt: skip
    await p.call("approveMandate", ws.officer, mandate_id=made["mandate_id"])
    bot = {"source": "BOT", "bot_id": new_id("bot"), "strategy_version_id": strategy,
           "mandate_id": made["mandate_id"]}  # fmt: skip

    # Two sold short by hand. The strategy may take one and a half.
    await filled(ws, p, price, side="SELL", quantity=str(quantity * 2), **market)
    await set_budgets(ws, p, 1, {"max_strategy_exposure_pct": part(one * Decimal("1.5"))})
    turned = await ws.reserve(**bot, quantity=str(quantity * 3))
    assert turned["outcome"] == "REJECTED" and failed(turned) == {"strategy_budget"}, turned
    assert turned["reason_codes"] == ["RISK_LIMIT"]
    # As much as the account is short only reduces, and passes.
    await filled(ws, p, price, **bot, quantity=str(quantity * 2))

    # Long one coin and short as much of another that moves with it: nothing, net.
    twin = await as_large_as(ws, p, one * 2, "ETHINR")
    moves_like(ws, p, monkeypatch, twin["instrument_id"])
    await filled(ws, p, price, quantity=str(quantity * 2))
    await filled(ws, p, twin["limit_price"], side="SELL", **(twin | market))
    await set_budgets(ws, p, 2, {"max_correlated_exposure_pct": part(one)})
    turned = await ws.reserve(side="SELL", quantity=str(quantity * 3), **market)
    assert turned["outcome"] == "REJECTED" and failed(turned) == {"correlated_budget"}, turned
    # Selling what is held leaves the other side of the hedge, and is still never refused.
    out = await ws.reserve(side="SELL", quantity=str(quantity * 2), **market)
    assert out["outcome"] == "APPROVED", failed(out)
    assert Decimal(seen(out, "correlated_budget")["observed"]) > one
