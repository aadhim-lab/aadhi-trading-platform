"""AT-28, learning: a cost model changes only on held-out evidence and by signed human steps.

The orders are real orders of this platform. The simulated venue is told to charge more than
the cost model expects, as a venue does that raises its fees, and the model learns of it only
from what the fills cost. How a holdout is judged number by number is proved in
``services/research/tests/test_voro_model_changes.py``."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest
from aadhi_research.voro.costs import PAPER_SCHEDULE

from .._cost_desk import ENOUGH, NEW, OLD, Desk, purchase_bps
from .._platform import SERVICES, Workspace
from ..services.research import STAND_IN_SCHEDULE

pytestmark = pytest.mark.at("AT-28")


@pytest.fixture
async def desk(organisation: Workspace) -> Desk:
    return Desk(organisation)


@pytest.mark.scenario("AT-28.01")
@pytest.mark.req("V3-31.03", "V3-28.11")
async def test_a_model_is_judged_on_orders_that_its_calibration_never_saw(desk: Desk) -> None:
    gap = purchase_bps(STAND_IN_SCHEDULE) - purchase_bps(PAPER_SCHEDULE)
    await desk.venue_charges(purchase_bps(STAND_IN_SCHEDULE))
    await desk.buys()
    calibration = await desk.calibrate()
    await desk.approve(calibration)
    assert calibration["observations"] == ENOUGH

    # The orders it was calibrated on prove nothing for it: without later ones it is refused.
    alone = await desk.propose(calibration)
    assert alone.status_code == 422 and alone.json()["reason_codes"] == ["HOLDOUT_TOO_SMALL"]
    assert (await desk.p.call("listModelChanges", desk.ws.officer))["items"] == []

    await desk.buys()
    change = (await desk.propose(calibration)).json()
    held_out = change["holdout"]
    assert held_out["passes"] is True and held_out["observations"] == ENOUGH
    assert datetime.fromisoformat(held_out["from"]) == datetime.fromisoformat(
        calibration["window_to"]
    )
    # In basis points: the old version is off by what the venue charges more, the new is not.
    assert abs(Decimal(held_out["current_error_bps"]) - gap) < Decimal("0.2")
    assert abs(Decimal(held_out["target_error_bps"])) < Decimal("0.2")


@pytest.mark.scenario("AT-28.01")
@pytest.mark.req("V3-31.03")
async def test_a_version_that_later_orders_do_not_support_is_refused(desk: Desk) -> None:
    """The venue takes its higher charge back after the calibration."""
    await desk.venue_charges(purchase_bps(STAND_IN_SCHEDULE))
    await desk.buys()
    calibration = await desk.calibrate()
    await desk.approve(calibration)
    await desk.venue_charges(purchase_bps(PAPER_SCHEDULE))
    await desk.buys()
    refused = await desk.propose(calibration)
    assert refused.status_code == 422 and refused.json()["reason_codes"] == ["HOLDOUT_NOT_BETTER"]
    assert await desk.priced_with() == {OLD}


@pytest.mark.scenario("AT-28.02")
@pytest.mark.req("V3-31.03", "V3-28.11")
async def test_a_version_prices_nothing_before_two_people_have_signed_for_it(desk: Desk) -> None:
    ws, p = desk.ws, desk.p
    await desk.venue_charges(purchase_bps(STAND_IN_SCHEDULE))
    await desk.buys()
    calibration = await desk.calibrate()
    await desk.buys()
    unapproved = await desk.propose(calibration)
    assert unapproved.status_code == 409 and "approved" in unapproved.json()["detail"]
    await desk.approve(calibration)
    change = (await desk.propose(calibration)).json()
    assert await desk.priced_with() == {OLD}, "a proposal prices nothing"

    own = await desk.step(change, "PROMOTE", ws.officer, canary_percent=50)
    assert own.status_code == 409, "who proposed it does not promote it"
    assert (await desk.step(change, "PROMOTE", ws.manager, canary_percent=50)).status_code == 403
    assert await desk.priced_with() == {OLD}
    # A step that cannot be signed did not happen.
    p.down.add("passport")
    assert (await desk.step(change, "PROMOTE", ws.admin, canary_percent=50)).status_code == 503
    p.down.discard("passport")
    assert await desk.priced_with() == {OLD}

    promoted = await desk.step(change, "PROMOTE", ws.admin, canary_percent=50)
    assert promoted.json()["status"] == "CANARY"
    assert await desk.priced_with(16) == {OLD, NEW}, "one half of the ideas"
    assert (await desk.step(change, "COMPLETE", ws.admin)).status_code == 409, "a day has to pass"
    p.advance(hours=24, minutes=1)
    assert (await desk.step(change, "COMPLETE", ws.admin)).json()["status"] == "ACTIVE"
    assert await desk.priced_with() == {NEW}

    # The approval is a signed record, with who did what and on which evidence.
    record = await p.call("getModelChangeRecord", ws.officer, record_id=change["record_id"])
    steps = [e["payload"] for e in record["events"]]
    assert [s["action"] for s in steps] == ["PROPOSED", "PROMOTED", "COMPLETED"]
    assert [s["actor"] for s in steps] == [ws.officer.user_id, ws.admin.user_id, ws.admin.user_id]
    assert all(s["to_version"] == NEW and s["calibration_id"] == calibration["calibration_id"] for s in steps)  # fmt: skip
    assert steps[0]["holdout"] == change["holdout"]
    assert all(e["signature"] and e["simulated"] for e in record["events"])


@pytest.mark.scenario("AT-28.03")
@pytest.mark.req("V3-31.03", "V3-28.11")
async def test_drift_is_found_and_a_model_goes_back_at_once(desk: Desk) -> None:
    ws = desk.ws
    # The venue charges what the model expects: no drift.
    await desk.venue_charges(purchase_bps(PAPER_SCHEDULE))
    await desk.buys()
    quiet = await desk.calibrate()
    assert (quiet["drift"], quiet["drift_reasons"]) == ("WITHIN_RANGE", []), quiet
    desk.p.advance(hours=1)

    # It charges more. The same comparison says so, with the direction and the size.
    calibration, change = await desk.ready()
    assert (calibration["drift"], calibration["drift_reasons"]) == ("DRIFT", ["MODEL_TOO_LOW"])
    assert calibration["version"] == quiet["version"] + 1 and calibration["cost_model_version"] == OLD  # fmt: skip
    found = calibration["explicit_error_bps"]
    assert Decimal(0) < Decimal(found["low"]) <= Decimal(found["mean"]) <= Decimal(found["high"])

    await desk.step(change, "PROMOTE", ws.admin, canary_percent=50)
    desk.p.advance(hours=24, minutes=1)
    await desk.step(change, "COMPLETE", ws.admin)
    assert await desk.priced_with() == {NEW}
    # One person is enough to go back, and it holds from the next idea on.
    back = await desk.step(change, "ROLL_BACK", ws.officer, note="The venue took it back.")
    assert back.json()["status"] == "ROLLED_BACK"
    assert await desk.priced_with(8) == {OLD}
    record = await desk.p.call("getModelChangeRecord", ws.officer, record_id=change["record_id"])
    assert record["events"][-1]["payload"]["action"] == "ROLLED_BACK"
    assert (await desk.step(change, "PROMOTE", ws.admin, canary_percent=10)).status_code == 409


@pytest.mark.scenario("AT-28.04")
@pytest.mark.req("V3-31.03", "V3-28.11")
async def test_no_model_changes_without_a_person(desk: Desk) -> None:
    ws, p = desk.ws, desk.p
    calibration, change = await desk.ready()
    assert calibration["drift"] == "DRIFT"

    # Every service of the platform, with its own identity, may take none of the steps.
    for name in SERVICES:
        service = await p.service(name, ws.tenant_id)
        assert (await desk.propose(calibration, service)).status_code == 403, name
        for action in ("PROMOTE", "COMPLETE", "REJECT", "ROLL_BACK"):
            refused = await desk.step(change, action, service, canary_percent=50)
            assert refused.status_code == 403, (name, action)
        decided = await p.ask(
            "decideCostCalibration", service, calibration_id=calibration["calibration_id"],
            json={"decision": "APPROVE"},
        )  # fmt: skip
        assert decided.status_code == 403, name

    # Known drift, an open proposal, more orders and two days change nothing by themselves.
    for _ in range(4):
        await desk.buys(4)
        p.advance(hours=12)
        await p.deliver()
    assert await desk.priced_with() == {OLD}
    [still] = (await p.call("listModelChanges", ws.officer))["items"]
    assert still == change
