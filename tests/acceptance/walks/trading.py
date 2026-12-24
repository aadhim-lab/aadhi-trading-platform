"""Orders and what they cost."""

from __future__ import annotations

from decimal import Decimal

from .._platform import Workspace
from . import Walk


async def walk(ws: Workspace) -> None:
    p, who = ws.platform, ws.manager
    assert (await p.call("previewOrder", who, json=await ws.order()))["would_be_accepted"]
    filled = await p.call("submitOrder", who, json=await ws.order())
    assert filled["state"] == "FILLED", filled
    ws.own(
        filled["order_id"], filled["risk_decision_id"], filled["intent"]["intent_id"],
        filled["intent"]["decision_id"], *(f["fill_id"] for f in filled["fills"]),
    )  # fmt: skip
    await p.call("listOrders", who)
    await p.call("getOrder", who, order_id=filled["order_id"])
    await p.deliver()
    await p.call("getOrderTca", who, order_id=filled["order_id"])
    for name in ("listOrderTca", "getTcaSummary"):
        await p.call(name, who, params={"account_id": ws.account})
    oms = await p.service("oms", ws.tenant_id)
    heard = next(
        body for _, body in p.deliveries["tca"]
        if body["events"][0]["tenant_id"] == ws.tenant_id
        and body["events"][0]["event_type"] == "trade.fill/v1"
    )  # fmt: skip
    again = await p.call("applyTcaEvents", oms, json=heard)
    assert again["applied"] == 0, again
    old, cancelled, still = [await ws.resting_order() for _ in range(3)]
    changed = await p.call(
        "replaceOrder", who, order_id=old["order_id"],
        json={"quantity": str(2 * Decimal(old["intent"]["quantity"]))},
    )  # fmt: skip
    ws.own(changed["order_id"], changed["intent"]["intent_id"], changed["intent"]["decision_id"])
    await p.call("cancelOrder", who, order_id=cancelled["order_id"])
    ws.twins |= {old["order_id"]: still["order_id"], cancelled["order_id"]: still["order_id"]}


WALK = Walk(
    order=70,
    run=walk,
    everyone={"listOrders"},
    keeps_own_copy={"applyTcaEvents"},
    carries_tenant={"applyTcaEvents"},
    empty_for_services={"listOrderTca", "getTcaSummary"},
)
