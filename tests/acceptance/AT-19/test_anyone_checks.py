"""AT-19.16: somebody who has no account checks a record they were given, on the web."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from .._browser import expect


@pytest.mark.at("AT-19")
@pytest.mark.scenario("AT-19.16")
@pytest.mark.req("V3-27.06", "V3-27.16")
async def test_somebody_without_an_account_checks_a_record_they_were_given(
    site: Any, organisation: Any, tmp_path: Path
) -> None:
    """The owner of an order downloads its signed record. A stranger comes from the sign-in page
    to the checking page, chooses the file and is told that it is genuine, what was decided and
    what that does not prove. With one word changed it is called not genuine and nothing of it is
    shown. A file that is no record is refused in words."""
    ws, p = organisation, organisation.platform
    order = await p.call("submitOrder", ws.manager, json=await ws.order())
    decision = order["intent"]["decision_id"]
    owner = await site.signed_in(ws.manager, f"/decisions/{decision}")
    await owner.get_by_role("button", name="Make a copy").click()
    async with owner.expect_download() as waiting:
        await owner.get_by_role("link", name="Signed record (JSON)").click()
    genuine = tmp_path / "record.json"
    await (await waiting.value).save_as(genuine)

    page = await site.open("/sign-in")
    await page.get_by_role("link", name="Check that it is genuine").click()
    await expect(page.get_by_role("heading", name="Check a signed record")).to_be_visible()
    assert await page.context.cookies() == []
    file = page.get_by_label("Signed record (JSON file)")
    await file.set_input_files(genuine)
    await expect(page.get_by_text("This record is genuine")).to_be_visible()
    await expect(page.get_by_text(decision)).to_be_visible()
    await expect(page.get_by_text("Decision made")).to_be_visible()
    await expect(page.get_by_text("What this does not tell you")).to_be_visible()

    record = json.loads(genuine.read_text(encoding="utf-8"))
    side = record["events"][0]["payload"]["side"]
    record["events"][0]["payload"]["side"] = "SELL" if side == "BUY" else "BUY"
    altered = tmp_path / "altered.json"
    altered.write_text(json.dumps(record), encoding="utf-8")
    await file.set_input_files(altered)
    await expect(page.get_by_text("This record is not genuine")).to_be_visible()
    await expect(page.get_by_text("This record is genuine")).to_have_count(0)
    await expect(page.get_by_text(decision)).to_have_count(0)

    other = tmp_path / "other.json"
    other.write_text('{"hello": 1}', encoding="utf-8")
    await file.set_input_files(other)
    await expect(page.get_by_text(re.compile("This is not a signed record"))).to_be_visible()
    await expect(page.get_by_text("This record is not genuine")).to_have_count(0)
    assert site.complaints == []
