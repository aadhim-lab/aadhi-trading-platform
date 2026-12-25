"""AT-19.14: every input VORO is given is a candidate on record or is counted with a reason."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

import pytest
from aadhi_sdk.ids import new_id

from .._platform import Caller, Platform, Workspace


async def _refused(p: Platform, who: Caller, body: dict[str, Any], status: int, **sent: Any) -> None:  # fmt: skip
    answer = await p.ask("submitOpportunity", who, json=body, **sent)
    assert answer.status_code == status, answer.text


@pytest.mark.scenario("AT-19.14")
@pytest.mark.req("V3-27.02")
async def test_what_came_in_adds_up_to_what_was_decided_and_what_was_refused(
    platform: Platform, organisation: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    p, ws, officer = platform, organisation, organisation.officer
    research = await p.service("research", ws.tenant_id)
    bots = await p.service("oms", ws.tenant_id)

    async def counts() -> dict[str, Any]:
        found: dict[str, Any] = await p.call("getOpportunityIntake", officer)
        assert found["simulated"] is True
        assert found["received"] == found["unfinished"] + sum(
            found[k] for k in ("admitted", "repeated", "duplicates", "refused")
        )
        assert found["refused"] == sum(r["inputs"] for r in found["refused_by_reason"])
        return found

    empty = await counts()
    assert (empty["received"], empty["since"], empty["reconciled"]) == (0, None, True)

    # Admitted, whatever VORO then says: proposed, declined, expired. Each is decided about
    # under an ID it was given before anything was worked out about it.
    first = await ws.opportunity(source_signal_id="signal-1")
    ideas = [first, await ws.opportunity(confidence="0.10"), await ws.opportunity(
        observation_time="2020-01-01T00:00:00Z", expiry_time="2020-01-01T00:05:00Z"
    )]  # fmt: skip
    same = {"headers": {"Idempotency-Key": "intake-the-same-request"}}
    made = [
        (await p.call("submitOpportunity", research, json=idea, **(same if idea is first else {})))[
            "candidate"
        ]
        for idea in ideas
    ]
    assert [c["decision_code"] for c in made] == ["PROPOSED", "NO_TRADE", "EXPIRED"]
    # The same request again, and the same signal in another request.
    await p.call("submitOpportunity", research, json=first, **same)
    await p.call("submitOpportunity", research, json=await ws.opportunity(source_signal_id="signal-1"))  # fmt: skip
    # Refused, each for a reason of its own.
    await _refused(p, research, {**first, "quantity": "2"}, 409, **same)
    await _refused(p, research, {**first, "quantity": "none"}, 422)
    second = await ws.opportunity(source_signal_id="signal-2")
    for service in ("data", "passport"):
        p.down.add(service)
        await _refused(p, research, second, 503)
        p.down.clear()
    terms = await p.call("getInstrument", ws.manager, instrument_id=ws.instrument)
    signal = {
        "account_id": ws.account, "strategy_version_id": new_id("strategy_version"),
        "instrument_id": ws.instrument, "venue_id": "PAPER",
        "asset_class": terms["asset_class"], "side": "BUY", "quantity": first["quantity"],
        "currency": terms["quote_currency"], "bar_time": first["observation_time"],
        "expiry_time": first["expiry_time"], "mode": "PAPER",
    }  # fmt: skip
    assert (await p.ask("submitSignal", bots, json=signal)).status_code == 422
    # What was refused because the record could not be signed is asked again and goes through.
    made.append((await p.call("submitOpportunity", research, json=second))["candidate"])

    # A caller that may not send an idea has not given one. Nor has another organisation.
    for stranger in (ws.manager, bots, await p.service("risk", ws.tenant_id)):
        await _refused(p, stranger, first, 403)
        await _refused(p, stranger, {**first, "quantity": "none"}, 422)
    other = await Workspace.create(p)
    theirs = await p.service("research", other.tenant_id)
    await p.call("submitOpportunity", theirs, json=first)

    found = await counts()
    assert {r["reason"]: r["inputs"] for r in found["refused_by_reason"]} == {
        "IDEMPOTENCY_CONFLICT": 1, "VALIDATION_FAILED": 1, "MARKET_DATA_UNAVAILABLE": 1,
        "PASSPORT_UNAVAILABLE": 1, "NO_TESTED_FORECAST": 1,
    }  # fmt: skip
    assert (found["admitted"], found["repeated"], found["duplicates"]) == (4, 1, 1)
    assert (found["unfinished"], found["reconciled"]) == (0, True)

    # The count agrees with the candidates people can read and with the signed records.
    listed = (await p.call("listOpportunities", officer))["items"]
    decisions = {c["decision_id"] for c in made}
    assert {c["decision_id"] for c in listed} == decisions and len(decisions) == 4
    admitted = p.sql(
        "SELECT decision_id FROM passport.passport_events "
        "WHERE tenant_id = %s AND event_type = 'CANDIDATE_ADMITTED' AND sequence = 0",
        [ws.tenant_id],
    )
    assert sorted(d for (d,) in admitted) == sorted(decisions)
    assert found["candidates_on_record"] == 4

    # The candidate is stored and the word of it is lost: admitted, and not refused as well.
    store = p.apps["research"].state.voro._store
    complete = store.complete

    async def lost(*args: Any, **more: Any) -> Any:
        await complete(*args, **more)
        raise ConnectionError("the database went away after it had stored the candidate")

    with monkeypatch.context() as patch:
        patch.setattr(store, "complete", lost)
        await _refused(p, research, await ws.opportunity(), 500)
    found = await counts()
    assert (found["admitted"], found["refused"], found["reconciled"]) == (5, 5, True)

    # An input that is cut off midway shows, and stays visible.
    async def stopped(*_: Any, **__: Any) -> Any:
        raise asyncio.CancelledError

    voro = p.apps["research"].state.voro
    with monkeypatch.context() as patch:
        patch.setattr(voro, "evaluate", stopped)
        with suppress(asyncio.CancelledError):
            await p.ask("submitOpportunity", research, json=await ws.opportunity())
    cut = await counts()
    assert (cut["received"], cut["unfinished"]) == (found["received"] + 1, 1)
    assert cut["admitted"] == cut["candidates_on_record"] == 5 and cut["reconciled"] is False
    assert (await p.ask("getOpportunityIntake", ws.manager)).status_code == 403
