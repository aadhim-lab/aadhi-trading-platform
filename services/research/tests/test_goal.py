"""The goal of a strategy: said in words or in a form, kept with the rules, set against them."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_research.strategy.compare import compare
from aadhi_research.strategy.describe import summarise
from aadhi_research.strategy.drafter import draft
from aadhi_research.strategy.goal import OBJECTIVES, cautions, combine, outside
from aadhi_research.strategy.spec import SUPPORTED_KINDS, SpecError, parse_spec, spec_hash
from aadhi_research.strategy.templates import default_spec
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.req("V3-08.01")


def goal(**changes: Any) -> dict[str, Any]:
    return {
        "market": "SHARES", "objective": "FOLLOW_RISES",
        "capital": {"amount": "100000", "currency": "INR"},
        "max_loss": {"amount": "5000", "currency": "INR"},
    } | changes  # fmt: skip


def inr(amount: str) -> dict[str, str]:
    return {"amount": amount, "currency": "INR"}


def spec(kind: str = "TREND_FOLLOWING", **changes: Any) -> dict[str, Any]:
    base = default_spec(models.StrategyKind(kind))
    assert base is not None
    return base | changes


def test_a_specification_without_a_goal_keeps_the_hash_it_had() -> None:
    parsed = parse_spec(spec())
    assert "goal" not in parsed.to_wire()
    with_goal = parse_spec(spec(goal=goal()))
    assert with_goal.to_wire()["goal"] == goal()
    assert spec_hash(with_goal) != spec_hash(parsed)


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"max_loss": inr("100001")}, "cannot be more than the money"),
        ({"max_loss": {"amount": "50", "currency": "USDT"}}, "one currency"),
        ({"capital": inr("0")}, "greater than zero"),
        ({"market": "FUTURES"}, "SHARES"),
        ({"capital": {"amount": 100000.0, "currency": "INR"}}, ""),
    ],
)
def test_a_goal_that_makes_no_sense_is_refused(changes: dict[str, Any], words: str) -> None:
    with pytest.raises(SpecError) as refused:
        parse_spec(spec(goal=goal(**changes)))
    assert words in str(refused.value) and "goal" in refused.value.issues[0].path


def test_rules_that_need_more_than_the_money_are_refused() -> None:
    # The grid of the template buys at ten levels, 10,000 each.
    parse_spec(spec("GRID", goal=goal(capital=inr("100000"))))
    with pytest.raises(SpecError, match="takes 100000 INR, more than the 99999 set aside"):
        parse_spec(spec("GRID", goal=goal(capital=inr("99999"))))
    with pytest.raises(SpecError, match="One buy takes 5000 INR"):
        parse_spec(spec("DCA", goal=goal(capital=inr("4000"), max_loss=inr("1000"))))


def test_every_kind_that_can_be_built_serves_an_objective() -> None:
    listed = {kind for option in OBJECTIVES for kind in option.kinds}
    assert listed == SUPPORTED_KINDS
    assert {option.objective for option in OBJECTIVES} == set(models.StrategyObjective)


def test_cautions_set_the_rules_against_the_goal() -> None:
    # 8% stop on all of 100,000: 8,000 against a largest loss of 5,000.
    (loss,) = cautions(parse_spec(spec(goal=goal())))
    assert "about 8000.00 INR is lost before costs" in loss and "5000 INR" in loss
    assert cautions(parse_spec(spec(goal=goal(max_loss=inr("8000"))))) == []
    (other,) = cautions(parse_spec(spec(goal=goal(max_loss=inr("8000"), objective="BUY_DIPS"))))
    assert "These rules do something else" in other
    (none,) = cautions(parse_spec(spec(risk={}, goal=goal())))
    assert none.startswith("Nothing in these rules sells a holding because it has lost money")
    assert cautions(parse_spec(spec(risk={}))) == [], "nothing to set the rules against"


def test_the_loss_of_a_grid_is_added_up_level_by_level() -> None:
    rules = spec("GRID", goal=goal(objective="TRADE_A_RANGE", capital=inr("100000"), max_loss=inr("1")))  # fmt: skip
    (loss,) = cautions(parse_spec(rules))
    stop = Decimal(90) * Decimal("0.95")
    expected = sum(Decimal(10000) * (price - stop) / price for price in range(90, 110, 2))
    assert f"about {expected.quantize(Decimal('0.01'))} INR" in loss


@given(
    capital=st.integers(1, 10**9),
    share=st.integers(1, 100),
    stop=st.integers(1, 99),
    limit=st.integers(1, 10**9),
)
def test_a_caution_about_the_stop_appears_exactly_when_it_is_too_wide(
    capital: int, share: int, stop: int, limit: int
) -> None:
    limit = min(limit, capital)
    base = spec(risk={"stop_loss_pct": str(stop)}, goal=goal(capital=inr(str(capital)), max_loss=inr(str(limit))))  # fmt: skip
    base["params"] = base["params"] | {"allocation_pct": str(share)}
    assert bool(cautions(parse_spec(base))) is (capital * share * stop > limit * 10_000)


def test_the_goal_is_read_back_and_a_larger_loss_is_a_cue() -> None:
    before = parse_spec(spec(goal=goal()))
    text = summarise(before)
    assert "Written for Indian shares and exchange traded funds" in text
    assert "up to 100000 INR and be allowed to lose up to 5000 INR" in text

    def version(number: int, rules: Any) -> tuple[models.StrategyVersion, Any]:
        return models.StrategyVersion.model_validate({
            "strategy_version_id": f"stv_0000000000000000000000000{number}", "version": number,
            "strategy_id": "str_00000000000000000000000000", "spec": rules.to_wire(),
            "spec_hash": spec_hash(rules), "sdk_version": "x", "created_at": "2026-01-01T00:00:00Z",
            "created_by": "usr_00000000000000000000000000",
        }), rules  # fmt: skip

    def cues(after: Any) -> set[str]:
        made = compare("str_00000000000000000000000000", version(1, before), version(2, after), [], [])  # fmt: skip
        return {cue.code for cue in made.review_cues}

    assert "LARGEST_LOSS_RAISED" in cues(parse_spec(spec(goal=goal(max_loss=inr("6000")))))
    assert "LARGEST_LOSS_RAISED" not in cues(parse_spec(spec(goal=goal(max_loss=inr("4000")))))
    assert "MARKET_CHANGED" in cues(parse_spec(spec(goal=goal(market="CRYPTO"))))


RULES = "Buy when the 20-day average crosses above the 50-day average, sell when it crosses below, stop loss 5%"


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("Trade Indian shares with a capital of 1,00,000 rupees. " + RULES + ". Lose at most 5,000 rupees.", goal()),
        ("Lose at most 10%. " + RULES + ". My budget is 2 lakh for stocks.",
         goal(capital=inr("200000"), max_loss=inr("20000"))),
        ("Crypto. Set aside 500 usdt. " + RULES + ". Maximum loss 50 usdt.",
         goal(market="CRYPTO", capital={"amount": "500", "currency": "USDT"}, max_loss={"amount": "50", "currency": "USDT"})),
        (RULES, {"objective": "FOLLOW_RISES"}),
        ("Bitcoin and shares. " + RULES, {"objective": "FOLLOW_RISES"}),
        ("Lose no more than 10%. " + RULES, {"objective": "FOLLOW_RISES"}),
    ],
)  # fmt: skip
def test_the_goal_is_read_from_plain_words(words: str, expected: dict[str, Any]) -> None:
    drafted = draft(words)
    assert drafted.goal == expected
    assert drafted.spec is not None and drafted.spec["risk"] == {"stop_loss_pct": "5"}


def test_what_cannot_be_read_is_said() -> None:
    drafted = draft("Lose no more than 10%. " + RULES)
    assert drafted.not_understood == ["lose no more than 10%"], "a share of an unknown sum"
    assert "budget of 50% of it" in draft("Budget of 50% of it. " + RULES).not_understood


def test_a_share_of_the_account_is_not_the_money() -> None:
    drafted = draft("Buy when the price is above the 50-day average, use 50% of the account")
    assert "capital" not in drafted.goal
    assert drafted.spec is not None and drafted.spec["params"]["allocation_pct"] == "50"


def test_words_and_form_together_and_neither_wins() -> None:
    both, issues = combine({"market": "SHARES"}, {"capital": inr("5")})
    assert both == {"market": "SHARES", "capital": inr("5")} and issues == []
    assert combine({"capital": inr("5.00")}, {"capital": inr("5")})[1] == []
    _, (issue,) = combine({"capital": inr("6")}, {"capital": inr("5")})
    assert issue.path == "goal.capital" and "different things about the money" in issue.message


def test_what_a_market_covers() -> None:
    written = parse_spec(spec(goal=goal())).goal
    assert outside(written, models.AssetClass.ETF, "X") is None
    assert "X is not in the market" in (outside(written, models.AssetClass.CRYPTO_SPOT, "X") or "")
    assert outside(written, models.AssetClass.OPTION, "X") is not None
    assert outside(None, models.AssetClass.OPTION, "X") is None
