"""VORO priced against the market data service, not against what the submitter says.

The real data service, the real Passport service and VORO run in one process and talk over
HTTP. Evidence for V3-09.14 (the pipeline prices a candidate from served market data),
V3-09.23 (a missing or stale quote is recorded as such and never filled in), V3-07.04
(stale data blocks a proposal) and AT-13.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from aadhi_contracts import format_decimal, models
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app as create_data_app
from aadhi_data.synthetic import SyntheticFeed
from aadhi_data.synthetic.faults import Fault, FaultyFeed
from aadhi_passport.keys import KeyRing, generate_signing_key
from aadhi_passport.main import create_app as create_passport_app
from aadhi_research.main import create_app
from aadhi_research.voro.ports import (
    HttpMarketPort,
    HttpPassportPort,
    InMemoryCandidateStore,
    MarketUnavailable,
)
from aadhi_research.voro.service import VoroService
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [
    pytest.mark.req("V3-09.14", "V3-09.23", "V3-07.04"),
    pytest.mark.at("AT-13"),
]

OPEN = datetime(2026, 12, 23, 6, 0, 30, tzinfo=UTC)  # a Wednesday, inside the SIM session


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


class Clock:
    def __init__(self) -> None:
        self.now = OPEN

    def __call__(self) -> datetime:
        return self.now


class Tokens:
    """Stands in for the control service's verifier. The token text picks the claims."""

    def __init__(self, tenant: str, account: str) -> None:
        service = {"actor_type": "SERVICE", "scopes": ["service:research"]}
        self.callers: dict[str, dict[str, Any]] = {
            "bot": {"tenant_id": tenant, **service},
            f"research@{tenant}": {"tenant_id": tenant, **service},
            "trader": {"tenant_id": tenant, "roles": ["RETAIL_TRADER"], "account_ids": [account]},
            "risk": {"tenant_id": tenant, "roles": ["RISK_OFFICER"]},
        }

    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in self.callers:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        base: dict[str, Any] = {
            "iss": "control", "aud": "aadhi", "exp": now + 300, "iat": now, "jti": "j",
            "sub": new_id("user"), "roles": [], "mfa": True, "mode_ceiling": "PAPER",
            "actor_type": "USER",
        }  # fmt: skip
        return models.AccessTokenClaims.model_validate({**base, **self.callers[token]})


class MarkedStale:
    """A market that serves a quote with a current timestamp and says it is stale."""

    def __init__(self, clock: Clock) -> None:
        self._clock = clock

    async def quote(self, tenant_id: str, instrument_id: str) -> models.QuoteSnapshot:
        return models.QuoteSnapshot.model_validate(
            {
                "as_of": stamp(self._clock.now), "bid": "999.50", "ask": "1000.50",
                "bid_size": "5000", "ask_size": "5000", "stale": True, "data_source": "SYNTHETIC",
            }
        )  # fmt: skip

    async def instrument(self, tenant_id: str, instrument_id: str) -> None:
        return None  # not listed: the venue's order sizes are then not known


class World:
    def __init__(self, stale_mark: bool = False) -> None:
        self.clock = Clock()
        self.tenant, self.account = new_id("tenant"), new_id("account")
        tokens = Tokens(self.tenant, self.account)

        master = load_seed()
        self.feed = FaultyFeed(SyntheticFeed(master, clock=self.clock))
        self.data_app = create_data_app(
            token_verifier=tokens,
            master=master,
            clock=self.clock,
            feeds={models.DataSource.SYNTHETIC: self.feed},
        )
        self.data = TestClient(self.data_app)
        self.market_down = False
        self.market_requests: list[httpx.Request] = []

        async def market_hook(request: httpx.Request) -> None:
            self.market_requests.append(request)
            if self.market_down:
                raise httpx.ConnectError("market data is down", request=request)

        key = generate_signing_key(OPEN - timedelta(days=1))
        self.passport_app = create_passport_app(
            signing_key=key,
            keys=KeyRing([key.public_record()]),
            token_verifier=tokens,
            clock=self.clock,
        )
        self.passport = TestClient(self.passport_app)

        async def token_for(tenant_id: str) -> str:
            return f"research@{tenant_id}"

        passport_http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.passport_app), base_url="http://passport"
        )
        market_http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.data_app),
            base_url="http://data",
            event_hooks={"request": [market_hook]},
        )
        self.market = HttpMarketPort(market_http, token_for)
        self.store = InMemoryCandidateStore()
        voro = VoroService(
            self.store,
            HttpPassportPort(passport_http, token_for),
            clock=self.clock,
            market=MarkedStale(self.clock) if stale_mark else self.market,
        )
        self.client = TestClient(create_app(voro=voro, token_verifier=tokens))
        self._n = 0

    def instrument(self, symbol: str) -> models.Instrument:
        page = self.data.get(
            "/v1/markets/instruments",
            params={"venue": "SIM", "q": symbol},
            headers={"Authorization": "Bearer trader"},
        ).json()
        return next(
            models.Instrument.model_validate(i) for i in page["items"] if i["symbol"] == symbol
        )

    def served(self, instrument_id: str) -> dict[str, Any]:
        response = self.data.get(
            "/v1/markets/quotes",
            params={"instrument_ids": instrument_id},
            headers={"Authorization": "Bearer trader"},
        )
        assert response.status_code == 200, response.text
        return response.json()["items"][0]  # type: ignore[no-any-return]

    def submission(self, instrument_id: str, **overrides: Any) -> dict[str, Any]:
        """A candidate that expects a 3 % rise from the served price. It sends no quote."""
        ask = models.Quote.model_validate(self.served(instrument_id)).ask
        assert ask is not None
        now = self.clock.now
        body: dict[str, Any] = {
            "account_id": self.account, "strategy_version": "momentum@3",
            "instrument_id": instrument_id, "venue_id": "PAPER", "asset_class": "EQUITY",
            "side": "BUY", "quantity": "10", "currency": "INR",
            "forecast_range": {
                "low": str(ask), "expected": str(ask * 103 / 100), "high": str(ask * 105 / 100),
                "horizon_seconds": 3600,
            },
            "confidence": "0.70", "settlement_currency": "INR", "eligibility_status": "ELIGIBLE", "model_version": "trend-model@2",
            "feature_snapshot_id": "snap-7", "observation_time": stamp(now),
            "expiry_time": stamp(now + timedelta(minutes=5)), "mode": "PAPER",
        }  # fmt: skip
        body.update(overrides)
        return body

    def submit(self, body: dict[str, Any]) -> Any:
        self._n += 1
        headers = {"Authorization": "Bearer bot", "Idempotency-Key": f"feed-test-key-{self._n:08d}"}
        return self.client.post("/internal/v1/opportunities", json=body, headers=headers)

    def timeline(self, decision_id: str) -> list[dict[str, Any]]:
        response = self.passport.get(
            f"/v1/decisions/{decision_id}/timeline", headers={"Authorization": "Bearer risk"}
        )
        assert response.status_code == 200, response.text
        return response.json()["events"]  # type: ignore[no-any-return]


