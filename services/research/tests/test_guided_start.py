"""Guided start: an amount and an accepted loss in, tested candidates and at most one
suggestion out, by fixed rules that never look at a return."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_research import cli
from aadhi_research.guided import rules
from aadhi_research.guided.autopilot import next_check
from aadhi_research.guided.ports import (
    HttpInstrumentFinder,
    InMemoryGuidedStore,
    PostgresGuidedStore,
)
from aadhi_research.guided.service import STALE_AFTER
from aadhi_research.main import create_app
from aadhi_research.strategy.sdk import Bar
from aadhi_research.strategy.spec import parse_spec
from aadhi_research.strategy.store import InMemoryResearchStore
from aadhi_sdk import testing
from aadhi_sdk.db import Database, migrate
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from aadhi_sdk.testing import TokenFactory
from fastapi.testclient import TestClient
from hypothesis import given
from hypothesis import strategies as st

from .conftest import NOW, Market, make_bars

D = Decimal
R = models.Role
pytestmark = [pytest.mark.req("V3-08.10", "V3-25.01"), pytest.mark.at("AT-04", "AT-14")]
START = NOW.replace(hour=0, minute=0) - timedelta(days=rules.LOOKBACK_DAYS)


class Finder:
    """Finds instruments in the test market, as the data service would for this caller."""

    def __init__(self, market: Market) -> None:
        self.market = market
        self.hidden: set[str] = set()

    async def find(self, token: str, venue: str, symbol: str) -> models.Instrument | None:
        if self.market.down:
            raise ApiError.dependency_unavailable("The market data service")
        for instrument in self.market.instruments.values():
            if instrument.venue == venue and instrument.symbol == symbol and symbol not in self.hidden:  # fmt: skip
                return instrument
        return None


class Guided:
    def __init__(
        self,
        *,
        crypto: list[Bar] | None = None,
        shares: list[Bar] | None = None,
        monitor: Any = None,
    ) -> None:
        self.market = Market()
        self.btc = self.market.add(
            "BTCINR", crypto if crypto is not None else make_bars(rules.LOOKBACK_DAYS, start=START, price="5000000", tick="1", seed=3),
            asset_class="CRYPTO_SPOT", tick_size="1", lot_size="0.00001", min_quantity="0.00001",
            min_notional={"amount": "100", "currency": "INR"},
        )  # fmt: skip
        self.etf = self.market.add(
            "SIMINDEXETF", shares if shares is not None else make_bars(rules.LOOKBACK_DAYS, start=START, price="250", tick="0.01", seed=5),
            asset_class="ETF", tick_size="0.01",
        )  # fmt: skip
        self.finder = Finder(self.market)
        self.tokens = TokenFactory()
        self.tenant, self.user = new_id("tenant"), new_id("user")
        self.now = NOW
        self.store = InMemoryResearchStore()
        self.app = create_app(
            store=self.store, market=self.market, token_verifier=self.tokens.verifier(),
            clock=lambda: self.now, guided_instruments=self.finder, guided_monitor=monitor,
        )  # fmt: skip
        self.client = TestClient(self.app)
        self._keys = 0

    def headers(self, role: models.Role = R.RETAIL_TRADER, *, key: str | None = "", subject: str | None = None, tenant: str | None = None) -> dict[str, str]:  # fmt: skip
        token = self.tokens.token(tenant_id=tenant or self.tenant, roles=[role], subject=subject or self.user)  # fmt: skip
        headers = {"Authorization": f"Bearer {token}"}
        if key is not None:
            self._keys += 1
            headers["Idempotency-Key"] = key or f"guided-test-key-{self._keys:08d}"
        return headers

    def post(self, amount: str = "10000", loss: str = "10", **extra: Any) -> httpx.Response:
        headers = extra.pop("headers", None) or self.headers()
        body = {"amount": {"amount": amount, "currency": extra.pop("currency", "INR")}, "max_loss_pct": loss, **extra}  # fmt: skip
        return self.client.post("/v1/guided-start/plans", json=body, headers=headers)

    def plan(self, amount: str = "10000", loss: str = "10", **extra: Any) -> dict[str, Any]:
        """Ask for a plan and return it as it stands once its tests have run."""
        accepted = self.post(amount, loss, **extra)
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["status"] == "TESTING"
        return self.read(accepted.json()["guided_start_id"])

    def read(self, plan_id: str, **kwargs: Any) -> dict[str, Any]:
        found = self.client.get(f"/v1/guided-start/plans/{plan_id}", headers=self.headers(key=None, **kwargs))  # fmt: skip
        assert found.status_code == 200, found.text
        return found.json()  # type: ignore[no-any-return]


@pytest.fixture
def guided() -> Guided:
    return Guided()


def candidate(**values: Any) -> models.GuidedStartCandidate:
    base: dict[str, Any] = {
        "candidate_id": "c", "market": "CRYPTO_SPOT", "template_id": "t", "title": "T",
        "description": "", "risks": [], "instrument_id": new_id("instrument"), "symbol": "BTCINR",
        "strategy_id": new_id("strategy"), "strategy_version_id": new_id("strategy_version"),
        "spec_hash": "0" * 64, "status": "TESTED", "checks": [], "simulated": True,
        "verdict": "PASSES_RESEARCH_GATE", "worst_fall_pct": "5", "trades": 40,
    }  # fmt: skip
    made = models.GuidedStartCandidate.model_validate({**base, **values})
    made.checks = rules.checks(made, D(10))
    made.suitable = all(check.passed for check in made.checks)
    return made


# -- the limits -----------------------------------------------------------------------------


def test_the_accepted_loss_becomes_money_and_two_limits_that_each_take_half() -> None:
    """Half is the limit on closed losses. The other half is what the holdings lose when all are sold at their stops: a stop of 20 percent on a quarter of the money is 5 percent of it."""
    limits = rules.limits(models.Money(amount=D("10000"), currency="INR"), D(10))
    assert limits.possible_loss.amount == D("1000.00")
    assert limits.loss_limit.amount == D("500.00") and limits.stop_loss_pct == D(20)
    assert limits.in_use_pct == D("25.00") and "25% of that in holdings" in limits.statement
    most = rules.limits(models.Money(amount=D("10000"), currency="INR"), D(30))
    assert most.in_use_pct == D("75.00") and most.stop_loss_pct == D(20)
    assert limits.capital.amount == D("10000")
    assert limits.bot_capital.amount == D("9523.80")
    assert "not a guarantee" in limits.statement and "9523.80" in limits.statement


@given(
    amount=st.decimals(min_value=D("1"), max_value=D("100000000"), places=2),
    pct=st.decimals(min_value=D("2"), max_value=D("30"), places=2),
)
def test_limits_never_exceed_what_the_person_accepts(amount: Decimal, pct: Decimal) -> None:
    """Rounding only ever goes the cautious way, whatever the amount."""
    limits = rules.limits(models.Money(amount=amount, currency="INR"), pct)
    assert limits.possible_loss.amount <= amount * pct / 100
    assert limits.loss_limit.amount * 2 <= limits.possible_loss.amount
    assert limits.loss_limit.amount <= amount
    # Every holding sold at its stop loses at most half of what is accepted.
    assert limits.in_use_pct is not None and 0 < limits.in_use_pct <= 100
    assert limits.in_use_pct * limits.stop_loss_pct / 100 * 2 <= pct
    assert limits.in_use_pct == 100 or limits.in_use_pct * limits.stop_loss_pct / 100 * 2 > pct - D("0.01")  # fmt: skip
    assert limits.possible_loss.amount == limits.possible_loss.amount.quantize(D("0.01"))
    # A buy of the bot's whole budget, counted 5% above the price, still fits the permission.
    assert limits.bot_capital.amount * D("1.05") <= amount
    assert limits.bot_capital.amount > amount * D("0.95") - D("0.01")


def test_an_amount_too_small_for_a_loss_limit_is_refused_in_plain_words(guided: Guided) -> None:
    """Risk refuses a permission whose loss limit is zero, so the plan is not made at all."""
    refused = guided.post(amount="0.50", loss="2")
    assert refused.status_code == 422 and refused.json()["code"] == "VALIDATION_FAILED"
    assert "too small" in refused.text


def test_a_candidate_is_its_template_with_only_the_stop_and_the_share_in_use_changed() -> None:
    """The rules of a template are not touched. Somebody who accepts a third of the loss holds a third as much (a quarter against three quarters): of the money, and of each purchase sized by movement."""
    third = rules.limits(models.Money(amount=D("10000"), currency="INR"), D(10))
    whole = rules.limits(models.Money(amount=D("10000"), currency="INR"), D(30))
    assert rules.TEMPLATE_IDS == ("breakout-channel-sized", "trend-long-averages-sized")
    for template_id in rules.TEMPLATE_IDS:
        original = rules.template(template_id).spec
        before = str(original)
        changed, full = rules.candidate_spec(template_id, third), rules.candidate_spec(template_id, whole)  # fmt: skip
        assert changed["risk"]["stop_loss_pct"] == full["risk"]["stop_loss_pct"] == "20"
        assert (changed["params"]["allocation_pct"], full["params"]["allocation_pct"]) == ("25", "75")  # fmt: skip
        assert original["params"]["sizing"]["move_pct"] == "1", (
            "one percent of the account per usual move"
        )
        assert (changed["params"]["sizing"]["move_pct"], full["params"]["sizing"]["move_pct"]) == ("0.25", "0.75")  # fmt: skip
        for spec in (changed, full):
            same = {k: v for k, v in spec["params"].items() if k not in ("allocation_pct", "sizing")}  # fmt: skip
            assert same == {k: v for k, v in original["params"].items() if k not in ("allocation_pct", "sizing")}  # fmt: skip
            assert {k: v for k, v in spec.items() if k not in ("risk", "params")} == {k: v for k, v in original.items() if k not in ("risk", "params")}  # fmt: skip
        assert str(original) == before, "the template itself is left alone"


@given(pct=st.decimals(min_value=D("2"), max_value=D("30"), places=2))
def test_the_rules_of_every_accepted_loss_are_valid_and_hold_no_more_than_their_share(pct: Decimal) -> None:  # fmt: skip
    """Whatever loss is accepted, each candidate's rules pass the checks of the strategy registry, and the usual daily move of a purchase is never more than the template's own scaled by the share in use."""
    limits = rules.limits(models.Money(amount=D("10000"), currency="INR"), pct)
    for template_id in rules.TEMPLATE_IDS:
        template = rules.template(template_id)
        spec = parse_spec(rules.candidate_spec(template_id, limits), kind=template.kind)
        assert spec.params.allocation_pct == limits.in_use_pct  # type: ignore[union-attr]
        sizing = spec.params.sizing  # type: ignore[union-attr]
        assert sizing is not None and 0 < sizing.move_pct <= D(template.spec["params"]["sizing"]["move_pct"]) * limits.in_use_pct / 100  # fmt: skip


# -- the choice -----------------------------------------------------------------------------


def test_the_choice_is_the_suitable_candidate_that_fell_least_never_the_one_that_made_most() -> (
    None
):
    richer = candidate(candidate_id="richer", worst_fall_pct="9", return_pct="80")
    calmer = candidate(candidate_id="calmer", worst_fall_pct="4", return_pct="3")
    failed = candidate(candidate_id="failed", worst_fall_pct="1", verdict="BASELINE_STRONGER", return_pct="200")  # fmt: skip
    assert rules.choose([richer, calmer, failed]) == ("SUGGESTED", "calmer", None)


def test_a_fall_beyond_the_accepted_loss_is_not_suitable_even_when_the_gate_passed() -> None:
    deep = candidate(worst_fall_pct="10.01")
    assert deep.suitable is False
    assert [c.code for c in deep.checks if not c.passed] == ["FALL_WITHIN_ACCEPTED_LOSS"]
    assert candidate(worst_fall_pct="10").suitable is True


def test_when_none_is_suitable_nothing_is_suggested_and_practice_is_the_one_that_fell_least() -> (
    None
):
    a = candidate(candidate_id="a", verdict="NOT_PROFITABLE_AFTER_COSTS", worst_fall_pct="30")
    b = candidate(candidate_id="b", verdict="BASELINE_STRONGER", worst_fall_pct="12")
    idle = candidate(candidate_id="idle", verdict="NOT_ENOUGH_EVIDENCE", worst_fall_pct="0", trades=0)  # fmt: skip
    untested = candidate(candidate_id="x", status="NOT_TESTED", verdict=None, worst_fall_pct=None)
    assert rules.choose([a, b, idle, untested]) == ("NONE_SUITABLE", None, "b")
    assert rules.choose([untested]) == ("NONE_SUITABLE", None, None)


@given(
    st.lists(
        st.tuples(
            st.sampled_from(["PASSES_RESEARCH_GATE", "BASELINE_STRONGER", "NOT_ENOUGH_EVIDENCE"]),
            st.decimals(min_value=0, max_value=60, places=2),
            st.decimals(min_value=-90, max_value=900, places=2),
        ),
        min_size=1, max_size=6,
    )
)  # fmt: skip
def test_the_choice_does_not_change_when_only_returns_change(rows: list[tuple[str, Decimal, Decimal]]) -> None:  # fmt: skip
    made = [candidate(candidate_id=str(i), verdict=v, worst_fall_pct=f, return_pct=r) for i, (v, f, r) in enumerate(rows)]  # fmt: skip
    flat = [candidate(candidate_id=str(i), verdict=v, worst_fall_pct=f, return_pct="0") for i, (v, f, _) in enumerate(rows)]  # fmt: skip
    outcome, suggested, practice = rules.choose(made)
    assert rules.choose(flat) == (outcome, suggested, practice)
    if suggested is not None:
        chosen = made[int(suggested)]
        assert chosen.verdict is models.BacktestVerdict.PASSES_RESEARCH_GATE
        assert chosen.worst_fall_pct is not None and chosen.worst_fall_pct <= 10


# -- over HTTP ------------------------------------------------------------------------------


def test_a_plan_tests_every_candidate_of_both_markets_and_reports_each(guided: Guided) -> None:
    plan = guided.plan("10000", "10")
    assert plan["status"] == "DONE" and plan["simulated"] is True
    assert plan["rules_version"] == "guided-start@5" and plan["candidates_tried"] == 4
    assert [c["candidate_id"] for c in plan["candidates"]] == [
        f"{market}:{template}" for market in ("CRYPTO_SPOT:BTCINR", "SHARES:SIMINDEXETF") for template in rules.TEMPLATE_IDS
    ]  # fmt: skip
    assert plan["limits"]["possible_loss"] == {"amount": "1000.00", "currency": "INR"}
    assert plan["limits"]["loss_limit"] == {"amount": "500.00", "currency": "INR"}
    assert plan["limits"]["stop_loss_pct"] == "20" and plan["limits"]["in_use_pct"] == "25.00"
    assert len(plan["notes"]) == 4 and "not a forecast" in plan["notes"][0]
    for item in plan["candidates"]:
        assert item["simulated"] is True and item["status"] == "TESTED", item
        assert item["checks"][0] == {"code": "TESTED", "passed": True, "plain": item["checks"][0]["plain"]}  # fmt: skip
        assert item["worst_fall"]["currency"] == "INR" and item["costs"] is not None
        # Each test is a walk-forward test of the person's own amount, read from the registry.
        backtest = guided.client.get(f"/v1/backtests/{item['backtest_id']}", headers=guided.headers(key=None)).json()  # fmt: skip
        assert backtest["request"]["mode"] == "WALK_FORWARD" and backtest["request"]["holdout_from"] is None  # fmt: skip
        assert backtest["request"]["initial_capital"] == {"amount": "10000", "currency": "INR"}
        assert backtest["request"]["strategy_version_id"] == item["strategy_version_id"]
        assert backtest["spec_hash"] == item["spec_hash"]
        version = guided.client.get(f"/v1/strategy-versions/{item['strategy_version_id']}", headers=guided.headers(key=None)).json()  # fmt: skip
        assert version["version"]["spec"]["risk"]["stop_loss_pct"] == "20"
        assert version["version"]["spec"]["params"]["allocation_pct"] == "25"
        assert backtest["request"]["instrument_ids"] == item["instrument_ids"] == [item["instrument_id"]]  # fmt: skip
        assert version["version"].get("review") is None, "a guided start approves nothing"
        assert item["suitable"] == (item["verdict"] == "PASSES_RESEARCH_GATE" and D(item["worst_fall_pct"]) <= 10)  # fmt: skip


def test_a_pass_that_only_luck_explains_among_many_is_no_pass() -> None:
    """The best of many clears a bar that one alone rarely clears. What passed alone is held
    against the number tried, and the person is told which of the two it was."""
    figures = {"return_pct": "40", "return_low_pct": "5"}
    alone = rules.checks(candidate(**figures), D(10))
    assert [c.passed for c in alone] == [True, True, True]
    among = rules.checks(candidate(**figures), D(10), 20)
    assert [(c.code.value, c.passed) for c in among] == [("TESTED", True), ("RESEARCH_GATE", False), ("FALL_WITHIN_ACCEPTED_LOSS", True)]  # fmt: skip
    assert "20 strategies were tried" in among[1].plain and "by luck" in among[1].plain
    strong = rules.checks(candidate(return_pct="80", return_low_pct="45"), D(10), 20)
    assert strong[1].passed and "20 strategies were tried" in strong[1].plain
    missing = rules.checks(candidate(return_pct="80"), D(10), 20)
    assert missing[1].passed is False, "without a range nothing is known about luck"
    failed = rules.checks(candidate(return_pct="80", return_low_pct="45", verdict="BASELINE_STRONGER"), D(10), 20)  # fmt: skip
    assert failed[1].passed is False, "a wide margin does not replace the gate"


def test_a_list_made_after_others_failed_counts_all_of_them(guided: Guided) -> None:
    """Version 5 tries two to four strategies whose numbers come from no price file, but whoever
    chose them had seen 77 others tried. Its strategies pass by the margin of all of them,
    never by that of two, and the person is told so in words."""
    plan = models.GuidedStartPlan.model_validate(guided.plan("10000", "10"))
    assert plan.rules_version == "guided-start@5" and plan.candidates_tried == 4
    assert rules.tried_before(plan.rules_version) == 77 and rules.tried_together(plan) == 81

    def made_with(version: str, tried: int) -> models.GuidedStartPlan:
        return models.GuidedStartPlan.model_validate(
            {**plan.model_dump(by_alias=True), "rules_version": version, "candidates_tried": tried}
        )

    assert rules.tried_together(made_with("guided-start@5", 2)) == 79
    assert rules.tried_together(made_with("guided-start@6", 2)) == 79, "a later list inherits them"
    # Plans of earlier versions keep the margin their person approved.
    assert rules.tried_together(made_with("guided-start@4", 2)) == 22
    assert rules.tried_together(made_with("guided-start@3", 20)) == 20
    assert rules.tried_together(made_with("guided-start@2", 20)) == 1
    # What only just held among twenty holds no longer, and never the other way round.
    figures = {"return_pct": "40", "return_low_pct": "15"}
    assert rules.checks(candidate(**figures), D(10), 20)[1].passed
    new = rules.checks(candidate(**figures), D(10), 79, 77)
    assert new[1].passed is False
    assert rules.holds_among(2, D(40), D(10)) and not rules.holds_among(79, D(40), D(10))
    assert "79 strategies were tried, 77 of them before this list was made" in new[1].plain
    assert any("Everything tried before this list was made" in note for note in rules.NOTES)


@given(result=st.decimals(min_value=-99, max_value=900, places=4), low=st.decimals(min_value=-99, max_value=900, places=4), own=st.integers(1, 8))  # fmt: skip
def test_no_result_passes_a_later_version_that_would_not_pass_an_earlier_one(result: Decimal, low: Decimal, own: int) -> None:  # fmt: skip
    if rules.holds_among(own + rules.tried_before("guided-start@5"), result, low):
        assert rules.holds_among(own + rules.tried_before("guided-start@4"), result, low)
    if rules.holds_among(own + rules.tried_before("guided-start@4"), result, low):
        assert rules.holds_among(20, result, low)


@given(
    result=st.decimals(min_value=-99, max_value=900, places=4),
    low=st.decimals(min_value=-99, max_value=900, places=4),
    tried=st.integers(2, 60), more=st.integers(0, 60),
)  # fmt: skip
def test_the_more_are_tried_the_harder_it_is_and_never_easier_than_the_gate(result: Decimal, low: Decimal, tried: int, more: int) -> None:  # fmt: skip
    if rules.holds_among(tried + more, result, low):
        assert rules.holds_among(tried, result, low)
        assert result > 0 and low > 0, "the gate's own question is answered yes as well"


def test_random_prices_give_no_suggestion_and_say_so_first(guided: Guided) -> None:
    """Prices without a pattern: the honest answer is that nothing passed."""
    plan = guided.plan()
    assert plan["outcome"] == "NONE_SUITABLE" and plan["suggested_candidate_id"] is None
    assert plan["plain_reason"].startswith("No strategy passed.")
    assert "4 were tested" in plan["plain_reason"]
    practice = next(c for c in plan["candidates"] if c["candidate_id"] == plan["practice_candidate_id"])  # fmt: skip
    assert practice["suitable"] is False and practice["trades"] > 0
    traded = [c for c in plan["candidates"] if c["trades"]]
    assert D(practice["worst_fall_pct"]) == min(D(c["worst_fall_pct"]) for c in traded)


def test_no_wording_promises_a_result(guided: Guided) -> None:
    plan = guided.plan()
    text = " ".join(
        [plan["plain_reason"], plan["limits"]["statement"], *plan["notes"]]
        + [check["plain"] for c in plan["candidates"] for check in c["checks"]]
    ).lower()
    for phrase in ("guarantee", "will make", "be profitable", "assured", "safe"):
        assert phrase not in text.replace("not a guarantee", "").replace("does not mean a strategy will make money", ""), phrase  # fmt: skip


def test_one_market_can_be_asked_for_and_a_hidden_instrument_is_not_offered(guided: Guided) -> None:
    plan = guided.plan(market="CRYPTO_SPOT")
    assert {c["market"] for c in plan["candidates"]} == {"CRYPTO_SPOT"} and plan["candidates_tried"] == 2  # fmt: skip
    guided.finder.hidden.add("BTCINR")
    assert {c["market"] for c in guided.plan()["candidates"]} == {"SHARES"}
    refused = guided.post(market="CRYPTO_SPOT")
    assert refused.status_code == 422 and refused.json()["code"] == "UNSUPPORTED_OPERATION"


def test_an_amount_too_small_to_trade_is_tested_and_found_unsuitable() -> None:
    world = Guided(shares=make_bars(rules.LOOKBACK_DAYS, start=START, price="5000", seed=5))
    plan = world.plan("900", "10", market="SHARES")
    assert plan["outcome"] == "NONE_SUITABLE" and plan["practice_candidate_id"] is None
    assert all(c["trades"] == 0 and c["suitable"] is False for c in plan["candidates"])


def test_too_little_history_is_said_plainly_and_nothing_is_suggested() -> None:
    world = Guided(crypto=make_bars(30, start=NOW - timedelta(days=40), price="5000000", tick="1"))
    plan = world.plan(market="CRYPTO_SPOT")
    assert plan["status"] == "DONE" and plan["outcome"] == "NONE_SUITABLE"
    assert plan["plain_reason"] == "No strategy could be tested, so none is suggested."
    for item in plan["candidates"]:
        assert item["status"] == "NOT_TESTED" and item["not_tested_reason"] and item["suitable"] is False  # fmt: skip


def test_the_same_request_again_is_the_same_plan_and_tests_nothing_twice(guided: Guided) -> None:
    headers = guided.headers(key="guided-test-repeat-0001")
    first = guided.post(headers=headers).json()
    again = guided.post(headers=headers).json()
    assert again["guided_start_id"] == first["guided_start_id"] and again["status"] == "DONE"
    listed = guided.client.get("/v1/backtests", headers=guided.headers(key=None)).json()["items"]
    assert len(listed) == 4
    other = guided.post("20000", headers=headers)
    assert other.status_code == 409


def test_a_second_guided_start_reuses_the_strategies_and_counts_the_earlier_attempts(guided: Guided) -> None:  # fmt: skip
    first = guided.plan("10000", "10", market="SHARES")
    same = guided.plan("10000", "10", market="SHARES")
    other = guided.plan("10000", "20", market="SHARES")
    strategies = guided.client.get("/v1/strategies", headers=guided.headers(key=None)).json()["items"]  # fmt: skip
    assert len(strategies) == 2 and all(s["name"].startswith("Guided start: ") for s in strategies)
    for a, b, c in zip(first["candidates"], same["candidates"], other["candidates"], strict=True):
        assert a["strategy_version_id"] == b["strategy_version_id"] != c["strategy_version_id"]
        assert a["strategy_id"] == c["strategy_id"]
        assert (a["attempts_before_this"], b["attempts_before_this"], c["attempts_before_this"]) == (0, 1, 2)  # fmt: skip


@pytest.mark.parametrize(
    ("amount", "loss", "currency"),
    [("0", "10", "INR"), ("-5", "10", "INR"), ("1000", "1.99", "INR"), ("1000", "30.01", "INR"),
     ("1000", "5.001", "INR"), ("1000", "10", "USDT"), ("100000001", "10", "INR")],
)  # fmt: skip
def test_requests_outside_the_rules_are_refused_and_keep_nothing(guided: Guided, amount: str, loss: str, currency: str) -> None:  # fmt: skip
    assert guided.post(amount, loss, currency=currency).status_code == 422
    assert guided.client.get("/v1/strategies", headers=guided.headers(key=None)).json()["items"] == []  # fmt: skip


def test_a_number_as_a_float_or_a_tenant_in_the_body_is_refused(guided: Guided) -> None:
    body = {"amount": {"amount": "1000", "currency": "INR"}, "max_loss_pct": "10", "tenant_id": new_id("tenant")}  # fmt: skip
    assert guided.client.post("/v1/guided-start/plans", json=body, headers=guided.headers()).status_code == 422  # fmt: skip


def test_only_a_person_who_may_build_strategies_starts_one_and_a_key_is_needed(guided: Guided) -> None:  # fmt: skip
    assert guided.post(headers=guided.headers(R.RISK_OFFICER)).status_code == 403
    assert guided.post(headers=guided.headers(key=None)).status_code == 400
    path = f"/v1/guided-start/plans/{new_id('guided_start')}"
    assert guided.client.get(path).status_code == 401
    assert guided.client.post("/v1/guided-start/plans", json={}, headers={"Idempotency-Key": "guided-test-no-token-01"}).status_code == 401  # fmt: skip


def test_a_plan_belongs_to_its_tenant_and_its_author(guided: Guided) -> None:
    plan = guided.plan(market="CRYPTO_SPOT")
    path = f"/v1/guided-start/plans/{plan['guided_start_id']}"
    assert guided.client.get(path, headers=guided.headers(key=None, tenant=new_id("tenant"))).status_code == 404  # fmt: skip
    assert guided.client.get(path, headers=guided.headers(key=None, subject=new_id("user"))).status_code == 404  # fmt: skip
    assert guided.read(plan["guided_start_id"], role=R.RISK_OFFICER, subject=new_id("user"))["status"] == "DONE"  # fmt: skip


def test_a_person_finds_their_own_plans_again_newest_first_and_nobody_elses(guided: Guided) -> None:
    def mine(**who: Any) -> list[dict[str, Any]]:
        answer = guided.client.get("/v1/guided-start/plans", headers=guided.headers(key=None, **who))  # fmt: skip
        assert answer.status_code == 200, answer.text
        items: list[dict[str, Any]] = answer.json()["items"]
        return items

    assert mine() == []
    first, second = guided.plan(market="SHARES"), guided.plan(market="CRYPTO_SPOT")
    found = mine()
    assert {item["guided_start_id"] for item in found} == {first["guided_start_id"], second["guided_start_id"]}  # fmt: skip
    for item in found:
        plan = guided.read(item["guided_start_id"])
        assert item["status"] == "DONE" and item["outcome"] == plan["outcome"]
        assert item["autopilot_status"] is None and item["simulated"] is True
        assert item["strategy_version_ids"] == [c["strategy_version_id"] for c in plan["candidates"] if c.get("backtest_id")]  # fmt: skip
    # Not even someone who oversees the workspace: this list is what the caller left half way.
    assert mine(subject=new_id("user"), role=R.TENANT_ADMIN) == []
    assert mine(tenant=new_id("tenant")) == []


def test_a_data_service_that_is_down_refuses_the_plan(guided: Guided) -> None:
    guided.market.down = True
    assert guided.post().status_code == 503


async def test_a_plan_cut_off_before_its_tests_finished_reads_as_failed(guided: Guided) -> None:
    accepted = guided.post(market="CRYPTO_SPOT").json()
    stored = guided.client.app.state.guided_plans  # type: ignore[attr-defined]
    plan = await stored.get(guided.tenant, accepted["guided_start_id"])
    await stored.put(guided.tenant, models.GuidedStartPlan.model_validate({**plan.model_dump(by_alias=True), "status": "TESTING"}))  # fmt: skip
    assert guided.read(accepted["guided_start_id"])["status"] == "TESTING"
    guided.now = NOW + STALE_AFTER + timedelta(seconds=1)
    late = guided.read(accepted["guided_start_id"])
    assert late["status"] == "FAILED" and "cut off" in late["plain_reason"]


@pytest.mark.parametrize(("days", "tested"), [(700, True), (40, False)])
def test_a_market_with_less_history_is_tested_on_what_there_is_or_not_at_all(days: int, tested: bool) -> None:  # fmt: skip
    first = START + timedelta(days=rules.LOOKBACK_DAYS - days)
    world = Guided(crypto=make_bars(days, start=first, price="5000000", tick="1", seed=3))
    plan = world.plan(market="CRYPTO_SPOT")
    assert plan["status"] == "DONE"
    for item in plan["candidates"]:
        assert item["status"] == ("TESTED" if tested else "NOT_TESTED"), item
        assert tested or item["not_tested_reason"]


@pytest.mark.req("V3-09.07")
def test_a_strategy_trades_every_coin_together_and_real_prices_stand_alone() -> None:
    """One strategy per template trades all four coins: its test, and so its bot and its permission, name all of them, and only the strategies are counted as tried. Once one coin has real prices, the coins with generated ones are left out, also for a person who names the market."""
    start = NOW.replace(hour=0, minute=0) - timedelta(days=rules.LOOKBACK_DAYS)
    coin = {"asset_class": "CRYPTO_SPOT", "tick_size": "1", "lot_size": "0.00001", "min_quantity": "0.00001"}  # fmt: skip
    world = Guided()
    ids = [world.btc]
    for seed, symbol in enumerate(("ETHINR", "SOLINR", "XRPINR"), 20):
        ids.append(world.market.add(symbol, make_bars(rules.LOOKBACK_DAYS, start=start, price="300000", tick="1", seed=seed, drift=40), **coin))  # fmt: skip
    plan = world.plan("100000", "30", market="CRYPTO_SPOT")
    assert [c["template_id"] for c in plan["candidates"]] == list(rules.TEMPLATE_IDS)
    assert plan["candidates_tried"] == 2
    for item in plan["candidates"]:
        assert item["status"] == "TESTED" and item["symbol"] == "BTCINR, ETHINR, SOLINR, XRPINR"
        assert item["instrument_ids"] == ids and item["instrument_id"] == ids[0]
        assert item["candidate_id"] == f"CRYPTO_SPOT:BTCINR+ETHINR+SOLINR+XRPINR:{item['template_id']}"  # fmt: skip
        test = world.client.get(f"/v1/backtests/{item['backtest_id']}", headers=world.headers(key=None)).json()  # fmt: skip
        assert test["request"]["instrument_ids"] == ids
    traded = world.client.get(f"/v1/backtests/{plan['candidates'][0]['backtest_id']}/trades", headers=world.headers(key=None))  # fmt: skip
    assert traded.status_code == 200
    assert len({t["instrument_id"] for t in traded.json()["trades"]}) > 1, "more than one coin was traded"  # fmt: skip
    for name in ("candidate_id", "strategy_id", "strategy_version_id"):
        assert len({c[name] for c in plan["candidates"]}) == 2, name

    real = world.market.add(
        "ETHINR", make_bars(200, start=NOW.replace(hour=0, minute=0) - timedelta(days=200), price="400000", tick="1", seed=9), venue="COINDCX",
        data_source="EXCHANGE_PUBLIC_INTERNAL", calendar="24x7", **coin,
    )  # fmt: skip
    for asked in ({}, {"market": "CRYPTO_SPOT"}):
        for item in world.plan(**asked)["candidates"]:
            assert item["instrument_ids"] == [real] and item["symbol"] == "ETHINR"


def test_strategies_have_names_of_their_own_that_fit_with_every_coin() -> None:
    """A person's strategies and bots are named by the first words of the title, and a guided
    start finds its earlier strategy by that name, which must not be cut short of the provider."""
    names = [rules.template(t).title.split(":")[0] for t in rules.TEMPLATE_IDS]
    assert len(set(names)) == len(names) == 2
    coins = ", ".join(symbol for places in rules.MARKETS[0].instruments for _, symbol in places[:1])
    assert all(len(f"Guided start: {name} on {coins}, CoinDCX") <= 80 for name in names)


LINE = "Contains figures derived from CoinDCX prices. Not for sharing."


@pytest.mark.req("V3-07.01")
def test_a_person_with_a_real_exchanges_prices_starts_on_them_and_on_nothing_generated(
    guided: Guided,
) -> None:
    generated = guided.plan(market="CRYPTO_SPOT")
    real = guided.market.add(
        "BTCINR", make_bars(rules.LOOKBACK_DAYS, start=START, price="8000000", tick="1", seed=11),
        venue="COINDCX", data_source="EXCHANGE_PUBLIC_INTERNAL", asset_class="CRYPTO_SPOT",
        tick_size="1", lot_size="0.00001", min_quantity="0.00001", calendar="24x7",
    )  # fmt: skip
    plan = guided.plan()
    assert {c["instrument_id"] for c in plan["candidates"]} == {real}
    assert {c["data_source"] for c in plan["candidates"]} == {"EXCHANGE_PUBLIC_INTERNAL"}
    assert plan["candidates_tried"] == 2 and plan["sharing_notice"] == LINE
    assert plan["notes"][0] == rules.REAL_PRICES.format(provider="CoinDCX")
    test = guided.client.get(f"/v1/backtests/{plan['candidates'][0]['backtest_id']}", headers=guided.headers(key=None)).json()  # fmt: skip
    assert test["sharing_notice"] == LINE
    # Tests on generated prices are no attempts at the rules on real ones.
    assert {c["attempts_before_this"] for c in plan["candidates"]} == {0}
    assert generated.get("sharing_notice") is None and len(generated["notes"]) == 4
    assert not {c["strategy_id"] for c in plan["candidates"]} & {c["strategy_id"] for c in generated["candidates"]}  # fmt: skip
    # The generated share market is still there for whoever asks for it by name.
    shares = guided.plan(market="SHARES")
    assert {c["instrument_id"] for c in shares["candidates"]} == {guided.etf}
    assert shares.get("sharing_notice") is None


# -- ports ----------------------------------------------------------------------------------


async def test_the_finder_asks_with_the_callers_token_and_wants_the_exact_symbol() -> None:
    seen: list[httpx.Request] = []
    instrument = Guided().market.instruments
    connector = {
        "adapter": "synthetic", "version": "1", "venue": "SIM", "kind": "MARKET_DATA", "status": "AVAILABLE",
        "data_source": "SYNTHETIC", "asset_classes": ["CRYPTO_SPOT"], "quotes": True,
        "candle_intervals": ["1d"], "streaming": False, "orders": False, "simulated": True,
    }  # fmt: skip

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/markets/connectors":
            return httpx.Response(200, json={"items": [connector]})
        items = [i.model_dump(mode="json", by_alias=True) for i in instrument.values()]
        return httpx.Response(200, json={"items": items})

    finder = HttpInstrumentFinder("http://data", transport=httpx.MockTransport(answer))
    found = await finder.find("caller-token", "SIM", "BTCINR")
    assert found is not None and found.symbol == "BTCINR"
    assert seen[0].headers["authorization"] == "Bearer caller-token"
    assert dict(seen[0].url.params) == {"venue": "SIM", "q": "BTCINR", "limit": "100"}
    assert await finder.find("caller-token", "SIM", "BTC") is None
    assert await finder.find("caller-token", "COINDCX", "BTCINR") is None
    connector["candle_intervals"] = []  # its record is there, and nothing serves its prices
    assert await finder.find("caller-token", "SIM", "BTCINR") is None
    down = HttpInstrumentFinder("http://data", transport=httpx.MockTransport(lambda _: httpx.Response(500)))  # fmt: skip
    with pytest.raises(ApiError):
        await down.find("t", "SIM", "BTCINR")


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    db = testing.postgres().create_database()
    asyncio.run(migrate(db.service_dsn("research"), service="research", directory=cli.migrations_directory()))  # fmt: skip
    return db


@pytest.mark.parametrize("kind", ["memory", "postgres"])
async def test_plans_are_kept_per_tenant_in_memory_and_in_postgres(kind: str, database: testing.TestDatabase, guided: Guided) -> None:  # fmt: skip
    plan = models.GuidedStartPlan.model_validate(guided.plan(market="SHARES"))
    pg = Database(database.service_dsn("research"), service="research") if kind == "postgres" else None  # fmt: skip
    store = (
        PostgresGuidedStore(pg, next_check) if pg is not None else InMemoryGuidedStore(next_check)
    )
    tenant, other = new_id("tenant"), new_id("tenant")
    try:
        await store.put(tenant, plan)
        assert await store.get(tenant, plan.guided_start_id) == plan
        assert await store.get(other, plan.guided_start_id) is None
        changed = plan.model_copy(update={"plain_reason": "changed"})
        await store.put(tenant, changed)
        kept = await store.get(tenant, plan.guided_start_id)
        assert kept is not None and kept.plain_reason == "changed"
        later = plan.model_copy(
            update={
                "guided_start_id": new_id("guided_start"),
                "created_at": plan.created_at + timedelta(minutes=1),
            }
        )
        await store.put(tenant, later)
        author = plan.created_by
        assert await store.newest(tenant, author, 10) == [later, changed]
        assert await store.newest(tenant, author, 1) == [later]
        assert await store.newest(tenant, new_id("user"), 10) == []
        assert await store.newest(other, author, 10) == []
    finally:
        if pg is not None:
            await pg.close()


@pytest.mark.req("V3-11.03")
def test_a_plan_says_how_large_one_order_of_its_bots_can_be(guided: Guided) -> None:
    """Each strategy carries about the largest order its bot asks for: one instrument's equal part of what may be held, on the whole amount. A client holds it against the account's limit on one order before anything is turned on."""
    plan = guided.plan("10000", "10")
    assert {c["largest_order"]["amount"] for c in plan["candidates"]} == {"2500.00"}
    limits = rules.limits(models.Money(amount=D("100000"), currency="INR"), D(30))
    assert rules.largest_order(limits, 4).amount == D("18750.00")
    assert rules.largest_order(limits, 1).amount == D("75000.00")
