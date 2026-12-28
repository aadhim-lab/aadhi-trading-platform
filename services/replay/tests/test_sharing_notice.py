"""Figures worked out from prices that are not for sharing stay marked, end to end.

VORO, the Passport service and the replay service run together. VORO prices a candidate
against a quote the market data service says is CoinDCX's; the candidate, the Passport's
answers and every export file, the replay and its report then carry the line, and
verification gives nothing of the record away. A record on generated prices carries none
and reads exactly as it always has.
"""

from __future__ import annotations

import csv
import io
import json
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing, generate_signing_key
from aadhi_passport.main import create_app as create_passport_app
from aadhi_passport.verifier import verify_manifest
from aadhi_replay.main import create_app as create_replay_app
from aadhi_replay.ports import HttpPassportReader, InMemoryReplayStore
from aadhi_replay.service import ReplayService
from aadhi_research.voro.costs import ScheduleBook
from aadhi_research.voro.engine import evaluate
from aadhi_research.voro.policy import DEFAULT_POLICY
from aadhi_research.voro.ports import HttpPassportPort, InMemoryCandidateStore, MarketUnavailable
from aadhi_research.voro.service import VoroService
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-27.04", "V3-27.06", "V3-27.13"), pytest.mark.at("AT-20")]

TENANT, ACCOUNT = new_id("tenant"), new_id("account")
T0 = datetime(2026, 12, 24, 9, 30, tzinfo=UTC)
LINE = "Contains figures derived from CoinDCX prices. Not for sharing."
UNNAMED = "Contains figures derived from exchange prices. Not for sharing."
COINDCX = {"provider": "CoinDCX", "venue": "COINDCX", "data_source": "EXCHANGE_PUBLIC_INTERNAL", "sharing": "NOT_FOR_SHARING"}  # fmt: skip
AUTH = {"Authorization": "Bearer service"}


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def principal(*scopes: str) -> Principal:
    return Principal(
        subject=new_id("user"), tenant_id=TENANT, roles=frozenset(), mfa=True,
        mode_ceiling=models.ExecutionMode.PAPER, scopes=frozenset(scopes), actor_type="SERVICE",
    )  # fmt: skip


class Tokens:
    async def verify(self, token: str) -> models.AccessTokenClaims:
        now = int(time.time())
        return models.AccessTokenClaims.model_validate(
            {
                "iss": "control", "sub": new_id("user"), "aud": "aadhi", "exp": now + 300, "iat": now,
                "jti": "j", "tenant_id": TENANT, "mfa": True, "mode_ceiling": "PAPER", "roles": [],
                "scopes": ["service:research"], "actor_type": "SERVICE",
            }
        )  # fmt: skip


class Market:
    """Stands in for the market data service: one CoinDCX market and one generated one."""

    def __init__(self) -> None:
        self.coindcx, self.simulated = new_id("instrument"), new_id("instrument")
        self.kind = {self.coindcx: "EXCHANGE_PUBLIC_INTERNAL", self.simulated: "SYNTHETIC"}
        self.instrument_calls = 0
        self.down = False
        self.now = T0

    async def quote(self, tenant_id: str, instrument_id: str) -> models.QuoteSnapshot | None:
        return models.QuoteSnapshot.model_validate(
            {
                "as_of": stamp(self.now), "bid": "999.50", "ask": "1000.50", "bid_size": "5000",
                "ask_size": "5000", "stale": False, "data_source": self.kind[instrument_id],
                "snapshot_id": f"{self.kind[instrument_id]}:{instrument_id}:1",
            }
        )  # fmt: skip

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        self.instrument_calls += 1
        if self.down:
            raise MarketUnavailable("down")
        return models.Instrument.model_validate(
            {
                "instrument_id": instrument_id, "symbol": "BTCINR", "venue": "COINDCX",
                "asset_class": "CRYPTO_SPOT", "quote_currency": "INR", "tick_size": "0.01",
                "lot_size": "0.0001", "status": "ACTIVE", "data_source": self.kind[instrument_id],
            }
        )  # fmt: skip


