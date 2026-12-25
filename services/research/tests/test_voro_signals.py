"""Signals from the bot runtime become VORO candidates with a forecast from tested evidence.

Evidence for V3-09.14 (the pipeline evaluates a candidate from a running strategy),
V3-09.16 (a stable signal ID; a repeat is not a second candidate), V3-09.23 (a missing
input is recorded as missing, never filled in) and rule 3 (nothing a caller sends can set a
forecast or a confidence).
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_passport.keys import KeyRing, generate_signing_key
from aadhi_passport.main import create_app as create_passport_app
from aadhi_research.main import create_app
from aadhi_research.voro import forecast
from aadhi_research.voro.forecast import NoTestedForecast
from aadhi_research.voro.ports import HttpPassportPort, InMemoryCandidateStore, MarketUnavailable
from aadhi_research.voro.service import VoroService
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient
from hypothesis import given, settings
from hypothesis import strategies as st

pytestmark = [
    pytest.mark.req("V3-09.14", "V3-09.16", "V3-09.23"),
    pytest.mark.at("AT-13"),
]

T0 = datetime(2026, 12, 23, 9, 30, tzinfo=UTC)
INSTRUMENT, OTHER_INSTRUMENT = new_id("instrument"), new_id("instrument")
VERSION = new_id("strategy_version")


def stamp(moment: datetime) -> str:
    return moment.isoformat().replace("+00:00", "Z")


def trade(
    gross: str | Decimal,
    *,
    net: str | Decimal | None = None,
    sample: str = "OUT",
    side: str = "BUY",
    instrument: str = INSTRUMENT,
    hours: int = 4,
    n: int = 0,
) -> dict[str, Any]:
    entry = T0 - timedelta(days=60) + timedelta(days=n)
    gross = Decimal(str(gross))
    return {
        "instrument_id": instrument, "side": side, "entry_time": stamp(entry),
        "exit_time": stamp(entry + timedelta(hours=hours)), "entry_price": "1000",
        "exit_price": format(1000 * (1 + gross), "f"), "quantity": "10",
        "net_return": format(Decimal(str(net)) if net is not None else gross - Decimal("0.002"), "f"),
        "gross_return": format(gross, "f"), "fold": 1, "sample": sample,
    }  # fmt: skip


def evidence(trades: list[dict[str, Any]], **changes: Any) -> models.BacktestTrades:
    return models.BacktestTrades.model_validate(
        {
            "backtest_id": changes.pop("backtest_id", None) or new_id("backtest"),
            "strategy_version_id": VERSION, "currency": "INR", "interval": "1h",
            "dataset_hash": "ab" * 32, "gate_version": "research-gate@1",
            "verdict": "PASSES_RESEARCH_GATE", "trades": trades, "simulated": True, **changes,
        }
    )  # fmt: skip


def winning(n: int = 40) -> list[dict[str, Any]]:
    """Mostly gains of 3 to 5 %, one loss in eight."""
    return [
        trade(Decimal("-0.01") if i % 8 == 7 else Decimal("0.03") + Decimal(i % 3) / 100, n=i)
        for i in range(n)
    ]


# -- the forecast ------------------------------------------------------------------------


def test_the_forecast_is_the_out_of_sample_record_and_nothing_else() -> None:
    held = evidence(winning() + [trade("0.50", sample="IN", n=i) for i in range(30)])
    made = forecast.derive(held, instrument_id=INSTRUMENT, side="BUY")
    moves = [Decimal(t["gross_return"]) for t in winning()]
    assert made.trades == 40
    assert made.expected_move == (sum(moves) / 40).quantize(Decimal("0.00000001"))
    assert Decimal(0) < made.low_move < made.expected_move < made.high_move < Decimal("0.05")
    assert made.horizon_seconds == 4 * 3600
    # 35 of 40 made money after costs. The confidence is the lower end of that share's range.
    assert Decimal("0.70") < made.confidence < Decimal("0.875")
    assert (made.backtest_id, made.dataset_hash) == (held.backtest_id, "ab" * 32)


def test_the_same_run_always_gives_the_same_forecast() -> None:
    held = evidence(winning())
    first = forecast.derive(held, instrument_id=INSTRUMENT, side="BUY")
    assert forecast.derive(held, instrument_id=INSTRUMENT, side="BUY") == first
    # Another run with the same trades is drawn with another seed, within the same range.
    other = forecast.derive(evidence(winning()), instrument_id=INSTRUMENT, side="BUY")
    assert other.expected_move == first.expected_move and other.confidence == first.confidence


@pytest.mark.parametrize(
    ("held", "why"),
    [
        (None, "No walk-forward backtest"),
        (evidence(winning(), verdict="LIKELY_OVERFIT"), "did not pass"),
        (evidence(winning(), trades_truncated=True), "not complete"),
        (evidence(winning(29)), "holds 29 out-of-sample trades"),
        (evidence([]), "holds 0 out-of-sample trades"),
        (evidence([trade("0.03", sample="IN", n=i) for i in range(60)]), "holds 0"),
        (evidence([trade("0.03", instrument=OTHER_INSTRUMENT, n=i) for i in range(60)]), "holds 0"),
        (evidence([trade("0.03", side="SELL", n=i) for i in range(60)]), "holds 0"),
    ],
)
def test_without_enough_tested_trades_there_is_no_forecast(held: Any, why: str) -> None:
    with pytest.raises(NoTestedForecast, match=why):
        forecast.derive(held, instrument_id=INSTRUMENT, side="BUY")


def test_a_sale_is_forecast_as_a_fall_in_price() -> None:
    held = evidence([{**t, "side": "SELL"} for t in winning()])
    made = forecast.derive(held, instrument_id=INSTRUMENT, side="SELL")
    prices = forecast.price_range(made, side="SELL", reference=Decimal(1000))
    assert prices is not None
    low, expected, high = prices
    assert low < expected < high < 1000
    assert expected == 1000 * (1 - made.expected_move)
    bought = forecast.price_range(made, side="BUY", reference=Decimal(1000))
    assert bought is not None and 1000 < bought[0] < bought[1] < bought[2]


moves = st.lists(st.decimals(min_value="-0.2", max_value="0.2", places=4), min_size=30, max_size=80)


@settings(max_examples=40, deadline=None)
@given(moves=moves, reference=st.decimals(min_value="0.5", max_value=100000, places=2))
def test_the_range_always_holds_the_expected_move(moves: list[Decimal], reference: Decimal) -> None:
    held = evidence([trade(m, n=i) for i, m in enumerate(moves)], backtest_id=new_id("backtest"))
    made = forecast.derive(held, instrument_id=INSTRUMENT, side="BUY")
    assert min(moves) <= made.low_move <= made.expected_move <= made.high_move <= max(moves)
    wins = sum(1 for m in moves if m - Decimal("0.002") > 0)
    assert 0 <= made.confidence <= Decimal(wins) / len(moves)
    for side in ("BUY", "SELL"):
        prices = forecast.price_range(made, side=side, reference=reference)
        assert prices is not None and 0 < prices[0] <= prices[1] <= prices[2]


# -- the route ---------------------------------------------------------------------------


class Tokens:
    def __init__(self) -> None:
        self.callers: dict[str, dict[str, Any]] = {}

    def add(self, token: str, tenant_id: str, **claims: Any) -> None:
        self.callers[token] = {"tenant_id": tenant_id, "sub": new_id("user"), **claims}

    async def verify(self, token: str) -> models.AccessTokenClaims:
        if token not in self.callers:
            raise ApiError.unauthenticated("Token is not valid.")
        now = int(time.time())
        base: dict[str, Any] = {
            "iss": "control", "aud": "aadhi", "exp": now + 300, "iat": now, "jti": "j",
            "roles": [], "mfa": True, "mode_ceiling": "PAPER", "actor_type": "USER",
        }  # fmt: skip
        return models.AccessTokenClaims.model_validate({**base, **self.callers[token]})


class Market:
    """Stands in for the market data service."""

    def __init__(self) -> None:
        self.down = False
        self.quoted = True
        self.status = "ACTIVE"
        self.listed = True

    async def quote(self, tenant_id: str, instrument_id: str) -> models.QuoteSnapshot | None:
        if self.down:
            raise MarketUnavailable("down")
        if not self.quoted:
            return None
        return models.QuoteSnapshot.model_validate(
            {"as_of": stamp(T0), "bid": "999.50", "ask": "1000.50", "bid_size": "5000",
             "ask_size": "5000", "snapshot_id": "SYNTHETIC:q:1", "stale": False}
        )  # fmt: skip

    async def instrument(self, tenant_id: str, instrument_id: str) -> models.Instrument | None:
        if self.down:
            raise MarketUnavailable("down")
        if not self.listed:
            return None
        return models.Instrument.model_validate(
            {"instrument_id": instrument_id, "symbol": "TEST", "venue": "PAPER",
             "asset_class": "EQUITY", "quote_currency": "INR", "tick_size": "0.05",
             "lot_size": "1", "status": self.status, "data_source": "SYNTHETIC"}
        )  # fmt: skip


class Runs:
    """Stands in for the backtest service's stored, gate-passing runs."""

    def __init__(self) -> None:
        self.by_version: dict[tuple[str, str], models.BacktestTrades] = {}
        self.asked: list[tuple[str, str]] = []

    async def trade_evidence(self, tenant_id: str, strategy_version_id: str) -> models.BacktestTrades | None:  # fmt: skip
        self.asked.append((tenant_id, strategy_version_id))
        return self.by_version.get((tenant_id, strategy_version_id))


