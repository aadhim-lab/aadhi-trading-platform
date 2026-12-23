"""AT-13, VORO: candidates that should not trade do not, and every one leaves evidence.

VORO runs against the real Passport service. Each case submits a candidate, checks the
verdict and its reason, and then checks what the Passport holds for it. The finer cases
(the cost arithmetic, the validator, retries) are in ``services/research/tests``. A pass
for the group still needs the independent reviewer.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing
from aadhi_passport.main import create_app as create_passport_app
from aadhi_passport.verifier import verify_manifest
from aadhi_research.voro.ports import HttpPassportPort, InMemoryCandidateStore
from aadhi_research.voro.service import VoroService
from aadhi_sdk.auth import Principal
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.at("AT-13"), pytest.mark.req("V3-09.22", "V3-09.23", "V3-01.15")]

TENANT, ACCOUNT = new_id("tenant"), new_id("account")
BOT = Principal(
    subject=new_id("user"), tenant_id=TENANT, roles=frozenset(), mfa=True,
    mode_ceiling=models.ExecutionMode.PAPER, scopes=frozenset({"service:research"}), actor_type="SERVICE",
)  # fmt: skip


class Tokens:
    async def verify(self, token: str) -> models.AccessTokenClaims:
        now = int(time.time())
        return models.AccessTokenClaims.model_validate(
            {
                "iss": "control", "sub": new_id("user"), "aud": "aadhi", "exp": now + 300, "iat": now,
                "jti": "j", "tenant_id": TENANT, "mfa": True, "mode_ceiling": "PAPER", "roles": [],
                # The token text names the calling service, as a real service token does.
                "scopes": [f"service:{token}"], "actor_type": "SERVICE",
            }
        )  # fmt: skip


class Bench:
    def __init__(self) -> None:
        self.passport_app = create_passport_app(token_verifier=Tokens())
        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.passport_app), base_url="http://passport"
        )
        self.headers = {"Authorization": "Bearer research"}

        async def token(_: str) -> str:
            return "research"

        self.voro = VoroService(InMemoryCandidateStore(), HttpPassportPort(self.http, token))
        self._n = 0

    async def decide(self, **overrides: Any) -> dict[str, Any]:
        now = datetime.now(UTC)
        stamp = lambda moment: moment.isoformat().replace("+00:00", "Z")  # noqa: E731
        body: dict[str, Any] = {
            "account_id": ACCOUNT, "strategy_version": "momentum@3", "instrument_id": new_id("instrument"),
            "venue_id": "PAPER", "asset_class": "EQUITY", "side": "BUY", "quantity": "100", "currency": "INR",
            "quote": {"as_of": stamp(now), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000"},
            "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
            "confidence": "0.70", "eligibility_status": "ELIGIBLE", "observation_time": stamp(now),
            "expiry_time": stamp(now + timedelta(minutes=5)), "mode": "PAPER",
        }  # fmt: skip
        for name, value in overrides.items():
            if name.startswith("quote_"):
                body["quote"][name[6:]] = stamp(now - value) if name == "quote_as_of" else value
            else:
                body[name] = value
        self._n += 1
        record = await self.voro.submit(
            BOT, models.OpportunitySubmission.model_validate(body), f"at13-request-{self._n:06d}"
        )
        return record["candidate"]  # type: ignore[no-any-return]

    async def passport(self, decision_id: str) -> dict[str, Any]:
        response = await self.http.get(
            f"/v1/decisions/{decision_id}/passport", headers=self.headers
        )
        return response.json()  # type: ignore[no-any-return]

    async def order_attempt(self, decision_id: str, caller: str = "oms") -> int:
        """What the Passport answers when ``caller`` tries to record an order."""
        response = await self.http.post(
            "/internal/v1/passport/events",
            json={
                "decision_id": decision_id, "event_type": "ORDER_STATE",
                "event_time": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                "payload": {"order_id": new_id("order"), "state": "WORKING"},
            },
            headers={"Authorization": f"Bearer {caller}", "Idempotency-Key": f"at13-order-{caller}-{decision_id}"},
        )  # fmt: skip
        return response.status_code


@pytest.fixture
def bench() -> Bench:
    return Bench()


@pytest.mark.scenario("AT-13.01")
async def test_costs_above_the_expected_edge_mean_no_trade(bench: Bench) -> None:
    thin = {"low": "999", "expected": "1003", "high": "1006", "horizon_seconds": 600}
    candidate = await bench.decide(forecast_range=thin)
    assert (candidate["decision_code"], candidate["reason_codes"]) == (
        "NO_TRADE",
        ["COST_EXCEEDS_EDGE"],
    )
    assert (
        candidate["gross_edge"]["amount"] == "300.00"
        and candidate["cost_breakdown"]["total"] == "402.96"
    )
    assert candidate["net_edge"]["amount"] == "-102.96"


@pytest.mark.scenario("AT-13.02")
async def test_too_little_liquidity_means_no_trade(bench: Bench) -> None:
    candidate = await bench.decide(quote_ask_size="150")
    assert (candidate["decision_code"], candidate["reason_codes"]) == ("NO_TRADE", ["RISK_LIMIT"])
    unknown = await bench.decide(quote_ask_size=None)
    assert (unknown["decision_code"], unknown["reason_codes"]) == (
        "NO_TRADE",
        ["INCOMPLETE_EVIDENCE"],
    )
    assert unknown["absences"] == [{"field": "quote.ask_size", "reason": "NOT_PROVIDED"}]


@pytest.mark.scenario("AT-13.03")
async def test_stale_data_means_no_trade(bench: Bench) -> None:
    candidate = await bench.decide(quote_as_of=timedelta(seconds=30))
    assert (candidate["decision_code"], candidate["reason_codes"]) == ("NO_TRADE", ["STALE_DATA"])


@pytest.mark.scenario("AT-13.04")
async def test_low_confidence_or_wide_uncertainty_means_no_trade(bench: Bench) -> None:
    unsure = await bench.decide(confidence="0.30")
    assert (unsure["decision_code"], unsure["reason_codes"]) == ("NO_TRADE", ["LOW_CONFIDENCE"])
    wide = await bench.decide(
        forecast_range={"low": "900", "expected": "1030", "high": "1100", "horizon_seconds": 600}
    )
    assert (wide["decision_code"], wide["reason_codes"]) == ("NO_TRADE", ["LOW_CONFIDENCE"])
    assert float(wide["net_edge"]["amount"]) > 0 > float(wide["conservative_net_edge"]["amount"])
    silent = await bench.decide(confidence=None)
    assert (silent["decision_code"], silent["reason_codes"]) == (
        "NO_TRADE",
        ["INCOMPLETE_EVIDENCE"],
    )


@pytest.mark.scenario("AT-13.05")
async def test_no_order_exists_or_can_be_recorded_for_a_declined_candidate(bench: Bench) -> None:
    declined = [
        await bench.decide(eligibility_status="INELIGIBLE"),
        await bench.decide(confidence="0.30"),
        await bench.decide(quote=None),
    ]
    assert [c["decision_code"] for c in declined] == ["REJECTED", "NO_TRADE", "NO_TRADE"]
    for candidate in declined:
        passport = await bench.passport(candidate["decision_id"])
        assert passport["order_refs"] == [] and passport["fill_refs"] == []
        assert passport["reconciliation_status"] == "NOT_APPLICABLE"
        assert await bench.order_attempt(candidate["decision_id"]) == 409
    # Even a proposal has no order: VORO proposes, and only an approval opens the way.
    proposed = await bench.decide()
    assert proposed["decision_code"] == "PROPOSED"
    assert await bench.order_attempt(proposed["decision_id"]) == 409
    # And VORO's own service may not record an order at all.
    assert await bench.order_attempt(proposed["decision_id"], caller="research") == 403


@pytest.mark.scenario("AT-13.06")
async def test_every_decision_has_signed_recorded_evidence(bench: Bench) -> None:
    keys = KeyRing.from_wire((await bench.http.get("/v1/passport/keys")).json())
    cases = [{}, {"confidence": "0.30"}, {"eligibility_status": "INELIGIBLE"}, {"quote": None}]
    for number, overrides in enumerate(cases):
        candidate = await bench.decide(**overrides)
        passport = await bench.passport(candidate["decision_id"])
        assert passport["decision_code"] == candidate["decision_code"]
        assert passport["candidate_hash"] == candidate["candidate_hash"] and passport["signature"]
        assert passport["validator_attestation_ref"]
        export = await bench.http.post(
            f"/v1/decisions/{candidate['decision_id']}/exports", json={"formats": ["JSON_MANIFEST"]},
            headers={**bench.headers, "Idempotency-Key": f"at13-export-{number:08d}"},
        )  # fmt: skip
        manifest = (
            await bench.http.get(
                export.json()["download_urls"]["JSON_MANIFEST"], headers=bench.headers
            )
        ).json()
        assert len(manifest["events"]) == 4 and verify_manifest(manifest, keys)["valid"]
