"""Replay of decisions that carry the later cost lines and the opportunity score, and of
decisions made before either existed (V3-09.12, V3-09.17 with V3-27.11).

A decision is re-made from its own signed record with the policy and the cost schedule it
names. So a record with a conversion, a borrow fee, the allowance for an order sent again
and a score comes out the same, figure for figure; and a record from the first versions
comes out as it was signed, with none of what was added since.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aadhi_replay.engine import replay_decision
from aadhi_research.voro.costs import ScheduleBook
from aadhi_research.voro.policy import POLICY_V1, PolicyBook
from aadhi_research.voro.ports import HttpPassportPort, InMemoryCandidateStore
from aadhi_research.voro.service import VoroService

from .test_sharing_notice import Bench, stamp

pytestmark = [pytest.mark.req("V3-09.12", "V3-09.17", "V3-27.11"), pytest.mark.at("AT-20")]

DOWN = {"low": "950", "expected": "970", "high": "1005", "horizon_seconds": 3600}
LATER = {
    "short_sale", "available_quantity", "financing", "settlement_currency", "fx_quote",
    "venue_precision", "size_breaches", "cost_coverage", "opportunity_score",
}  # fmt: skip


@pytest.fixture
def desk() -> Bench:
    return Bench()


async def test_a_decision_with_every_later_cost_and_a_score_replays_to_the_same_figures(
    desk: Bench,
) -> None:
    fx = {"bid": "0.0119", "ask": "0.0121", "as_of": stamp(desk.now)}
    cases: dict[str, dict[str, Any]] = {
        "converted and financed": {
            "settlement_currency": "USD", "fx_quote": fx,
            "financing": {"kind": "CARRY", "rate": "0.0001", "interval_seconds": 3600},
        },
        "a short sale": {
            "side": "SELL", "short_sale": True, "forecast_range": DOWN,
            "financing": {"kind": "BORROW", "rate": "0.0002", "interval_seconds": 86400},
        },
        "a sale from a holding": {"side": "SELL", "available_quantity": "250", "forecast_range": DOWN},
        "a sale of more than is held": {"side": "SELL", "available_quantity": "1", "forecast_range": DOWN},
        "a sale that shows no holding": {"side": "SELL", "forecast_range": DOWN},
        "another currency without its price": {"settlement_currency": "USD"},
    }  # fmt: skip
    for name, fields in cases.items():
        candidate = (await desk.decide(desk.market.simulated, **fields))["candidate"]
        job = await desk.replay(candidate["decision_id"])
        assert (job["status"], job["differences"]) == ("MATCHED", []), name
        assert job["replayed_decision_code"] == candidate["decision_code"], name
        again = job["results"]["hypothetical"]
        assert again["available"] is True, name
    scored = (await desk.decide(desk.market.simulated, **cases["converted and financed"]))["candidate"]  # fmt: skip
    assert scored["opportunity_score"] and scored["cost_coverage"] and scored["venue_precision"]
    assert scored["cost_breakdown"]["fx"] != "0.00" and scored["cost_breakdown"]["funding"] != "0.00"  # fmt: skip
    assert scored["cost_breakdown"]["execution_failure"] != "0.00"


async def test_a_changed_score_or_cost_line_in_the_record_is_found(desk: Bench) -> None:
    candidate = (await desk.decide(desk.market.simulated))["candidate"]
    decision = candidate["decision_id"]
    assert (await desk.replay(decision))["status"] == "MATCHED"
    # The same inputs under a score that was not worked out from them.
    events = (await desk.get(f"/v1/decisions/{decision}/timeline")).json()["events"]
    forged = [dict(event) for event in events]
    payload = dict(forged[0]["payload"])
    payload["opportunity_score"] = payload["opportunity_score"] | {"score": "0.9"}
    forged[0] = forged[0] | {"payload": payload}
    outcome = replay_decision(forged)
    assert outcome.status == "MISMATCHED" and "opportunity_score" in outcome.differences


async def test_a_decision_from_the_first_versions_replays_as_it_was_signed(desk: Bench) -> None:
    first_book = ScheduleBook().pinned("PAPER", "paper-assumed@1")
    assert first_book is not None

    async def token(_: str) -> str:
        return "service"

    desk.voro = VoroService(
        InMemoryCandidateStore(), HttpPassportPort(desk.http, token), policies=PolicyBook(POLICY_V1),
        schedules=first_book, clock=lambda: desk.now,
    )  # fmt: skip
    quote = {"as_of": stamp(desk.now), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000"}  # fmt: skip
    for fields in ({}, {"side": "SELL", "forecast_range": DOWN}, {"confidence": "0.30"}):
        candidate = (
            await desk.decide(
                desk.market.simulated, quote=quote, settlement_currency=None, **fields
            )
        )["candidate"]
        assert candidate["policy_version"] == "voro-policy@1"
        assert candidate["assumptions_id"] == "paper-assumed@1"
        assert not LATER & set(candidate) and "execution_failure" not in candidate["cost_breakdown"]
        # Days later, with newer versions in force everywhere else, it is re-made the same.
        desk.now += timedelta(days=3)
        job = await desk.replay(candidate["decision_id"])
        assert (job["status"], job["differences"]) == ("MATCHED", []), fields
        desk.now -= timedelta(days=3)
