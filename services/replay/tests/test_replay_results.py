"""Expected, actual and hypothetical results of a replay are separate, labelled things.

The scenario itself (AT-20.06) is proven in ``tests/acceptance/AT-20``; this covers the
builder's rules and the report's access and failure paths. Evidence for V3-27.13.
"""

from __future__ import annotations

import csv
import io
import time
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_replay import results
from aadhi_replay.main import create_app
from aadhi_replay.ports import DecisionNotFound, InMemoryReplayStore
from aadhi_replay.service import ReplayService
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-27.13"), pytest.mark.at("AT-20")]

TENANT, OTHER, ACCOUNT = new_id("tenant"), new_id("tenant"), new_id("account")
CALLERS: dict[str, dict[str, Any]] = {
    "trader": {"tenant_id": TENANT, "roles": ["RETAIL_TRADER"], "account_ids": [ACCOUNT]},
    "stranger": {"tenant_id": TENANT, "roles": ["RETAIL_TRADER"], "account_ids": [new_id("account")]},
    "other": {"tenant_id": OTHER, "roles": ["TENANT_ADMIN"], "account_ids": [ACCOUNT]},
}  # fmt: skip
INR = {"amount": "12.50", "currency": "INR"}


def event(sequence: int, kind: str, payload: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"sequence": sequence, "event_type": kind, "payload": payload, **extra}


def chain(*later: dict[str, Any]) -> list[dict[str, Any]]:
    candidate = {"account_scope": ACCOUNT, "decision_code": "PROPOSED", "net_edge": INR, "gross_edge": None}  # fmt: skip
    return [event(0, "CANDIDATE_ADMITTED", candidate), *later]


def build(events: list[dict[str, Any]], **changes: Any) -> dict[str, Any]:
    arguments: dict[str, Any] = {
        "trusted": True,
        "original_decision_code": "PROPOSED",
        "replayed": {"net_edge": {"amount": "11.00", "currency": "INR"}},
        "replayed_decision_code": "NO_TRADE",
        "unverifiable_reason": None,
        **changes,
    }
    found = results.build(events, **arguments)
    models.ReplayResults.model_validate(found)
    return found


def test_each_result_holds_only_its_own_kind_of_content() -> None:
    found = build(chain())
    assert found["expected"]["net_edge"] == INR and found["expected"]["gross_edge"] is None
    assert found["expected"]["decision_code"] == "PROPOSED"
    assert found["hypothetical"]["net_edge"] == {"amount": "11.00", "currency": "INR"}
    assert found["hypothetical"]["decision_code"] == "NO_TRADE"
    assert set(found["actual"]) == {
        "kind", "label", "available", "absence_reason", "order_refs", "order_state", "fill_refs",
        "reconciliation_status", "outcome_ref", "statement", "simulated",
    }  # fmt: skip
    assert {lane["label"] for lane in found.values()} == set(results.LABELS.values())
    # The contract refuses a result that carries the other's content.
    with pytest.raises(ValueError):
        models.ReplayActualResult.model_validate({**found["actual"], "net_edge": INR})
    with pytest.raises(ValueError):
        models.ReplayHypotheticalResult.model_validate({**found["hypothetical"], "fill_refs": []})
    with pytest.raises(ValueError):
        models.ReplayActualResult.model_validate({**found["actual"], "kind": "HYPOTHETICAL"})


def test_actual_is_read_from_the_record_with_its_corrections() -> None:
    order, other = new_id("order"), new_id("order")
    events = chain(
        event(1, "ORDER_STATE", {"order_id": order, "state": "APPROVED"}),
        event(2, "FILL", {"fill_id": "fill-1", "order_id": order}),
        event(3, "FILL", {"fill_id": "fill-2", "order_id": order}),
        event(4, "ORDER_STATE", {"order_id": order, "state": "FILLED"}),
        event(5, "RECONCILED", {"status": "RECONCILED", "outcome_ref": "rec-1"}),
    )
    actual = build(events)["actual"]
    assert (actual["order_refs"], actual["fill_refs"]) == ([order], ["fill-1", "fill-2"])
    assert (actual["order_state"], actual["reconciliation_status"], actual["outcome_ref"]) == (
        "FILLED", "RECONCILED", "rec-1",
    )  # fmt: skip
    assert "1 order(s)" in actual["statement"] and "2 fill(s)" in actual["statement"]

    corrected = [
        *events,
        event(
            6,
            "CORRECTION",
            {"reason": "wrong books", "payload": {"status": "EXCEPTION"}},
            supersedes_sequence=5,
        ),
        event(
            7,
            "CORRECTION",
            {"reason": "wrong order", "payload": {"order_id": other, "state": "CANCELLED"}},
            supersedes_sequence=4,
        ),
    ]
    actual = build(corrected)["actual"]
    assert (actual["reconciliation_status"], actual["outcome_ref"]) == ("EXCEPTION", None)
    assert (actual["order_refs"], actual["order_state"]) == ([order, other], "CANCELLED")

    pending = build(chain(event(1, "ORDER_STATE", {"order_id": order, "state": "SUBMITTED"})))
    assert pending["actual"]["reconciliation_status"] is None
    assert "not yet compared" in pending["actual"]["statement"]


