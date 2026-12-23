"""AT-19, Passport: key rotation, and a stale input that stays visible.

VORO, the Passport service and the control service run together on a real PostgreSQL. The
Passport service is restarted with a rotated key file, as an operator would do it.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import pytest
from aadhi_passport.keys import KeyRing, rotate_key_file
from aadhi_passport.verifier import verify_manifest

pytestmark = [pytest.mark.at("AT-19"), pytest.mark.req("V3-27.01", "V3-28.08")]


async def decide(platform: Any, ws: Any, **fields: Any) -> str:
    research = await platform.service("research", ws.tenant_id)
    answer = await platform.call("submitOpportunity", research, json=await ws.opportunity(**fields))
    return str(answer["candidate"]["decision_id"])


async def export(platform: Any, ws: Any, decision: str) -> dict[str, Any]:
    made = await platform.call(
        "createPassportExport", ws.manager, decision_id=decision, json={"formats": ["JSON_MANIFEST"]}
    )  # fmt: skip
    manifest: dict[str, Any] = await platform.call(
        "downloadPassportExportFile", ws.manager, export_id=made["export_id"],
        export_format="JSON_MANIFEST",
    )  # fmt: skip
    return manifest


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


def wire(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")


def signers(manifest: dict[str, Any]) -> set[str]:
    return {event["signing_key_id"] for event in manifest["events"]}


@pytest.mark.scenario("AT-19.05")
async def test_old_passports_verify_after_a_rotation_and_new_ones_use_the_new_key(
    platform: Any, organisation: Any
) -> None:
    """A Passport is exported, the key file is rotated, one more is made before the service
    restarts, and it restarts. Both old exports still verify with the published keys, a new decision is signed by the new key only,
    and the old key signs nothing more."""
    old = await decide(platform, organisation)
    before = await export(platform, organisation, old)
    [first_key] = signers(before)

    rotated = rotate_key_file(platform.passport_keys)
    await asyncio.sleep(1.1)  # past the second in which the file was written
    between = await export(platform, organisation, await decide(platform, organisation))
    assert signers(between) == {first_key}, "the running service still has the old file"
    await platform.restart_passport(rotated)
    new = await decide(platform, organisation)
    after = await export(platform, organisation, new)
    [second_key] = signers(after)
    assert second_key != first_key

    published = await platform.call("listPassportKeys", None)
    states = {key["key_id"]: key["status"] for key in published["items"]}
    assert states[first_key] == "RETIRED"
    assert [key for key, status in states.items() if status == "ACTIVE"] == [second_key]
    assert "private" not in str(published).lower()
    ring = KeyRing.from_wire(published)
    for manifest in (before, between, after, await export(platform, organisation, old)):
        assert verify_manifest(manifest, ring)["status"] == "VALID"
        checked = await platform.call("verifyPassportManifest", organisation.manager, json=manifest)
        assert checked["valid"] is True
    assert signers(await export(platform, organisation, old)) == {first_key}, "not signed again"

    # Without the new key a new Passport proves nothing.
    only_old = KeyRing.from_wire({"items": [k for k in published["items"] if k["key_id"] == first_key]})  # fmt: skip
    assert verify_manifest(after, only_old)["valid"] is False


@pytest.mark.scenario("AT-19.06")
async def test_a_stale_input_is_recorded_as_stale(platform: Any, organisation: Any) -> None:
    """Prices stop and a candidate comes two minutes later. It is refused, and its signed
    Passport holds the old quote's own time, says it was stale and gives that as the
    reason. A candidate from before says its quote was not stale."""
    fresh = await export(platform, organisation, await decide(platform, organisation))
    submission = await organisation.opportunity()
    platform.feed.silent.add(organisation.instrument)
    platform.advance(minutes=2)
    now = platform.market_clock()
    asked = await platform.call(
        "getQuotes", organisation.manager, params={"instrument_ids": organisation.instrument}
    )
    [quote] = asked["items"]
    assert quote["stale"] is True and now - moment(quote["as_of"]) >= timedelta(minutes=2)
    times = {"observation_time": wire(now), "expiry_time": wire(now + timedelta(minutes=5))}
    research = await platform.service("research", organisation.tenant_id)
    answer = await platform.call("submitOpportunity", research, json={**submission, **times})
    stale = await export(platform, organisation, answer["candidate"]["decision_id"])
    ring = KeyRing.from_wire(await platform.call("listPassportKeys", None))
    assert verify_manifest(stale, ring)["status"] == "VALID"

    def admitted(manifest: dict[str, Any]) -> dict[str, Any]:
        return next(e["payload"] for e in manifest["events"] if e["event_type"] == "CANDIDATE_ADMITTED")  # fmt: skip

    recorded = admitted(stale)
    assert recorded["liquidity_snapshot"]["stale"] is True
    assert moment(recorded["quote"]["as_of"]) == moment(quote["as_of"])
    decided = next(e["payload"] for e in stale["events"] if e["event_type"] == "DECISION_MADE")
    assert decided["decision_code"] != "APPROVED" and "STALE_DATA" in decided["reason_codes"]
    assert admitted(fresh)["liquidity_snapshot"]["stale"] is False