class World:
    def __init__(self) -> None:
        self.tenant, self.other = new_id("tenant"), new_id("tenant")
        self.account = new_id("account")
        tokens = Tokens()
        tokens.add("oms", self.tenant, actor_type="SERVICE", scopes=["service:oms"])
        tokens.add("oms-other", self.other, actor_type="SERVICE", scopes=["service:oms"])
        tokens.add("research", self.tenant, actor_type="SERVICE", scopes=["service:research"])
        tokens.add("trader", self.tenant, roles=["RETAIL_TRADER"], account_ids=[self.account])
        tokens.add("risk", self.tenant, roles=["RISK_OFFICER"])
        for tenant in (self.tenant, self.other):
            tokens.add(f"research@{tenant}", tenant, actor_type="SERVICE", scopes=["service:research"])  # fmt: skip
        key = generate_signing_key(T0 - timedelta(days=1))
        passport_app = create_passport_app(
            signing_key=key, keys=KeyRing([key.public_record()]), token_verifier=tokens,
            clock=lambda: T0,
        )  # fmt: skip
        self.passport = TestClient(passport_app)
        self.passport_calls = 0

        async def count(request: httpx.Request) -> None:
            self.passport_calls += 1

        async def token_for(tenant_id: str) -> str:
            return f"research@{tenant_id}"

        http = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=passport_app), base_url="http://passport",
            event_hooks={"request": [count]},
        )  # fmt: skip
        self.market = Market()
        self.runs = Runs()
        self.run = evidence(winning())
        self.runs.by_version[(self.tenant, VERSION)] = self.run
        self.store = InMemoryCandidateStore()
        voro = VoroService(
            self.store, HttpPassportPort(http, token_for), clock=lambda: T0, market=self.market
        )
        self.client = TestClient(
            create_app(voro=voro, trade_evidence=self.runs, token_verifier=tokens)
        )
        self._n = 0

    def signal(self, **changes: Any) -> dict[str, Any]:
        body: dict[str, Any] = {
            "account_id": self.account, "strategy_version_id": VERSION,
            "instrument_id": INSTRUMENT, "venue_id": "PAPER", "asset_class": "EQUITY",
            "side": "BUY", "quantity": "100", "currency": "INR",
            "bar_time": stamp(T0 - timedelta(seconds=30)),
            "expiry_time": stamp(T0 + timedelta(hours=1)), "mode": "PAPER",
        }  # fmt: skip
        body.update(changes)
        return {k: v for k, v in body.items() if v is not ...}

    def send(self, body: dict[str, Any] | None = None, token: str = "oms", key: str | None = None) -> Any:  # fmt: skip
        self._n += 1
        return self.client.post(
            "/internal/v1/signals",
            json=body or self.signal(),
            headers={
                "Authorization": f"Bearer {token}",
                "Idempotency-Key": key or f"signal-test-key-{self._n:08d}",
            },
        )

    def frozen(self, candidate_id: str, token: str = "trader") -> Any:
        return self.client.get(
            f"/v1/opportunities/{candidate_id}/snapshot",
            headers={"Authorization": f"Bearer {token}"},
        )

    def listed(self) -> list[dict[str, Any]]:
        page = self.client.get("/v1/opportunities", headers={"Authorization": "Bearer trader"})
        return page.json()["items"]  # type: ignore[no-any-return]


