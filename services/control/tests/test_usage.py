"""Usage of a workspace, counted from events (ADR 0030)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk.ids import new_id

from .conftest import Person, World
from .test_alerts import deliver, order, refused

pytestmark = [pytest.mark.req("V3-06.21"), pytest.mark.at("AT-09")]

TODAY = datetime.now(UTC).date()


def used(world: World, person: Person, first: Any = TODAY, last: Any = None) -> Any:
    query = {"from": str(first), "to": str(last or TODAY + timedelta(days=1))}
    return world.client.get("/v1/usage", headers=person.auth, params=query)


def totals(response: Any) -> dict[str, int]:
    assert response.status_code == 200, response.text
    usage = models.Usage.model_validate(response.json())
    return {total.meter.value: total.quantity for total in usage.totals}


def test_each_event_counts_once_on_its_own_day_and_in_its_own_workspace(world: World) -> None:
    person, other = world.new_workspace("INDIVIDUAL"), world.new_workspace("INDIVIDUAL")
    account = new_id("account")
    first, second = refused(person, account, "RISK_LIMIT"), refused(person, account, "OK", outcome="APPROVED")  # fmt: skip
    before = refused(person, account, "RISK_LIMIT").model_copy(
        update={"event_time": datetime.now(UTC) - timedelta(days=3)}
    )
    for batch in ([first, second], [first], [second, before, second]):
        assert deliver(world, "risk", person.tenant_id, *batch).status_code == 200
    # A change of an order's state is not metered: its risk decision already was.
    deliver(world, "oms", person.tenant_id, order(person, account, new_id("order"), "ACKNOWLEDGED", 2))  # fmt: skip
    assert totals(used(world, person)) == {
        "ORDER_CHECKS": 2, "FILLS": 0, "BACKTESTS": 0, "IMPORTS": 0,
    }  # fmt: skip
    longer = used(world, person, TODAY - timedelta(days=5))
    assert totals(longer)["ORDER_CHECKS"] == 3
    assert [day["quantity"] for day in longer.json()["days"]] == [1, 2]
    assert totals(used(world, other))["ORDER_CHECKS"] == 0


def test_usage_is_for_oversight_roles_and_for_a_bounded_period(world: World) -> None:
    admin = world.new_workspace()
    trader = world.invite(admin, ["TRADER_OPERATOR"])
    assert used(world, admin).status_code == 200
    assert used(world, trader).status_code == 403
    assert used(world, admin, TODAY - timedelta(days=200)).status_code == 422
    assert used(world, admin, TODAY, TODAY - timedelta(days=1)).status_code == 422
    assert world.client.get("/v1/usage", headers=admin.auth).status_code == 422
