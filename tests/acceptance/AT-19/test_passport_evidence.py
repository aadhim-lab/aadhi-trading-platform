"""AT-19, Passport: every admitted candidate has traceable signed evidence.

One run through the Passport service as the other services will use it: candidates that
end approved, rejected, declined and expired; an export of each verified with nothing but
the public keys; and the same exports rejected once an event is changed, removed or moved.
The finer cases (key rotation, stale input, storage failure) are in
``services/passport/tests``. A pass for the group still needs the independent reviewer.
"""

from __future__ import annotations

import copy
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing
from aadhi_passport.main import create_app
from aadhi_passport.verifier import verify_manifest
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

# AT-19.01 is not claimed here: "before any intent is released" needs the order manager.
pytestmark = [
    pytest.mark.scenario("AT-19.02", "AT-19.03", "AT-19.04", "AT-19.08"),
    pytest.mark.req("V3-27.01", "V3-09.23", "V3-28.08"),
]

TENANT, ACCOUNT = new_id("tenant"), new_id("account")


class Tokens:
    async def verify(self, token: str) -> models.AccessTokenClaims:
        now = int(time.time())
        service = token == "service"
        return models.AccessTokenClaims.model_validate(
            {
                "iss": "control", "sub": new_id("user"), "aud": "aadhi", "exp": now + 300,
                "iat": now, "jti": "j", "tenant_id": TENANT, "mfa": True, "mode_ceiling": "PAPER",
                "roles": [] if service else ["COMPLIANCE_OFFICER"],
                "scopes": ["service:research", "service:risk", "service:oms", "service:ledger"] if service else [],
                "actor_type": "SERVICE" if service else "USER",
            }
        )  # fmt: skip


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def test_every_candidate_leaves_signed_evidence_that_detects_any_change() -> None:
    client = TestClient(create_app(token_verifier=Tokens()))
    counter = iter(range(10_000))

    def append(decision_id: str, event_type: str, payload: dict[str, Any]) -> None:
        response = client.post(
            "/internal/v1/passport/events",
            json={
                "decision_id": decision_id, "event_type": event_type,
                "event_time": stamp(datetime.now(UTC)), "payload": payload,
            },
            headers={"Authorization": "Bearer service", "Idempotency-Key": f"at19-request-{next(counter):06d}"},
        )  # fmt: skip
        assert response.status_code == 201, response.text

    def admit() -> str:
        now = datetime.now(UTC)
        decision_id = new_id("decision")
        append(
            decision_id,
            "CANDIDATE_ADMITTED",
            {
                "candidate_id": new_id("candidate"), "decision_id": decision_id, "tenant_id": TENANT,
                "account_scope": ACCOUNT, "strategy_version": "trend@1",
                "instrument_ids": [new_id("instrument")], "venue_ids": ["PAPER"],
                "observation_time": stamp(now), "expiry_time": stamp(now + timedelta(minutes=5)),
                "policy_version": "policy@1", "eligibility_status": "ELIGIBLE",
                "decision_code": "RECEIVED", "decision_reason": "OK", "candidate_hash": "a1" * 32,
                "trace_id": "at-19", "mode": "PAPER", "simulated": True,
            },
        )  # fmt: skip
        return decision_id

    outcomes = {
        "APPROVED": ["OK"],
        "REJECTED": ["RISK_LIMIT"],
        "NO_TRADE": ["COST_EXCEEDS_EDGE"],
        "EXPIRED": ["EXPIRED"],
    }
    keys = KeyRing.from_wire(client.get("/v1/passport/keys").json())
    reader = {"Authorization": "Bearer compliance"}
    for number, (code, reasons) in enumerate(outcomes.items()):
        decision_id = admit()
        if code == "APPROVED":
            now = datetime.now(UTC)
            append(
                decision_id,
                "RISK_DECIDED",
                {
                    "risk_decision_id": new_id("risk_decision"), "account_id": ACCOUNT,
                    "intent_id": new_id("intent"), "intent_hash": "b2" * 32, "outcome": "APPROVED",
                    "reason_codes": ["OK"], "checks": [], "policy_version": 1, "kill_epoch": 0,
                    "decided_at": stamp(now), "expires_at": stamp(now + timedelta(seconds=30)),
                    "mode": "PAPER", "simulated": True,
                },
            )  # fmt: skip
        append(decision_id, "DECISION_MADE", {"decision_code": code, "reason_codes": reasons})

        passport = client.get(f"/v1/decisions/{decision_id}/passport", headers=reader).json()
        assert (passport["decision_code"], passport["reason_codes"]) == (code, reasons)
        assert passport["simulated"] is True and passport["signature"]
        assert {a["field"] for a in passport["absences"]} == {
            k for k, v in passport.items() if v is None
        }

        export = client.post(
            f"/v1/decisions/{decision_id}/exports", json={"formats": ["JSON_MANIFEST"]},
            headers={**reader, "Idempotency-Key": f"at19-export-{number:08d}"},
        ).json()  # fmt: skip
        manifest = client.get(export["download_urls"]["JSON_MANIFEST"], headers=reader).json()
        assert verify_manifest(manifest, keys)["valid"], code

        changed = copy.deepcopy(manifest)
        changed["events"][-1]["payload"]["reason_codes"] = (
            ["OK"] if reasons != ["OK"] else ["HALTED"]
        )
        assert verify_manifest(changed, keys)["status"] == "TAMPERED"
        removed = copy.deepcopy(manifest)
        del removed["events"][0]
        assert verify_manifest(removed, keys)["status"] == "EVENT_MISSING"
        moved = copy.deepcopy(manifest)
        moved["events"].reverse()
        assert verify_manifest(moved, keys)["status"] == "REORDERED"
