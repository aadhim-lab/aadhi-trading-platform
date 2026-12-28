"""AT-23, terminal: market depth, the option chain with its payoff, and what happens to a
contract or a share on the way (Version 3.0 sections 29.02 and 29.03)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal
from math import erf, exp, log, pi, sqrt
from typing import Any

import pytest

from .._browser import expect
from .._contracts import LOT, Desk
from .._platform import tradebook
from .test_web_screens import AXE, _violations

pytestmark = pytest.mark.at("AT-23")

D = Decimal


@pytest.mark.scenario("AT-23.03")
@pytest.mark.req("V3-29.02")
async def test_only_the_depth_the_feed_has_is_shown(site: Any, organisation: Any) -> None:
    """The feeds state the best price on each side and how much is on offer at it. The page
    shows exactly that and says that nothing further away is known. When a feed gives no
    sizes, the page says so and shows none."""
    ws, p = organisation, organisation.platform
    with p.market_standing_still():
        page = await site.signed_in(ws.manager, f"/markets/{ws.instrument}")
        main = page.get_by_role("main")
        await expect(main.get_by_text(re.compile("Prices further away are not in this feed"))).to_be_visible()  # fmt: skip
        [quote] = (await p.call("getQuotes", ws.manager, params={"instrument_ids": ws.instrument}))["items"]  # fmt: skip
        assert D(quote["bid"]) < D(quote["ask"]) and not {"bids", "asks", "depth", "levels"} & set(quote)  # fmt: skip
        sizes = main.get_by_text(re.compile(r"^Size [\d,.]+$"))
        await expect(sizes).to_have_count(2)
        shown = [D(text.removeprefix("Size ").replace(",", "")) for text in await sizes.all_inner_texts()]  # fmt: skip
        assert shown == [D(quote["bid_size"]), D(quote["ask_size"])]

    whole = p.feed.get_quotes

    async def without_sizes(ids: Sequence[str]) -> Any:
        return [q.model_copy(update={"bid_size": None, "ask_size": None}) for q in await whole(ids)]

    p.feed.get_quotes = without_sizes
    try:
        p.advance(seconds=30)
        await expect(main.get_by_text(re.compile("does not say how much is on offer"))).to_be_visible()  # fmt: skip
        await expect(sizes).to_have_count(0)
    finally:
        del p.feed.get_quotes
    assert site.complaints == []


def normal(x: float) -> float:
    return (1 + erf(x / sqrt(2))) / 2


def reference(kind: str, s: float, k: float, r: float, v: float, t: float) -> dict[str, float]:
    """Black and Scholes as the textbooks print it, written apart from the platform's own code."""
    d1 = (log(s / k) + (r + v * v / 2) * t) / (v * sqrt(t))
    d2 = d1 - v * sqrt(t)
    density, sign = exp(-d1 * d1 / 2) / sqrt(2 * pi), 1 if kind == "call" else -1
    discounted = k * exp(-r * t)
    return {
        "value": sign * (s * normal(sign * d1) - discounted * normal(sign * d2)),
        "delta": sign * normal(sign * d1),
        "gamma": density / (s * v * sqrt(t)),
        "theta": (-s * density * v / (2 * sqrt(t)) - sign * r * discounted * normal(sign * d2)) / 365,
        "vega": s * density * sqrt(t) / 100,
    }  # fmt: skip


@pytest.mark.scenario("AT-23.04")
@pytest.mark.req("V3-29.03")
def test_the_reference_gives_the_published_values() -> None:
    """The worked examples of J. C. Hull, "Options, Futures, and Other Derivatives": the
    price example (42, 40, 10%, 20%, half a year) and the Greeks example (49, 50, 5%, 20%,
    20 weeks)."""
    assert round(reference("call", 42, 40, 0.1, 0.2, 0.5)["value"], 2) == 4.76
    assert round(reference("put", 42, 40, 0.1, 0.2, 0.5)["value"], 2) == 0.81
    greeks = reference("call", 49, 50, 0.05, 0.2, 0.3846)
    assert round(greeks["delta"], 3) == 0.522 and round(greeks["gamma"], 3) == 0.066
    assert round(greeks["theta"] * 365, 2) == -4.31 and round(greeks["vega"] * 100, 1) == 12.1