class Bench:
    def __init__(self) -> None:
        self.now = T0
        key = generate_signing_key(T0 - timedelta(days=1))
        self.keys = KeyRing([key.public_record()])
        self.passport_app = create_passport_app(
            signing_key=key, keys=self.keys, token_verifier=Tokens(), clock=lambda: self.now
        )

        async def token(_: str) -> str:
            return "service"

        self.http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.passport_app), base_url="http://passport"
        )
        self.market = Market()
        self.voro = VoroService(
            InMemoryCandidateStore(), HttpPassportPort(self.http, token),
            market=self.market, clock=lambda: self.now,
        )  # fmt: skip
        self.replays = ReplayService(
            InMemoryReplayStore(), HttpPassportReader(self.http, token), clock=lambda: self.now
        )
        self._n = 0

    def key(self) -> str:
        self._n += 1
        return f"sharing-request-{self._n:08d}"

    def submission(self, instrument_id: str, **overrides: Any) -> models.OpportunitySubmission:
        body: dict[str, Any] = {
            "account_id": ACCOUNT, "strategy_version": "momentum@3", "instrument_id": instrument_id,
            "venue_id": "PAPER", "asset_class": "EQUITY", "side": "BUY", "quantity": "100", "currency": "INR",
            "forecast_range": {"low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600},
            "confidence": "0.70", "settlement_currency": "INR", "eligibility_status": "ELIGIBLE", "observation_time": stamp(self.now),
            "expiry_time": stamp(self.now + timedelta(minutes=5)), "mode": "PAPER",
        }  # fmt: skip
        body.update(overrides)
        return models.OpportunitySubmission.model_validate(body)

    async def decide(self, instrument_id: str, **overrides: Any) -> dict[str, Any]:
        return await self.voro.submit(
            principal("service:research"), self.submission(instrument_id, **overrides), self.key()
        )

    async def get(self, path: str) -> httpx.Response:
        return await self.http.get(path, headers=AUTH)

    async def export(self, decision_id: str) -> dict[str, Any]:
        response = await self.http.post(
            f"/v1/decisions/{decision_id}/exports",
            json={"formats": ["JSON_MANIFEST", "CSV", "PDF"]},
            headers={**AUTH, "Idempotency-Key": self.key()},
        )
        assert response.status_code == 202, response.text
        export: dict[str, Any] = response.json()
        models.PassportExport.model_validate(export)
        return export

    async def replay(self, decision_id: str) -> dict[str, Any]:
        body = models.ReplayRequest.model_validate(
            {"decision_id": decision_id, "replay_type": "EVIDENCE"}
        )
        job = await self.replays.create(principal(), body, self.key())
        models.ScenarioJob.model_validate(job)
        return job


@pytest.fixture
def bench() -> Bench:
    return Bench()


async def test_a_record_on_coindcx_prices_is_marked_in_every_answer_and_every_file(
    bench: Bench,
) -> None:
    answer = await bench.decide(bench.market.coindcx, price_sources=None)
    models.DecisionEvidence.model_validate(answer)
    candidate = answer["candidate"]
    decision = candidate["decision_id"]
    # The candidate names the provider, as the market data service's own records say, and
    # carries the line. Both are inside what is hashed and signed.
    assert candidate["price_sources"] == [COINDCX]
    assert candidate["sharing_notice"] == answer["sharing_notice"] == LINE
    shown = await bench.voro.evidence(principal("service:research"), candidate["candidate_id"])
    assert shown["sharing_notice"] == LINE

    passport = (await bench.get(f"/v1/decisions/{decision}/passport")).json()
    timeline = (await bench.get(f"/v1/decisions/{decision}/timeline")).json()
    models.DecisionPassport.model_validate(passport)
    models.DecisionTimeline.model_validate(timeline)
    assert passport["sharing_notice"] == timeline["sharing_notice"] == LINE
    assert all(a["field"] != "sharing_notice" for a in passport["absences"])

    export = await bench.export(decision)
    assert export["sharing_notice"] == LINE
    files = {name: await bench.get(url) for name, url in export["download_urls"].items()}
    for name, served in files.items():
        assert served.headers["sharing-notice"] == LINE, name
        assert "-NOT-FOR-SHARING." in served.headers["content-disposition"], name

    rows = list(csv.DictReader(io.StringIO(files["CSV"].text)))
    assert rows and all(row["sharing_notice"] == LINE for row in rows)
    assert next(iter(rows[0])) == "sharing_notice", "first on every row"
    pdf = files["PDF"].content
    pages = pdf.count(b"/Type /Page /Parent")
    assert pages >= 1 and pdf.count(b"(CONTAINS FIGURES DERIVED FROM COINDCX PRICES.") == pages

    # The manifest keeps its fixed, signed form and still verifies. The line is inside it,
    # in the signed candidate, so it cannot be taken off without breaking the signature.
    manifest = files["JSON_MANIFEST"].json()
    models.PassportManifest.model_validate(manifest)
    assert manifest["events"][0]["payload"]["sharing_notice"] == LINE
    assert verify_manifest(manifest, bench.keys)["valid"] is True
    stripped = json.loads(files["JSON_MANIFEST"].content)
    del stripped["events"][0]["payload"]["sharing_notice"]
    assert verify_manifest(stripped, bench.keys)["status"] == "TAMPERED"


async def test_verification_gives_nothing_of_the_record_away(bench: Bench) -> None:
    candidate = (await bench.decide(bench.market.coindcx))["candidate"]
    export = await bench.export(candidate["decision_id"])
    manifest = (await bench.get(export["download_urls"]["JSON_MANIFEST"])).json()
    figures = {"999.50", "1000.50", candidate["net_edge"]["amount"], candidate["candidate_hash"]}

    def reveals_nothing(result: dict[str, Any]) -> None:
        models.PassportVerification.model_validate(result)
        assert set(result) == {
            "valid", "status", "checked_events", "first_failed_sequence", "detail",
        }  # fmt: skip
        text = json.dumps(result)
        assert not any(figure in text for figure in figures), text
        assert "CoinDCX" not in text and candidate["decision_id"] not in text

    verified = await bench.http.post("/v1/passport/verify", json=manifest, headers=AUTH)
    assert verified.json()["valid"] is True
    reveals_nothing(verified.json())
    for change in ("payload", "signature", "reorder", "missing"):
        broken = json.loads(json.dumps(manifest))
        if change == "payload":
            broken["events"][0]["payload"]["net_edge"]["amount"] = "1.00"
        elif change == "signature":
            broken["events"][1]["signature"] = broken["events"][0]["signature"]
        elif change == "reorder":
            broken["events"][0], broken["events"][1] = broken["events"][1], broken["events"][0]
        else:
            del broken["events"][-1]
        answer = await bench.http.post("/v1/passport/verify", json=broken, headers=AUTH)
        assert answer.json()["valid"] is False, change
        reveals_nothing(answer.json())
    # The published keys are keys and nothing else.
    keys = (await bench.http.get("/v1/passport/keys")).json()
    assert set(keys) == {"items"} and not any(f in json.dumps(keys) for f in figures)
    # No copy of a record is served without a sign-in.
    for path in (
        f"/v1/decisions/{candidate['decision_id']}/passport",
        f"/v1/decisions/{candidate['decision_id']}/timeline",
        export["download_urls"]["JSON_MANIFEST"],
        export["download_urls"]["CSV"],
    ):
        assert (await bench.http.get(path)).status_code == 401, path


async def test_a_replay_of_such_a_record_is_marked_and_still_matches(bench: Bench) -> None:
    candidate = (await bench.decide(bench.market.coindcx))["candidate"]
    job = await bench.replay(candidate["decision_id"])
    assert job["status"] == "MATCHED", job
    assert job["sharing_notice"] == LINE
    assert job["results"]["hypothetical"]["net_edge"] == candidate["net_edge"]
    content, restricted = await bench.replays.report(principal(), job["replay_id"])
    rows = list(csv.DictReader(io.StringIO(content.decode("utf-8"))))
    assert restricted is True and len(rows) == 3
    assert next(iter(rows[0])) == "sharing_notice"
    assert all(row["sharing_notice"] == LINE for row in rows)

    client = TestClient(create_replay_app(replay=bench.replays, token_verifier=Tokens()))
    served = client.get(f"/v1/replays/{job['replay_id']}/report", headers=AUTH)
    assert served.status_code == 200
    assert f"replay-{job['replay_id']}-NOT-FOR-SHARING.csv" in served.headers["content-disposition"]


async def test_a_record_on_generated_prices_carries_no_line_and_reads_as_before(
    bench: Bench,
) -> None:
    # What a submitter says about the source is replaced by what the market data service says.
    answer = await bench.decide(bench.market.simulated, price_sources=[COINDCX])
    candidate = answer["candidate"]
    assert answer["sharing_notice"] is None
    assert "price_sources" not in candidate and "sharing_notice" not in candidate
    assert "price_source" not in candidate["quote"]
    decision = candidate["decision_id"]

    passport = (await bench.get(f"/v1/decisions/{decision}/passport")).json()
    assert passport["sharing_notice"] is None
    assert {"field": "sharing_notice", "reason": "NOT_APPLICABLE"} in passport["absences"]
    assert (await bench.get(f"/v1/decisions/{decision}/timeline")).json()["sharing_notice"] is None
    export = await bench.export(decision)
    assert export["sharing_notice"] is None
    for name, url in export["download_urls"].items():
        served = await bench.get(url)
        assert "sharing-notice" not in served.headers, name
        assert "NOT-FOR-SHARING" not in served.headers["content-disposition"], name
    rows = list(csv.DictReader(io.StringIO((await bench.get(export["download_urls"]["CSV"])).text)))
    assert all(row["sharing_notice"] == "" for row in rows)
    assert b"NOT FOR SHARING" not in (await bench.get(export["download_urls"]["PDF"])).content

    job = await bench.replay(decision)
    assert (job["status"], job["sharing_notice"]) == ("MATCHED", None)
    content, restricted = await bench.replays.report(principal(), job["replay_id"])
    assert restricted is False and LINE.encode() not in content


async def test_a_record_made_before_sources_were_named_is_still_marked_and_still_replays(
    bench: Bench,
) -> None:
    """Earlier records hold only the quote's kind of source. Their exports get the line
    without a name, and they replay to the same hash as before."""
    quote = {
        "as_of": stamp(T0), "bid": "999.50", "ask": "1000.50", "bid_size": "5000", "ask_size": "5000",
        "stale": False, "data_source": "EXCHANGE_PUBLIC_INTERNAL",
    }  # fmt: skip
    old = evaluate(
        bench.submission(bench.market.coindcx, quote=quote), tenant_id=TENANT, policy=DEFAULT_POLICY,
        schedules=ScheduleBook(), now=T0, candidate_id=new_id("candidate"),
        decision_id=new_id("decision"), trace_id="earlier",
    ).candidate  # fmt: skip
    assert "price_sources" not in old and "sharing_notice" not in old
    appended = await bench.http.post(
        "/internal/v1/passport/events",
        json={"decision_id": old["decision_id"], "event_type": "CANDIDATE_ADMITTED", "event_time": stamp(T0), "payload": old},
        headers={**AUTH, "Idempotency-Key": bench.key()},
    )  # fmt: skip
    assert appended.status_code == 201, appended.text
    passport = (await bench.get(f"/v1/decisions/{old['decision_id']}/passport")).json()
    assert passport["sharing_notice"] == UNNAMED
    export = await bench.export(old["decision_id"])
    assert export["sharing_notice"] == UNNAMED
    job = await bench.replay(old["decision_id"])
    assert (job["status"], job["sharing_notice"]) == ("MATCHED", UNNAMED)


async def test_if_the_source_cannot_be_named_no_record_is_made(bench: Bench) -> None:
    bench.market.down = True
    with pytest.raises(ApiError) as refused:
        await bench.decide(bench.market.coindcx)
    assert refused.value.status == 503
    listed = await bench.voro.opportunities(
        principal("service:research"), account_id=None, decision_code=None, cursor=None, limit=50
    )
    assert listed["items"] == []
    # Nor on generated prices: the venue's order sizes come from the same listing.
    with pytest.raises(ApiError):
        await bench.decide(bench.market.simulated)
    bench.market.down = False
    assert (await bench.decide(bench.market.simulated))["sharing_notice"] is None
