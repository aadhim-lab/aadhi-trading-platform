"""AT-06, what protects the money in an account from the approval to the books: authority
that cannot be changed once given, limits that are replaced and never rewritten, the stop,
and books that agree with the venue. Everything here is simulated."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import operations
from aadhi_risk.testing import limits
from aadhi_sdk.ids import new_id

LIFT = {"approval_note": "Checked and reconciled.", "reconciliation_confirmed": True}
GIVEN = ("terms", "terms_hash", "version", "proposed_by", "approved_by", "approved_at")


async def mandate(platform: Any, ws: Any, mandate_id: str) -> dict[str, Any]:
    items = (await platform.call("listMandates", ws.officer))["items"]
    found: dict[str, Any] = next(m for m in items if m["mandate_id"] == mandate_id)
    return found


@pytest.mark.at("AT-06")
@pytest.mark.req("V3-26.10", "V3-11.02", "V3-11.01")
@pytest.mark.scenario("AT-06.13")
async def test_authority_and_limits_once_given_are_never_changed(
    platform: Any, organisation: Any
) -> None:
    """A mandate is approved, used, halted, resumed and revoked. Its terms, their hash and
    who approved them are the same at every step, no operation can change them, and more
    capital takes a new mandate and a new approval. New limits are a new version: the old
    one stays as it was, and each decision names the version it was made under. At the end
    the books hold what the venue filled."""
    ws, p = organisation, platform
    assert {
        o.operation_id for o in operations.OPERATIONS if o.method != "GET" and "/mandates" in o.path
    } == {"createMandate", "approveMandate", "revokeMandate"}

    strategy, sample = new_id("strategy_version"), await ws.intent()
    needed = Decimal(sample["limit_price"]) * Decimal(sample["quantity"])
    terms = {
        "account_id": ws.account, "strategy_version_ids": [strategy],
        "instrument_ids": [ws.instrument], "venue_ids": ["PAPER"], "mode": "PAPER",
        "max_capital": {"amount": str((needed * Decimal("1.5")).quantize(Decimal(1))), "currency": "INR"},
        "max_loss": {"amount": "100", "currency": "INR"},
        "expires_at": (p.market_clock() + timedelta(hours=1)).isoformat(),
    }  # fmt: skip
    made = await p.call("createMandate", ws.manager, json=terms)
    chosen = {"mandate_id": made["mandate_id"]}
    await p.call("approveMandate", ws.officer, **chosen)
    given = await mandate(p, ws, **chosen)
    assert given["status"] == "APPROVED" and given["approved_by"] == ws.officer.user_id
    assert given["terms_hash"] == made["terms_hash"], "what was approved is what was proposed"

    async def unchanged(status: str) -> None:
        now = await mandate(p, ws, **chosen)
        assert now["status"] == status
        assert {k: now[k] for k in GIVEN} == {k: given[k] for k in GIVEN}

    acting = {"source": "BOT", "bot_id": new_id("bot"), "strategy_version_id": strategy, **chosen}
    first = await ws.reserve(**acting)
    assert first["outcome"] == "APPROVED", first["checks"]
    assert (await ws.reserve(**acting))["outcome"] == "REJECTED", "the capital is used up"
    assert (await p.ask("approveMandate", ws.officer, **chosen)).status_code == 409
    await unchanged("APPROVED")
    more = {**terms, "max_capital": {"amount": "90000", "currency": "INR"}}
    wider = (await p.call("createMandate", ws.manager, json=more))["mandate_id"]
    assert wider != made["mandate_id"]
    assert (await p.ask("approveMandate", ws.manager, mandate_id=wider)).status_code == 403
    assert (await ws.reserve(**{**acting, "mandate_id": wider}))["outcome"] == "REJECTED"
    await unchanged("APPROVED")

    def policies() -> list[tuple[Any, ...]]:
        return list(
            p.sql(
                "SELECT version, policy_id, limits::text, created_by, effective_from "
                "FROM risk.risk_policies WHERE account_id = %s ORDER BY version",
                [ws.account],
            )
        )

    before = policies()
    assert first["policy_version"] == before[-1][0] == 1
    tight = limits(max_order_notional=str((needed / 2).quantize(Decimal(1))))
    stale = await p.ask(
        "updateRiskPolicy", ws.officer, account_id=ws.account, json=tight,
        headers={"If-Match": '"0"'},
    )  # fmt: skip
    assert stale.status_code == 412 and policies() == before
    await p.call(
        "updateRiskPolicy", ws.officer, account_id=ws.account, json=tight,
        headers={"If-Match": '"1"'},
    )  # fmt: skip
    after = policies()
    assert after[:-1] == before and after[-1][0] == 2
    second = await ws.reserve()
    assert (second["outcome"], second["policy_version"]) == ("REJECTED", 2)

    filled = await p.call("submitOrder", ws.manager, json=await ws.order(quantity=(await p.call(
        "getInstrument", ws.manager, instrument_id=ws.instrument))["min_quantity"]))  # fmt: skip
    assert filled["state"] == "FILLED", filled["reason_codes"]
    halt = await ws.halt(ws.manager)
    refused = await ws.reserve(**acting)
    assert refused["outcome"] == "REJECTED" and "HALTED" in refused["reason_codes"]
    await unchanged("APPROVED")
    await p.call("resumeHalt", ws.officer, halt_id=halt["halt_id"], json=LIFT)
    await p.call("revokeMandate", ws.manager, **chosen)
    await unchanged("REVOKED")
    assert (await ws.reserve(**acting))["outcome"] == "REJECTED"

    await p.deliver()
    [position] = (await p.call("listPositions", ws.manager, account_id=ws.account))["items"]
    assert Decimal(position["quantity"]) == Decimal(filled["filled_quantity"]) > 0
    checked = (
        await p.call("listOrderReconciliations", ws.manager, account_id=ws.account)
    )["items"]  # fmt: skip
    assert [(c["order_id"], c["status"]) for c in checked] == [(filled["order_id"], "RECONCILED")]