@pytest.fixture
def world() -> World:
    return World()


def test_a_candidate_is_priced_against_the_quote_the_market_data_service_serves(
    world: World,
) -> None:
    simbank = world.instrument("SIMBANK").instrument_id
    served = world.served(simbank)
    assert served["stale"] is False and served["data_source"] == "SYNTHETIC"

    response = world.submit(world.submission(simbank))
    assert response.status_code == 201, response.text
    candidate = response.json()["candidate"]
    assert candidate["decision_code"] == "PROPOSED", candidate["reason_codes"]
    quote = candidate["quote"]
    assert (quote["bid"], quote["ask"]) == (served["bid"], served["ask"])
    assert (quote["bid_size"], quote["ask_size"]) == (served["bid_size"], served["ask_size"])
    assert quote["as_of"] == served["as_of"]
    assert quote["data_source"] == "SYNTHETIC" and quote["stale"] is False
    assert quote["snapshot_id"] == f"SYNTHETIC:{simbank}:{served['sequence']}"
    assert served["bid"] < candidate["reference_price"] < served["ask"]
    assert candidate["simulated"] is True

    # VORO asked with its own service identity, for this instrument only.
    asked, listed = world.market_requests[-2:]
    assert asked.headers["Authorization"] == f"Bearer research@{world.tenant}"
    assert asked.url.params["instrument_ids"] == simbank
    # And for the order sizes the venue takes for it, which the candidate then carries.
    assert listed.url.path == f"/v1/markets/instruments/{simbank}"
    assert listed.headers["Authorization"] == asked.headers["Authorization"]
    master = world.instrument("SIMBANK")
    assert candidate["venue_precision"]["lot_size"] == format_decimal(master.lot_size)

    # The Passport's signed record carries the same candidate, so replay sees the same quote.
    admitted = world.timeline(candidate["decision_id"])[0]
    assert admitted["event_type"] == "CANDIDATE_ADMITTED"
    assert admitted["payload"]["candidate_hash"] == candidate["candidate_hash"]


def test_a_quote_sent_by_the_submitter_is_ignored_when_market_data_is_connected(
    world: World,
) -> None:
    simbank = world.instrument("SIMBANK").instrument_id
    served = world.served(simbank)
    flattering = {
        "as_of": stamp(world.clock.now), "bid": "0.99", "ask": "1.00",
        "bid_size": "999999", "ask_size": "999999", "snapshot_id": "made-up",
    }  # fmt: skip
    candidate = world.submit(world.submission(simbank, quote=flattering)).json()["candidate"]
    assert candidate["quote"]["ask"] == served["ask"]
    assert candidate["quote"]["snapshot_id"] != "made-up"
    assert candidate["reference_price"] > served["bid"]