def test_what_cannot_be_relied_on_or_re_run_is_absent_with_a_reason() -> None:
    order = event(1, "ORDER_STATE", {"order_id": "o", "state": "FILLED"})
    untrusted = build(chain(order), trusted=False)
    for lane in untrusted.values():
        assert (lane["available"], lane["absence_reason"]) == (False, "UNVERIFIABLE")
    assert untrusted["actual"]["order_refs"] == [] and untrusted["expected"]["net_edge"] is None
    assert untrusted["hypothetical"]["net_edge"] is None

    not_run = build(chain(), replayed=None, replayed_decision_code=None, unverifiable_reason="NOT_PROVIDED")  # fmt: skip
    assert not_run["hypothetical"]["absence_reason"] == "NOT_PROVIDED"
    assert not_run["hypothetical"]["net_edge"] is None and not_run["expected"]["net_edge"] == INR

    not_a_candidate = build([event(0, "PROPOSED", {"net_edge": INR})], replayed=None)
    assert not_a_candidate["expected"]["absence_reason"] == "NOT_PROVIDED"
    assert not_a_candidate["expected"]["net_edge"] is None
    assert build([], replayed=None)["actual"]["statement"].startswith("No order")


def test_the_report_labels_every_row_and_never_runs_as_a_formula() -> None:
    found = build(chain(event(1, "ORDER_STATE", {"order_id": "=cmd()", "state": "FILLED"})))
    job = {"replay_id": "rpl_1", "decision_id": "dec_1", "status": "MISMATCHED", "results": found}
    text = results.render_csv(job).decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert tuple(rows[0]) == results.REPORT_COLUMNS
    assert [(r["result_kind"], r["label"]) for r in rows] == list(results.LABELS.items())
    assert all(r["simulated"] == "true" and r["replay_status"] == "MISMATCHED" for r in rows)
    assert rows[1]["order_refs"] == "'=cmd()"
    assert (rows[0]["net_edge"], rows[1]["net_edge"], rows[2]["net_edge"]) == (
        "12.50 INR", "", "11.00 INR",
    )  # fmt: skip
    assert results.render_csv(job) == results.render_csv(job)


class Tokens:
    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in CALLERS:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        return models.AccessTokenClaims.model_validate(
            {
                "iss": "control", "sub": new_id("user"), "aud": "aadhi", "exp": now + 300, "iat": now,
                "jti": "j", "mfa": True, "mode_ceiling": "PAPER", "actor_type": "USER", **CALLERS[token],
            }
        )  # fmt: skip


class Records:
    def __init__(self) -> None:
        self.decision_id = new_id("decision")

    async def verified_events(self, tenant_id: str, decision_id: str, request_key: str) -> Any:
        if (tenant_id, decision_id) != (TENANT, self.decision_id):
            raise DecisionNotFound
        first = {
            "decision_id": decision_id, "sequence": 0, "event_type": "CANDIDATE_ADMITTED",
            "event_hash": "ab" * 32, "event_time": "2026-12-23T09:30:00Z",
            "payload": {"account_scope": ACCOUNT, "decision_code": "RECEIVED", "policy_version": "manual@1"},
        }  # fmt: skip
        return [first], {"valid": True, "status": "VALID"}


async def test_the_report_is_served_only_to_those_who_may_see_the_replay() -> None:
    records, store = Records(), InMemoryReplayStore()
    client = TestClient(create_app(replay=ReplayService(store, records), token_verifier=Tokens()))
    job = client.post(
        "/v1/replays",
        json={"decision_id": records.decision_id, "replay_type": "EVIDENCE"},
        headers={"Authorization": "Bearer trader", "Idempotency-Key": "replay-report-key-001"},
    ).json()
    models.ScenarioJob.model_validate(job)
    path = f"/v1/replays/{job['replay_id']}/report"
    served = client.get(path, headers={"Authorization": "Bearer trader"})
    assert served.status_code == 200
    assert served.headers["content-type"] == "text/csv; charset=utf-8"
    assert f"replay-{job['replay_id']}.csv" in served.headers["content-disposition"]
    rows = list(csv.DictReader(io.StringIO(served.text)))
    assert [r["result_kind"] for r in rows] == ["EXPECTED", "ACTUAL", "HYPOTHETICAL"]
    # A record that could not be re-run has no hypothetical figure, and says why.
    assert (rows[2]["available"], rows[2]["absence_reason"], rows[2]["net_edge"]) == (
        "false", "NOT_PROVIDED", "",
    )  # fmt: skip

    assert client.get(path, headers={"Authorization": "Bearer stranger"}).status_code == 403
    assert client.get(path, headers={"Authorization": "Bearer other"}).status_code == 404
    assert client.get(path).status_code == 401
    missing = f"/v1/replays/{new_id('replay')}/report"
    assert client.get(missing, headers={"Authorization": "Bearer trader"}).status_code == 404

    # A replay kept before results existed has no report; it is not made up afterwards.
    kept = await store.get(TENANT, job["replay_id"])
    assert kept is not None
    del kept["results"]
    assert client.get(path, headers={"Authorization": "Bearer trader"}).status_code == 409
