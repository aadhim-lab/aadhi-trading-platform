"""AT-13, VORO: candidates that should not trade do not, and every one leaves evidence.

VORO runs against the real Passport service. Each case submits a candidate, checks the
verdict and its reason, and then checks what the Passport holds for it. The finer cases
(the cost arithmetic, the validator, retries) are in ``services/research/tests``. A pass
for the group still needs the independent reviewer.
"""

from __future__ import annotations

import copy
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing
from aadhi_passport.main import create_app as create_passport_app
from aadhi_passport.verifier import verify_manifest
from aadhi_research.voro.engine import candidate_hash, rank
from aadhi_research.voro.policy import DEFAULT_POLICY
from aadhi_research.voro.ports import HttpPassportPort, InMemoryCandidateStore
from aadhi_research.voro.service import VoroService, plain_reason
from aadhi_research.voro.validator import attest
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
        return (await self.evidence(**overrides))["candidate"]  # type: ignore[no-any-return]

    async def evidence(self, **overrides: Any) -> dict[str, Any]:
        now = datetime.now(UTC)
        stamp = lambda moment: moment.isoformat().replace("+00:00", "Z")  # noqa: E731
        body: dict[str, Any] = {
            "account_id": ACCOUNT, "strategy_version": "momentum@3", "instrument_id": new_id("instrument"),
            "venue_id": "PAPER", "asset_class": "EQUITY", "side": "BUY", "quantity": "100", "currency": "INR",
            "quote": {"as_of": stamp(now), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000"},
            "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
            "confidence": "0.70", "settlement_currency": "INR", "eligibility_status": "ELIGIBLE", "observation_time": stamp(now),
            "expiry_time": stamp(now + timedelta(minutes=5)), "mode": "PAPER",
        }  # fmt: skip
        for name, value in overrides.items():
            if name.startswith("quote_"):
                body["quote"][name[6:]] = stamp(now - value) if name == "quote_as_of" else value
            else:
                body[name] = value
        self._n += 1
        return await self.voro.submit(
            BOT, models.OpportunitySubmission.model_validate(body), f"at13-request-{self._n:06d}"
        )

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

    async def record(self, decision_id: str, event_type: str, payload: dict[str, Any], caller: str) -> int:  # fmt: skip
        """What the Passport answers when the service ``caller`` writes this event."""
        self._n += 1
        response = await self.http.post(
            "/internal/v1/passport/events",
            json={
                "decision_id": decision_id, "event_type": event_type, "payload": payload,
                "event_time": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
            },
            headers={"Authorization": f"Bearer {caller}", "Idempotency-Key": f"at13-record-{self._n:08d}"},
        )  # fmt: skip
        return response.status_code


def risk_says(outcome: str) -> dict[str, Any]:
    """A risk decision as the risk service writes it for an order intent."""
    now = datetime.now(UTC)
    approved = outcome == "APPROVED"
    return {
        "risk_decision_id": new_id("risk_decision"), "account_id": ACCOUNT,
        "intent_id": new_id("intent"), "intent_hash": "ef" * 32, "outcome": outcome,
        "reason_codes": ["OK"] if approved else ["RISK_LIMIT"], "checks": [],
        "policy_version": 7, "kill_epoch": 0, "decided_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(seconds=30)).isoformat().replace("+00:00", "Z") if approved else None,
        "mode": "PAPER", "simulated": True,
    }  # fmt: skip


@pytest.fixture
def bench() -> Bench:
    return Bench()


@pytest.mark.scenario("AT-13.01")
@pytest.mark.req("V3-09.20")
async def test_costs_above_the_expected_edge_mean_no_trade(bench: Bench) -> None:
    thin = {"low": "999", "expected": "1003", "high": "1006", "horizon_seconds": 600}
    candidate = await bench.decide(forecast_range=thin)
    assert (candidate["decision_code"], candidate["reason_codes"]) == (
        "NO_TRADE",
        ["COST_EXCEEDS_EDGE"],
    )
    assert (
        candidate["gross_edge"]["amount"] == "300.00"
        and candidate["cost_breakdown"]["total"] == "410.91"
    )
    assert candidate["net_edge"]["amount"] == "-110.91"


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
@pytest.mark.req("V3-06.18")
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
@pytest.mark.req("V3-06.18")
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


def reseal(candidate: dict[str, Any], **changes: Any) -> dict[str, Any]:
    """The candidate with these changes under a fresh, matching hash, as someone who can
    write records but not follow the rules would store it."""
    altered = copy.deepcopy(candidate) | changes
    return altered | {"candidate_hash": candidate_hash(altered)}


@pytest.mark.scenario("AT-13.07")
@pytest.mark.req("V3-09.18", "V3-06.19", "V3-26.12")
async def test_the_validator_catches_a_record_that_does_not_stand_up(bench: Bench) -> None:
    """A sound proposal is attested. The same proposal with a changed figure, a cost below
    the spread, more size than the book, or missing evidence is refused, even when its hash
    was made to match again; and an altered record under the old hash is refused as well."""
    sound = await bench.decide()
    now = datetime.now(UTC)
    verdict = attest(sound, DEFAULT_POLICY, now)
    assert (verdict["result"], verdict["reason_codes"]) == ("ATTESTED", ["OK"])
    assert verdict["candidate_hash"] == sound["candidate_hash"]
    assert verdict["validator_identity"] != sound["strategy_version"]

    costs = sound["cost_breakdown"]
    cheap = {k: "0.00" if k not in {"currency", "fee_schedule_version"} else v for k, v in costs.items()}  # fmt: skip
    cases = {
        "a better edge": reseal(sound, net_edge={"amount": "999999.00", "currency": "INR"}),
        "a cost left out": reseal(sound, cost_breakdown=costs | {"taxes": "0.00"}),
        "costs below the spread": reseal(sound, cost_breakdown=cheap),
        "more than the book holds": reseal(sound, quantity="100000"),
        "no confidence": reseal(sound, confidence=None),
        "eligibility unknown": reseal(sound, eligibility_status="UNKNOWN"),
        "expired": reseal(sound, expiry_time="2020-01-01T00:00:00Z"),
        "a live mode": reseal(sound, mode="AUTONOMOUS"),
        "the old hash": sound | {"confidence": "0.99"},
    }
    for why, altered in cases.items():
        verdict = attest(altered, DEFAULT_POLICY, now)
        assert verdict["result"] == "REJECTED" and verdict["reason_codes"] != ["OK"], why


@pytest.mark.scenario("AT-13.08")
@pytest.mark.req("V3-09.24", "V3-09.20", "V3-09.12")
async def test_records_are_complete_and_explain_themselves_from_the_record(bench: Bench) -> None:
    """For a proposal and for each kind of refusal the stored records have every field the
    contract requires, name what was missing, and give the same explanation whenever the
    same record is read. The reasons come from the fixed list."""
    reasons = {code.value for code in models.ReasonCode}
    cases: dict[str, dict[str, Any]] = {
        "OK": {},
        "LOW_CONFIDENCE": {"confidence": "0.30"},
        "INELIGIBLE": {"eligibility_status": "INELIGIBLE"},
        "STALE_DATA": {"quote_as_of": timedelta(seconds=30)},
        "RISK_LIMIT": {"quote_ask_size": "150"},
        "EXPIRED": {"expiry_time": "2020-01-01T00:00:00Z", "observation_time": "2019-12-31T23:00:00Z"},
        "INCOMPLETE_EVIDENCE": {"quote": None},
    }  # fmt: skip
    told = set()
    for expected, overrides in cases.items():
        record = await bench.evidence(**overrides)
        evidence = models.DecisionEvidence.model_validate(record)
        candidate, attestation = evidence.candidate, evidence.attestation
        assert attestation is not None and attestation.result.value == "ATTESTED", expected
        assert attestation.candidate_id == candidate.candidate_id
        assert attestation.candidate_hash == candidate.candidate_hash
        assert attestation.attested_at <= attestation.expires_at
        assert candidate.decision_reason.value == expected
        assert {r.value for r in candidate.reason_codes or []} <= reasons
        assert candidate.simulated is True and candidate.policy_version
        # Every field without a value is named once, with a typed reason.
        named = [a.field for a in [*(candidate.absences or []), *(evidence.empty_fields or [])]]
        assert len(named) == len(set(named)), expected
        empty = {f for f in models.OpportunityCandidate.model_fields if getattr(candidate, f) is None}  # fmt: skip
        assert empty <= set(named), f"{expected}: {empty - set(named)} missing without a reason"
        assert {a.field for a in evidence.empty_fields or []} <= empty, expected
        assert evidence.plain_reason == plain_reason(record["candidate"])
        told.add(evidence.plain_reason)
    assert len(told) == len(cases), "each reason reads differently"


@pytest.mark.scenario("AT-13.09")
@pytest.mark.req("V3-09.17", "V3-26.12", "V3-07.07")
async def test_costs_are_counted_once_and_never_guessed(bench: Bench) -> None:
    """The spread is the quoted spread and nothing else, every line adds up to the total,
    a larger share of the book slips more, and without a quoted size, or for a venue
    without a schedule, there is no estimate and so no trade."""
    lines = ("brokerage", "exchange_fees", "taxes", "stamp_duty", "regulatory_fees",
             "spread", "slippage", "funding", "fx", "execution_failure")  # fmt: skip
    small, large = await bench.decide(), await bench.decide(quantity="1000")
    for candidate in (small, large):
        costs, quantity = candidate["cost_breakdown"], Decimal(candidate["quantity"])
        assert Decimal(costs["spread"]) == quantity * (Decimal("1000.50") - Decimal("999.50"))
        assert sum(Decimal(costs[line]) for line in lines) == Decimal(costs["total"])
        assert costs["fee_schedule_version"] and Decimal(costs["slippage"]) > 0
    slip = [Decimal(c["cost_breakdown"]["slippage"]) / Decimal(c["quantity"]) for c in (small, large)]  # fmt: skip
    assert slip[1] > slip[0], "a tenth of the book was not dearer to cross than a hundredth"
    for overrides in ({"quote_bid_size": None}, {"venue_id": "NO_SCHEDULE"}):
        unknown = await bench.decide(**overrides)
        assert unknown.get("cost_breakdown") is None and unknown["decision_code"] == "NO_TRADE"
        assert unknown["reason_codes"] == ["INCOMPLETE_EVIDENCE"] and unknown["absences"]


DOWN = {"low": "950", "expected": "970", "high": "1005", "horizon_seconds": 3600}


@pytest.mark.scenario("AT-13.14")
@pytest.mark.req("V3-09.17")
async def test_the_cost_model_covers_every_cost_and_says_which_do_not_apply(bench: Bench) -> None:
    """Fees there and back, the spread once, slippage that grows with the share of the size
    quoted, funding, borrow, carry, currency conversion and an order sent again: each on its
    line, each either charged or marked as not arising with the reason. An order the venue
    would not take, and a cost whose input is missing, are not estimated at all."""
    lines = ("brokerage", "exchange_fees", "taxes", "stamp_duty", "regulatory_fees",
             "spread", "slippage", "funding", "fx", "execution_failure")  # fmt: skip

    def covered(candidate: dict[str, Any]) -> dict[str, dict[str, Any]]:
        return {entry["component"]: entry for entry in candidate["cost_coverage"]}

    plain = await bench.decide()
    costs = plain["cost_breakdown"]
    assert sum(Decimal(costs[line]) for line in lines) == Decimal(costs["total"])
    assert all(Decimal(costs[line]) > 0 for line in lines if line not in ("funding", "fx"))
    # A plain purchase in the account's own currency: four costs do not arise, and say why.
    said = covered(plain)
    assert {name: (entry["applies"], entry["reason"], entry["amount"]) for name, entry in said.items()} == {
        "FUNDING": (False, "NOT_A_PERPETUAL_CONTRACT", "0.00"),
        "BORROW": (False, "NOT_A_SHORT_SALE", "0.00"),
        "CARRY": (False, "NOT_FINANCED", "0.00"),
        "FX": (False, "SETTLES_IN_THE_SAME_CURRENCY", "0.00"),
        "EXECUTION_FAILURE": (True, "ORDER_MAY_HAVE_TO_BE_SENT_AGAIN", costs["execution_failure"]),
    }  # fmt: skip
    assert plain["assumptions_id"] == costs["fee_schedule_version"] == "paper-assumed@2"

    # The spread is the quoted spread and stays out of slippage: a wider book of the same
    # sizes costs exactly the extra spread more on that line, and slips the same.
    wide = (await bench.decide(quote_bid="998.50", quote_ask="1001.50"))["cost_breakdown"]
    assert Decimal(wide["spread"]) - Decimal(costs["spread"]) == Decimal("2.00") * 100
    assert wide["slippage"] == costs["slippage"]
    # Slippage follows the size actually quoted on each side, the way out included.
    thin_exit = (await bench.decide(quote_bid_size="500"))["cost_breakdown"]
    assert Decimal(thin_exit["slippage"]) > Decimal(costs["slippage"])
    assert thin_exit["spread"] == costs["spread"]

    # Each cost that can arise does, on its line, with its own amount shown apart.
    borrow = {"kind": "BORROW", "rate": "0.0002", "interval_seconds": 86400}
    short = await bench.decide(side="SELL", short_sale=True, financing=borrow, forecast_range=DOWN)
    assert covered(short)["BORROW"] == {"component": "BORROW", "applies": True, "reason": "SHORT_SALE", "amount": "20.00"}  # fmt: skip
    assert short["cost_breakdown"]["funding"] == "20.00" and short["decision_code"] == "PROPOSED"
    carry = {"kind": "CARRY", "rate": "0.0001", "interval_seconds": 1800}
    financed = await bench.decide(financing=carry)
    assert covered(financed)["CARRY"]["amount"] == financed["cost_breakdown"]["funding"] == "20.00"
    perpetual = await bench.decide(
        asset_class="CRYPTO_DERIVATIVE", currency="USDT", settlement_currency="USDT", funding_rate="0.0001", funding_interval_seconds=28800,
    )  # fmt: skip
    assert covered(perpetual)["FUNDING"]["applies"] is True
    assert Decimal(perpetual["cost_breakdown"]["funding"]) == Decimal("10")
    stamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    abroad = await bench.decide(
        settlement_currency="USD", fx_quote={"bid": "0.0119", "ask": "0.0121", "as_of": stamp}
    )
    assert covered(abroad)["FX"]["reason"] == "SETTLES_IN_ANOTHER_CURRENCY"
    assert abroad["cost_breakdown"]["fx"] == covered(abroad)["FX"]["amount"] == "1866.67"
    for candidate in (short, financed, perpetual, abroad):
        figures = candidate["cost_breakdown"]
        assert sum(Decimal(figures[line]) for line in lines) == Decimal(figures["total"])
        assert Decimal(candidate["net_edge"]["amount"]) == Decimal(candidate["gross_edge"]["amount"]) - Decimal(figures["total"])  # fmt: skip

    # Nothing is guessed: without the borrow fee or the conversion price there is no estimate.
    for gap, named in (({"side": "SELL", "short_sale": True, "forecast_range": DOWN}, "financing"), ({"settlement_currency": "USD"}, "fx_quote")):  # fmt: skip
        unknown = await bench.decide(**gap)
        assert unknown.get("cost_breakdown") is None and unknown["decision_code"] == "NO_TRADE"
        assert unknown["reason_codes"] == ["INCOMPLETE_EVIDENCE"]
        assert named in [a["field"] for a in unknown["absences"]]
    # And an order the venue would not take as sized is refused, not costed as if it could be.
    sizes = {"lot_size": "25", "min_quantity": "50", "min_notional": "20000"}
    assert (await bench.decide(venue_precision=sizes))["decision_code"] == "PROPOSED"
    for quantity, why in (("110", ["LOT_SIZE"]), ("25", ["MIN_QUANTITY"]), ("10", ["LOT_SIZE", "MIN_QUANTITY", "MIN_NOTIONAL"])):  # fmt: skip
        refused = await bench.evidence(venue_precision=sizes, quantity=quantity)
        assert refused["candidate"]["decision_code"] == "REJECTED"
        assert refused["candidate"]["reason_codes"] == ["INELIGIBLE"]
        assert refused["candidate"]["size_breaches"] == why and "Order size:" in refused["plain_reason"]  # fmt: skip
        assert await bench.order_attempt(refused["candidate"]["decision_id"]) == 409


@pytest.mark.scenario("AT-13.15")
@pytest.mark.req("V3-09.12")
async def test_the_score_counts_every_cost_and_nothing_is_proposed_without_each_condition(
    bench: Bench,
) -> None:
    """The score sets the edge after every cost under three scenarios, with confidence and
    liquidity. Each thing a candidate needs stops it by itself when it is missing, the best
    of a poor lot is still declined, and what is proposed is a signed, versioned record."""
    proposed = await bench.evidence()
    good = proposed["candidate"]
    scored = good["opportunity_score"]
    assert good["decision_code"] == "PROPOSED" and proposed["attestation"]["result"] == "ATTESTED"
    expected, costs = scored["scenarios"][1], Decimal(good["cost_breakdown"]["total"])
    assert [s["name"] for s in scored["scenarios"]] == ["ADVERSE", "EXPECTED", "FAVOURABLE"]
    assert expected["net_edge"] == good["net_edge"]
    assert Decimal(expected["net_edge"]["amount"]) == Decimal(good["gross_edge"]["amount"]) - costs
    assert Decimal(scored["scenarios"][0]["net_edge"]["amount"]) < 0, "the adverse case is shown"
    assert scored["confidence"] == good["confidence"] and scored["version"]
    assert "not a forecast of profit" in scored["statement"]

    def score(candidate: dict[str, Any]) -> Decimal:
        return Decimal(candidate["opportunity_score"]["score"])

    # Dearer, less sure or with less to trade against, the same idea scores lower.
    dearer = await bench.decide(quote_bid="998.50", quote_ask="1001.50")
    unsure = await bench.decide(confidence="0.60")
    thinner = await bench.decide(quote_bid_size="2000", quote_ask_size="2000")
    assert all(c["decision_code"] == "PROPOSED" for c in (dearer, unsure, thinner))
    assert max(score(dearer), score(unsure), score(thinner)) < score(good)
    assert rank([dearer, good, unsure, thinner])[0]["candidate_id"] == good["candidate_id"]

    # Each thing a candidate needs, taken away by itself, stops it. No order can follow.
    needs: dict[str, tuple[dict[str, Any], str, str]] = {
        "fresh data": ({"quote_as_of": timedelta(seconds=30)}, "NO_TRADE", "STALE_DATA"),
        "an eligible instrument and account": ({"eligibility_status": "INELIGIBLE"}, "REJECTED", "INELIGIBLE"),
        "a venue it can be costed at": ({"venue_id": "NO_SCHEDULE"}, "NO_TRADE", "INCOMPLETE_EVIDENCE"),
        "a holding to sell from": ({"side": "SELL", "forecast_range": DOWN}, "NO_TRADE", "INCOMPLETE_EVIDENCE"),
        "a holding that covers the sale": ({"side": "SELL", "forecast_range": DOWN, "available_quantity": "99"}, "REJECTED", "INELIGIBLE"),
        "enough liquidity": ({"quote_ask_size": "150"}, "NO_TRADE", "RISK_LIMIT"),
        "enough confidence": ({"confidence": "0.30"}, "NO_TRADE", "LOW_CONFIDENCE"),
        "an edge above its costs": ({"forecast_range": {"low": "999", "expected": "1003", "high": "1006", "horizon_seconds": 600}}, "NO_TRADE", "COST_EXCEEDS_EDGE"),
        "a forecast": ({"forecast_range": None}, "NO_TRADE", "INCOMPLETE_EVIDENCE"),
    }  # fmt: skip
    declined = []
    for need, (overrides, code, reason) in needs.items():
        candidate = await bench.decide(**overrides)
        assert (candidate["decision_code"], candidate["reason_codes"]) == (code, [reason]), need
        passport = await bench.passport(candidate["decision_id"])
        assert passport["decision_code"] == code and passport["order_refs"] == [], need
        assert await bench.order_attempt(candidate["decision_id"]) == 409, need
        declined.append(candidate)
    covered = await bench.decide(side="SELL", forecast_range=DOWN, available_quantity="100")
    assert covered["decision_code"] == "PROPOSED", "with the holding shown, the same sale goes on"

    # No trade is forced: of a lot that all fall short, not even the best is put forward.
    assert rank(declined) == []
    assert all(c["decision_code"] != "PROPOSED" and "OK" not in c["reason_codes"] for c in declined)

    # What is proposed is signed and names the versions that made it.
    passport = await bench.passport(good["decision_id"])
    assert passport["signature"] and passport["candidate_hash"] == good["candidate_hash"]
    assert good["candidate_hash"] == candidate_hash(good)
    assert (good["policy_version"], good["assumptions_id"]) == ("voro-policy@3", "paper-assumed@2")
    assert proposed["attestation"]["checklist_version"] == "voro-checks@4"


@pytest.mark.scenario("AT-13.15")
@pytest.mark.req("V3-09.12", "V3-05.08")
async def test_a_proposal_becomes_an_order_only_through_the_risk_services_own_decision(
    bench: Bench,
) -> None:
    """VORO proposes. Only the risk service can decide on the intent, VORO cannot write that
    decision for it, and without an approval of risk's own no order can be recorded."""
    refused, allowed = await bench.decide(), await bench.decide()
    assert refused["decision_code"] == allowed["decision_code"] == "PROPOSED"
    approval = {"decision_code": "APPROVED", "reason_codes": ["OK"], "decided_by": "risk@1"}

    # Before risk has spoken there is nothing to order, and nobody else may speak for it.
    for candidate in (refused, allowed):
        decision = candidate["decision_id"]
        assert await bench.order_attempt(decision) == 409
        for other in ("research", "oms", "ledger", "replay"):
            assert await bench.record(decision, "RISK_DECIDED", risk_says("APPROVED"), other) == 403
        assert await bench.record(decision, "DECISION_MADE", approval, "research") == 403
        assert await bench.order_attempt(decision) == 409

    # Risk says no, for its budget: the proposal ends there.
    assert await bench.record(refused["decision_id"], "RISK_DECIDED", risk_says("REJECTED"), "risk") == 201  # fmt: skip
    # Not even risk can approve what its own decision refused.
    assert await bench.record(refused["decision_id"], "DECISION_MADE", approval, "risk") == 422
    assert await bench.order_attempt(refused["decision_id"]) == 409
    assert (await bench.passport(refused["decision_id"]))["order_refs"] == []

    # Risk says yes: only now can the order manager record an order for it.
    assert await bench.record(allowed["decision_id"], "RISK_DECIDED", risk_says("APPROVED"), "risk") == 201  # fmt: skip
    assert await bench.order_attempt(allowed["decision_id"]) == 409, "decided, not yet approved"
    assert await bench.record(allowed["decision_id"], "DECISION_MADE", approval, "risk") == 201
    assert await bench.order_attempt(allowed["decision_id"]) == 201
    passport = await bench.passport(allowed["decision_id"])
    assert passport["decision_code"] == "APPROVED" and len(passport["order_refs"]) == 1