@pytest.mark.scenario("AT-23.04")
@pytest.mark.req("V3-29.03", "V3-02.04")
async def test_the_chain_its_greeks_and_the_payoff_agree_with_golden_values(
    site: Any, organisation: Any
) -> None:
    """Every option of every expiry has the price and the Greeks of an independent
    calculation that is itself checked against published examples. The payoff of a call, a put
    and a future is what its terms say, its largest loss is the one risk states before the
    order, and the page shows the same figures."""
    desk = await Desk(organisation).open()
    p, who = desk.p, desk.who
    with p.market_standing_still():
        for expiry in desk.chain["expiries"]:
            chain = await p.call("getOptionChain", who, instrument_id=desk.under, params={"expiry": expiry["day"]})  # fmt: skip
            left = datetime.fromisoformat(chain["expiry"]) - datetime.fromisoformat(chain["as_of"])
            terms = (float(chain["interest_rate"]), float(chain["volatility"]), left.total_seconds() / 86400 / 365)  # fmt: skip
            assert len(chain["rows"]) == 17 and chain["simulated"] is True and chain["model"]
            for row in chain["rows"]:
                for kind in ("call", "put"):
                    leg = row[kind]
                    right = reference(kind, float(chain["underlying_price"]), float(row["strike"]), *terms)  # fmt: skip
                    name = (leg["symbol"], right, leg)
                    assert abs(float(leg["last"]) - max(right["value"], 0.05)) < 0.0251, name
                    assert float(leg["bid"]) <= float(leg["last"]) <= float(leg["ask"]), name
                    for greek in ("delta", "gamma", "theta", "vega"):
                        assert abs(float(leg[greek]) - right[greek]) < 2e-6, (greek, *name)

        middle = min(desk.chain["rows"], key=lambda r: abs(D(r["strike"]) - D(desk.chain["underlying_price"])))  # fmt: skip
        strike = D(middle["strike"])
        pays = {
            middle["call"]["instrument_id"]: lambda end: max(end - strike, D(0)),
            middle["put"]["instrument_id"]: lambda end: max(strike - end, D(0)),
            desk.chain["future_instrument_id"]: lambda end: end,
        }
        for contract, worth in pays.items():
            told = await p.call("getContractPayoff", who, instrument_id=contract)
            ask = D((await desk.quote(contract))["ask"])
            assert D(told["price"]) == ask and D(told["units"]) == LOT and told["simulated"] is True
            assert len(told["points"]) >= 7
            assert told["underlying_price"] == desk.chain["underlying_price"]
            for point in told["points"]:
                result = (worth(D(point["underlying_price"])) - ask) * LOT
                assert D(point["result"]["amount"]) == result
                assert result >= -D(told["largest_loss"]["amount"])
            assert (worth(D(told["break_even"])) - ask) * LOT == 0
            assert D(told["largest_loss"]["amount"]) == ask * LOT
            before_the_order = (await desk.preview("BUY", contract))["contract"]["largest_loss"]
            assert D(before_the_order["amount"]) == D(told["largest_loss"]["amount"])

        call = middle["call"]["instrument_id"]
        told = await p.call("getContractPayoff", who, instrument_id=call)
        page = await site.signed_in(who, f"/markets/{call}")
        table = page.get_by_role("table", name="Result of one lot by end price")
        await expect(table.get_by_role("row")).to_have_count(len(told["points"]) + 1)
        last = told["points"][-1]
        await expect(table.get_by_role("row").last).to_contain_text(f"{D(last['result']['amount']):,.2f}")  # fmt: skip
        await expect(page.get_by_text("Largest loss").locator("..")).to_contain_text(f"{D(told['largest_loss']['amount']):,.2f}")  # fmt: skip
        await expect(page.get_by_role("img", name=re.compile("Gain or loss of one lot"))).to_be_visible()  # fmt: skip
        await page.add_script_tag(path=str(AXE))
        assert await _violations(page) == []
        await page.goto(f"/markets/{desk.under}")
        await expect(page.get_by_text("Futures and options")).to_be_visible()
    assert site.complaints == []


