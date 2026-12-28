"""The table of what may be traded, and why not (ADR 0033)."""

from __future__ import annotations

import pytest
from aadhi_contracts import models
from aadhi_sdk import eligibility

pytestmark = [pytest.mark.req("V3-06.02"), pytest.mark.req("V3-02.01"), pytest.mark.at("AT-08")]

A, M, P = models.AssetClass, models.ExecutionMode, models.PriceKind


def test_real_money_is_refused_for_every_market_and_says_what_is_missing() -> None:
    live = [r for r in eligibility.matrix() if r.mode in {M.ASSISTED, M.AUTONOMOUS}]
    assert {(r.asset_class, r.mode) for r in live} == {
        (a, m) for a in A for m in (M.ASSISTED, M.AUTONOMOUS)
    }
    for rule in live:
        assert not rule.allowed and rule.reason_code == "LIVE_TRADING_DISABLED"
        assert any("lawyer" in need for need in rule.needs)


def test_only_markets_the_simulator_models_can_be_traded_in_simulation() -> None:
    allowed = {(r.asset_class, r.prices) for r in eligibility.matrix() if r.allowed}
    assert allowed == {
        (A.EQUITY, P.GENERATED),
        (A.ETF, P.GENERATED),
        (A.CRYPTO_SPOT, P.GENERATED),
        (A.CRYPTO_SPOT, P.REAL),
        (A.FUTURE, P.GENERATED),
        (A.OPTION, P.GENERATED),
    }


@pytest.mark.parametrize("asset_class", [A.EQUITY, A.ETF, A.FUTURE, A.OPTION])
def test_simulated_trading_at_real_share_prices_waits_for_a_lawyer(asset_class: A) -> None:
    rule = eligibility.rule(asset_class, M.PAPER, P.REAL)
    assert (rule.allowed, rule.reason_code) == (False, "NOT_CONFIRMED")


def test_every_answer_is_marked_unconfirmed_and_every_refusal_has_a_reason() -> None:
    for rule in eligibility.matrix():
        assert rule.legal_review is models.LegalReview.UNCONFIRMED
        assert rule.allowed == (rule.reason_code is None)
        assert rule.explanation and rule.needs


def test_only_the_generated_market_counts_as_not_real() -> None:
    generated = [s for s in models.DataSource if not eligibility.has_real_prices(s)]
    assert generated == [models.DataSource.SYNTHETIC]