@pytest.fixture
def world() -> World:
    return World()


def test_a_signal_with_tested_evidence_becomes_a_recorded_candidate(world: World) -> None:
    response = world.send()
    assert response.status_code == 201, response.text
    body = response.json()
    candidate = body["candidate"]
    made = forecast.derive(world.run, instrument_id=INSTRUMENT, side="BUY")
    assert candidate["decision_code"] == "PROPOSED", candidate
    assert candidate["strategy_version"] == VERSION
    assert candidate["calibration_ref"] == world.run.backtest_id
    assert candidate["model_version"] == "backtest-evidence@1"
    assert Decimal(candidate["confidence"]) == made.confidence
    shown = candidate["forecast_range"]
    assert Decimal(shown["expected"]) == Decimal(1000) * (1 + made.expected_move)
    assert Decimal(shown["low"]) == Decimal(1000) * (1 + made.low_move)
    assert shown["horizon_seconds"] == 4 * 3600
    # What it was worked out from is frozen, the price history's version included.
    frozen = world.frozen(candidate["candidate_id"]).json()
    assert candidate["feature_snapshot_id"] == frozen["feature_snapshot_id"]
    assert frozen["snapshot"]["dataset_hash"] == "ab" * 32
    assert len(frozen["tested_trades"]["trades"]) == made.trades == 40
    assert {c["name"]: c["result"] for c in frozen["checks"]} == dict.fromkeys(
        ("CONTENT", "SIGNED_RECORD", "INPUTS", "FORECAST"), "PASSED"
    )
    assert frozen["intact"] is True and frozen["simulated"] is True
    assert frozen.get("sharing_notice") is None
    assert body["simulated"] is True and body["duplicate"] is False
    assert world.runs.asked == [(world.tenant, VERSION)]
    # Signed and kept in the Passport, and shown on the Opportunities screen.
    assert world.passport_calls > 0
    [seen] = world.listed()
    assert seen["candidate_id"] == candidate["candidate_id"]
    timeline = world.passport.get(
        f"/v1/decisions/{candidate['decision_id']}/timeline", headers={"Authorization": "Bearer risk"}
    )  # fmt: skip
    assert timeline.status_code == 200 and timeline.json()["events"]