def test_a_quote_the_service_marks_stale_stops_the_proposal(world: World) -> None:
    simbank = world.instrument("SIMBANK").instrument_id
    body = world.submission(simbank)
    good = world.served(simbank)
    # The feed goes quiet. The service keeps its last good quote and marks it stale.
    world.feed.then(Fault.DOWN, Fault.DOWN)
    world.clock.now += timedelta(seconds=12)
    body["observation_time"] = stamp(world.clock.now)

    response = world.submit(body)
    assert response.status_code == 201, response.text
    candidate = response.json()["candidate"]
    assert (candidate["decision_code"], candidate["reason_codes"]) == ("NO_TRADE", ["STALE_DATA"])
    assert candidate["quote"]["stale"] is True and candidate["quote"]["as_of"] == good["as_of"]
    events = world.timeline(candidate["decision_id"])
    assert events[-1]["event_type"] == "DECISION_MADE"
    assert events[-1]["payload"]["reason_codes"] == ["STALE_DATA"]
    assert all(e["event_type"] != "PROPOSED" for e in events)


def test_a_closed_market_has_no_price_and_gets_no_proposal(world: World) -> None:
    simbank = world.instrument("SIMBANK").instrument_id
    body = world.submission(simbank)
    world.clock.now += timedelta(hours=6)  # after the close
    served = world.served(simbank)
    assert served["stale"] is True and served["bid"] is None
    body["observation_time"] = stamp(world.clock.now)
    body["expiry_time"] = stamp(world.clock.now + timedelta(minutes=5))

    candidate = world.submit(body).json()["candidate"]
    assert candidate["decision_code"] == "NO_TRADE"
    assert set(candidate["reason_codes"]) == {"STALE_DATA", "INCOMPLETE_EVIDENCE"}
    assert candidate["quote"]["bid"] is None and candidate["quote"]["ask"] is None
    assert candidate["net_edge"] is None, "no price was served, so none is assumed"


def test_the_stale_mark_decides_whatever_the_timestamp_says() -> None:
    world = World(stale_mark=True)
    body = world.submission(world.instrument("SIMBANK").instrument_id)
    body["forecast_range"] = {
        "low": "995", "expected": "1030", "high": "1050", "horizon_seconds": 3600,
    }  # fmt: skip
    candidate = world.submit(body).json()["candidate"]
    assert candidate["quote"]["as_of"] == stamp(world.clock.now), "the timestamp is current"
    assert (candidate["decision_code"], candidate["reason_codes"]) == ("NO_TRADE", ["STALE_DATA"])


def test_an_instrument_the_service_does_not_know_has_no_quote_and_none_is_invented(
    world: World,
) -> None:
    simbank = world.instrument("SIMBANK").instrument_id
    body = world.submission(simbank)
    body["instrument_id"] = new_id("instrument")
    body["quote"] = {"as_of": stamp(world.clock.now), "bid": "99", "ask": "100"}

    candidate = world.submit(body).json()["candidate"]
    assert (candidate["decision_code"], candidate["reason_codes"]) == (
        "NO_TRADE",
        ["INCOMPLETE_EVIDENCE"],
    )
    assert candidate["quote"] is None
    assert {"field": "quote", "reason": "NOT_PROVIDED"} in candidate["absences"]
    assert candidate["net_edge"] is None and candidate["cost_breakdown"] is None


def test_if_market_data_cannot_be_reached_nothing_is_decided_or_recorded(world: World) -> None:
    simbank = world.instrument("SIMBANK").instrument_id
    body = world.submission(simbank)
    world.market_down = True

    response = world.submit(body)
    assert response.status_code == 503, response.text
    assert response.json()["code"] == "DEPENDENCY_UNAVAILABLE"

    listed = world.client.get(
        "/v1/opportunities", headers={"Authorization": "Bearer trader"}
    ).json()
    assert listed["items"] == [], "no candidate exists for a submission that could not be priced"

    # When market data is back, the same submission is evaluated as usual.
    world.market_down = False
    again = world.submit(body)
    assert again.status_code == 201, again.text
    assert again.json()["candidate"]["decision_code"] == "PROPOSED"


async def test_an_unreadable_or_failing_answer_is_treated_as_unavailable() -> None:
    answers = iter([httpx.Response(500), httpx.Response(200, json={"items": [{"bid": "x"}]})])
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: next(answers)), base_url="http://data"
    )

    async def token_for(tenant_id: str) -> str:
        return "token"

    port = HttpMarketPort(client, token_for)
    for _ in range(2):
        with pytest.raises(MarketUnavailable):
            await port.quote(new_id("tenant"), new_id("instrument"))


def test_market_data_is_connected_whenever_the_service_has_an_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aadhi_research.main import DATA_URL_ENV, DEFAULT_DATA_URL, market_from_env

    for name in (DATA_URL_ENV, "AADHI_CONTROL_URL", "AADHI_SERVICE_SECRET"):
        monkeypatch.delenv(name, raising=False)
    assert market_from_env() == (None, None)

    monkeypatch.setenv("AADHI_CONTROL_URL", "http://control.internal")
    monkeypatch.setenv("AADHI_SERVICE_SECRET", "test-only-value")
    market, client = market_from_env()
    assert isinstance(market, HttpMarketPort) and client is not None
    assert str(client.base_url) == DEFAULT_DATA_URL

    monkeypatch.setenv(DATA_URL_ENV, "http://data.internal")
    _, client = market_from_env()
    assert client is not None and str(client.base_url) == "http://data.internal"
