"""AT-22, the cost model: judged on held-out orders and approved by people before it is used."""

from __future__ import annotations

from decimal import Decimal

import pytest

from .._cost_desk import ENOUGH, NEW, OLD, Desk, purchase_bps
from .._platform import Workspace
from ..services.research import STAND_IN_SCHEDULE


@pytest.mark.scenario("AT-22.07")
@pytest.mark.req("V3-28.11")
async def test_a_cost_model_is_used_after_a_holdout_and_an_approval(
    organisation: Workspace,
) -> None:
    desk, ws = Desk(organisation), organisation
    await desk.venue_charges(purchase_bps(STAND_IN_SCHEDULE))
    await desk.buys()
    calibration = await desk.calibrate()
    assert calibration["status"] == "PROPOSED" and calibration["observations"] == ENOUGH
    # Not without a person's approval of the comparison, and not without later orders.
    assert (await desk.propose(calibration)).status_code == 409
    await desk.approve(calibration)
    assert (await desk.propose(calibration)).status_code == 422
    assert await desk.priced_with() == {OLD}

    await desk.buys()
    change = (await desk.propose(calibration)).json()
    held_out = change["holdout"]
    assert held_out["observations"] == ENOUGH, "only the orders made after the calibration"
    assert abs(Decimal(held_out["target_error_bps"])) < abs(Decimal(held_out["current_error_bps"]))
    assert await desk.priced_with() == {OLD}, "proposed is not approved"
    promoted = await desk.step(change, "PROMOTE", ws.admin, canary_percent=50)
    assert promoted.status_code == 200, promoted.text
    assert NEW in await desk.priced_with(16)