@pytest.mark.scenario("AT-23.05")
@pytest.mark.req("V3-29.03", "V3-02.03", "V3-02.04", "V3-07.03", "V3-29.06")
async def test_a_contract_is_followed_to_its_end_and_a_share_through_its_split(
    site: Any, organisation: Any
) -> None:
    """Bought options are exercised or end worthless, a sold one is assigned, each at the
    published final price and in cash. The contract then is delisted: gone from the chain,
    closed on its page, and nothing of it is held. A split of a held share is recorded once,
    doubles the shares at the same cost, and is shown on the page of the share."""
    desk = await Desk(organisation).open()
    p, who = desk.p, desk.who
    rows = sorted(desk.chain["rows"], key=lambda r: D(r["strike"]))
    middle = min(rows, key=lambda r: abs(D(r["strike"]) - D(desk.chain["underlying_price"])))
    call, put = middle["call"]["instrument_id"], middle["put"]["instrument_id"]
    near, far = rows[0]["call"]["instrument_id"], rows[1]["call"]["instrument_id"]
    paid = {}
    for side, one in (("BUY", call), ("BUY", put), ("BUY", far), ("SELL", near)):
        order = await desk.trade(side, one)
        assert order["state"] == "FILLED", order
        paid[one] = D(order["average_fill_price"]["amount"])
    expected = {call: LOT, put: LOT, far: LOT, near: -LOT}
    assert await desk.held() == expected

    page = await site.signed_in(who, f"/markets/{call}")
    ended = page.get_by_role("main").get_by_text("Delisted", exact=True)
    payoff = page.get_by_text("What one lot comes to at its end")
    await expect(payoff).to_be_visible()
    await expect(ended).to_have_count(0)

    p.advance(seconds=(desk.end - p.market_clock()).total_seconds() + 60)
    await p.sign_in(who)
    await p.deliver()
    said = await p.call("listFinalSettlements", who, params={"instrument_ids": ",".join(expected)})
    final = {x["instrument_id"]: D(x["price"]) for x in said["items"]}
    end = D(said["items"][0]["underlying_price"])
    assert final == {
        call: max(end - D(middle["strike"]), D(0)), put: max(D(middle["strike"]) - end, D(0)),
        far: end - D(rows[1]["strike"]), near: end - D(rows[0]["strike"]),
    }  # fmt: skip
    assert min(final[call], final[put]) == 0 < max(final[call], final[put]), "one was worthless"
    assert final[near] > 0, "the sold option was assigned"
    assert await desk.held() == {}
    books = await p.call("getPortfolio", who, account_id=desk.account)
    made = sum((q * (final[one] - paid[one]) for one, q in expected.items()), D(0))
    [cash] = books["cash"]
    assert abs(D(cash["amount"]) - (D(500000) + made - D(books["fees_paid"]["amount"]))) <= D("0.05")  # fmt: skip

    now_open = await p.call("getOptionChain", who, instrument_id=desk.under)
    assert desk.chain["expiries"][0] not in now_open["expiries"] and now_open["rows"]
    assert (await p.call("getInstrument", who, instrument_id=call))["status"] == "DELISTED"
    page = await site.signed_in(who, f"/markets/{call}")
    await expect(page.get_by_role("main").get_by_text("Delisted", exact=True)).to_be_visible()
    await expect(page.get_by_text("What one lot comes to at its end")).to_have_count(0)

    ws = organisation
    job = await p.call(
        "createImport", who, file=tradebook(10),
        data={"account_id": ws.imported, "source": "ZERODHA_TRADEBOOK_CSV"},
    )  # fmt: skip
    await p.call("confirmImport", who, import_id=job["import_id"])
    await p.deliver()

    async def shares() -> dict[str, Any]:
        [position] = (await p.call("listPositions", who, account_id=ws.imported))["items"]
        return position  # type: ignore[no-any-return]

    before = await shares()
    await p.call(
        "recordCorporateAction", who,
        json={"instrument_id": before["instrument_id"], "type": "SPLIT", "ex_date": "2026-11-10",
              "ratio_new": 2, "ratio_old": 1},
    )  # fmt: skip
    await p.deliver()
    after = await shares()
    assert (D(before["quantity"]), D(after["quantity"])) == (10, 20)
    assert after["cost_basis"] == before["cost_basis"]
    await page.goto(f"/markets/{before['instrument_id']}")
    await expect(page.get_by_role("main").get_by_text("1 became 2")).to_be_visible()
    assert site.complaints == []
