"""AT-05.13 for futures and options: what a person sees before an order in one."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import pytest

from .._browser import expect
from .._contracts import LOT, Desk

D = Decimal


@pytest.mark.at("AT-05")
@pytest.mark.scenario("AT-05.13")
@pytest.mark.req("V3-13.08", "V3-02.03", "V3-02.04")
async def test_the_web_app_shows_the_chain_and_the_largest_loss_before_the_order(
    site: Any, organisation: Any
) -> None:
    """From the page of the index to an option of its chain, and to the review of an order in
    it: the most it can lose stands there before the button that places it."""
    desk = await Desk(organisation).open()
    page = await site.signed_in(desk.who, f"/markets/{desk.under}")
    calls = page.get_by_role("table", name="Calls by strike")
    await expect(calls).to_be_visible()
    await expect(calls.get_by_role("columnheader", name="Theta")).to_be_visible()
    first = calls.get_by_role("link").first
    name = (await first.inner_text()).split()[0]
    await first.click()
    await expect(page.get_by_role("link", name="See all futures and options")).to_be_visible()
    await expect(page.get_by_text(name).first).to_be_visible()
    lowest = min(desk.chain["rows"], key=lambda r: D(r["strike"]))["call"]["instrument_id"]
    await page.goto(f"/trade?instrument={lowest}")
    await page.get_by_label("Quantity").fill(str(LOT))
    await page.get_by_label(re.compile("Limit price")).fill((await desk.quote(lowest))["ask"])
    await page.get_by_role("button", name="Review order").click()
    review = page.get_by_role("dialog", name="Review your order")
    await expect(review.get_by_text("The most this order can lose")).to_be_visible()
    await expect(review.get_by_text("an assumption of this simulation")).to_be_visible()
    assert site.complaints == []