def test_nothing_a_caller_sends_can_set_the_forecast(world: World) -> None:
    for extra in (
        {"confidence": "0.99"},
        {"forecast_range": {"low": "1", "expected": "5000", "high": "9000", "horizon_seconds": 60}},
        {"calibration_ref": "trust-me"},
        {"quote": {"as_of": stamp(T0), "bid": "1", "ask": "2"}},
        {"eligibility_status": "ELIGIBLE"},
        {"tenant_id": world.other},
    ):
        refused = world.send(world.signal(**extra))
        assert refused.status_code == 422, extra
    assert world.listed() == [] and world.passport_calls == 0


def test_without_a_tested_forecast_there_is_no_candidate(world: World) -> None:
    for version, held in (
        (new_id("strategy_version"), None),
        (VERSION, evidence(winning(12))),
        (VERSION, evidence(winning(), verdict="LIKELY_OVERFIT")),
    ):
        if held is not None:
            world.runs.by_version[(world.tenant, VERSION)] = held
        refused = world.send(world.signal(strategy_version_id=version))
        assert refused.status_code == 422, refused.text
        problem = refused.json()
        assert problem["reason_codes"] == ["NO_TESTED_FORECAST"]
        assert "research gate" in problem["detail"] or "out-of-sample" in problem["detail"]
    assert world.listed() == [] and world.passport_calls == 0


