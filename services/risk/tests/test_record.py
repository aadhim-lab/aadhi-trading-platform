"""What risk accepts from the Passport as a signed record of its decision."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from aadhi_risk.ports import HttpDecisionRecord, Unavailable

pytestmark = pytest.mark.req("V3-27.01", "V3-10.01")

SENT: list[tuple[str, dict[str, Any]]] = [("RISK_DECIDED", {}), ("DECISION_MADE", {})]
RISK = {"decision_id": "d", "event_type": "RISK_DECIDED", "signature": "s", "event_hash": "1"}
FINAL = {**RISK, "event_type": "DECISION_MADE", "event_hash": "2"}


class _Tokens:
    async def token_for(self, tenant_id: str) -> str:
        return "token"


async def _send(answer: httpx.Response) -> list[dict[str, Any]]:
    record = HttpDecisionRecord(
        "http://passport",
        _Tokens(),  # type: ignore[arg-type]
        transport=httpx.MockTransport(lambda _: answer),
    )
    try:
        return await record.append(
            "t", decision_id="d", event_time=datetime.now(UTC), events=SENT, idempotency_key="k"
        )
    finally:
        await record.close()


async def test_the_signed_events_come_back_in_the_order_they_were_sent() -> None:
    assert await _send(httpx.Response(201, json={"events": [RISK, FINAL]})) == [RISK, FINAL]


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(503, json={"events": [RISK, FINAL]}),
        httpx.Response(201, text="not JSON"),
        httpx.Response(201, json=[]),
        httpx.Response(201, json={}),
        httpx.Response(201, json={"events": None}),
        httpx.Response(201, json={"events": ["text"]}),
        httpx.Response(201, json={"events": [RISK]}),
        httpx.Response(201, json={"events": [FINAL, RISK]}),
        httpx.Response(201, json={"events": [RISK, {**FINAL, "decision_id": "other"}]}),
        httpx.Response(201, json={"events": [RISK, {**FINAL, "signature": ""}]}),
        httpx.Response(201, json={"events": [RISK, {**FINAL, "event_hash": None}]}),
    ],
)
async def test_any_other_answer_is_no_record(answer: httpx.Response) -> None:
    with pytest.raises(Unavailable):
        await _send(answer)