def test_evidence_is_read_for_the_callers_own_workspace_only(world: World) -> None:
    refused = world.send(token="oms-other")
    assert refused.status_code == 422
    assert refused.json()["reason_codes"] == ["NO_TESTED_FORECAST"]
    assert world.runs.asked == [(world.other, VERSION)]


def test_only_the_bot_runtime_may_send_a_signal(world: World) -> None:
    for token in ("research", "trader", "risk"):
        assert world.send(token=token).status_code == 403, token
    unsigned = world.client.post(
        "/internal/v1/signals", json=world.signal(), headers={"Idempotency-Key": "k" * 20}
    )
    assert unsigned.status_code == 401
    # And the bot runtime cannot use this to submit a forecast of its own.
    direct = world.client.post(
        "/internal/v1/opportunities",
        json={"account_id": world.account},
        headers={"Authorization": "Bearer oms", "Idempotency-Key": "direct-key-00000001"},
    )
    assert direct.status_code in (403, 422)
    assert world.listed() == []


def test_a_repeat_of_a_signal_is_answered_with_the_first_decision(world: World) -> None:
    first = world.send().json()
    again = world.send().json()
    assert again["duplicate"] is True
    assert again["candidate"]["candidate_id"] == first["candidate"]["candidate_id"]
    # The next candle is another signal; so is a named one.
    later = world.send(world.signal(bar_time=stamp(T0 - timedelta(seconds=10)))).json()
    assert later["duplicate"] is False
    named = [world.send(world.signal(signal_id="sig-42")).json() for _ in range(2)]
    assert [n["duplicate"] for n in named] == [False, True]
    assert len(world.listed()) == 3


def test_a_weak_record_is_recorded_as_no_trade(world: World) -> None:
    # Half the trades lose: the edge does not clear costs and the win rate is too low.
    weak = [trade("0.004" if i % 2 else "-0.003", n=i) for i in range(40)]
    world.runs.by_version[(world.tenant, VERSION)] = evidence(weak)
    body = world.send().json()
    assert body["candidate"]["decision_code"] == "NO_TRADE"
    assert set(body["candidate"]["reason_codes"]) & {"COST_EXCEEDS_EDGE", "LOW_CONFIDENCE"}
    assert Decimal(body["candidate"]["confidence"]) < Decimal("0.55")


def test_a_missing_quote_or_unlisted_instrument_is_recorded_not_filled_in(world: World) -> None:
    world.market.quoted = False
    body = world.send().json()
    candidate = body["candidate"]
    assert candidate["decision_code"] == "NO_TRADE"
    assert "INCOMPLETE_EVIDENCE" in candidate["reason_codes"]
    assert candidate["forecast_range"] is None
    assert Decimal(candidate["confidence"]) > 0  # the tested record is still shown
    world.market.quoted, world.market.listed = True, False
    unlisted = world.send(world.signal(signal_id="s2")).json()["candidate"]
    assert unlisted["decision_code"] == "NO_TRADE"
    assert unlisted["eligibility_status"] == "UNKNOWN"


def test_a_suspended_or_mismatched_instrument_is_rejected(world: World) -> None:
    world.market.status = "SUSPENDED"
    suspended = world.send().json()["candidate"]
    assert (suspended["decision_code"], suspended["reason_codes"]) == ("REJECTED", ["INELIGIBLE"])
    world.market.status = "ACTIVE"
    wrong = world.send(world.signal(asset_class="CRYPTO_SPOT", signal_id="s3")).json()["candidate"]
    assert wrong["decision_code"] == "REJECTED"


def test_nothing_is_decided_when_market_data_is_down(world: World) -> None:
    world.market.down = True
    assert world.send().status_code == 503
    assert world.listed() == [] and world.passport_calls == 0


def test_a_live_mode_is_refused(world: World) -> None:
    refused = world.send(world.signal(mode="LIVE"))
    assert refused.status_code in (403, 409, 422), refused.text
    assert world.listed() == []
