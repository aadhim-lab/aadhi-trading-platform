"""Careful limits for a person who does not know what to enter (ADR 0093)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_risk.limits import validate
from aadhi_risk.suggestion import suggested
from aadhi_sdk.ids import new_id
from hypothesis import given
from hypothesis import strategies as st

from .conftest import World

D = Decimal
R = models.Role
pytestmark = pytest.mark.req("V3-08.01", "V3-11.07")


def ask(world: World, headers: Any = None, account: str | None = None, **params: str) -> Any:
    return world.client.get(
        f"/v1/risk/policies/{account or world.account}/suggestion",
        headers=headers or world.officer,
        params=params,
    )


def test_the_suggestion_is_shares_of_what_the_account_is_worth_and_sets_nothing(
    world: World,
) -> None:
    body = ask(world).json()
    limits = body["limits"]
    amounts = {name: limits[name]["amount"] for name in limits if isinstance(limits[name], dict)}
    assert {name: D(amount) for name, amount in amounts.items()} == {
        "max_order_notional": 100000, "max_position_notional": 200000,
        "max_gross_exposure": 1000000, "max_daily_loss": 20000,
    }  # fmt: skip
    assert D(limits["max_leverage"]) == 1 and D(limits["max_drawdown_pct"]) == 10
    assert body["simulated"] is True and "cannot rule them out" in body["statement"]
    current = world.client.get(f"/v1/risk/policies/{world.account}", headers=world.officer)
    assert current.status_code == 404, "asking sets nothing"


def test_what_is_suggested_can_be_set_as_it_is_and_lets_an_order_through(world: World) -> None:
    limits = {k: v for k, v in ask(world, amount="150000").json()["limits"].items() if v is not None}  # fmt: skip
    assert D(limits["max_order_notional"]["amount"]) == 150000
    path = f"/v1/risk/policies/{world.account}"
    refused = world.client.put(path, headers=world.trader | world.key() | {"If-Match": '"0"'}, json=limits)  # fmt: skip
    assert refused.status_code == 403, "a suggestion gives nobody the right to set limits"
    done = world.client.put(path, headers=world.officer | world.key() | {"If-Match": '"0"'}, json=limits)  # fmt: skip
    assert done.status_code == 200, done.text
    assert world.reserve(quantity="1")["outcome"] == "APPROVED"


def test_it_is_refused_when_the_value_is_not_known_or_the_amount_makes_no_sense(world: World) -> None:  # fmt: skip
    for amount in ("0", "-5", "1e9", "abc", ""):
        assert ask(world, amount=amount).status_code == 422, amount
    more = ask(world, amount="1000000.01")
    assert more.status_code == 422 and "more than this account is worth" in more.json()["detail"]
    stranger = world.h.user(world.tenant, R.TRADER_OPERATOR, account_ids=[new_id("account")])
    assert ask(world, stranger).status_code == 404
    world.h.portfolio.set(world.account, "0")
    assert ask(world).status_code == 422
    world.h.portfolio.down = True
    assert ask(world).status_code == 503


@given(
    equity=st.decimals("0.01", "2000000000000", places=4),
    share=st.none() | st.decimals("0.0001", "1", places=4),
)
def test_whatever_the_account_is_worth_the_limits_are_valid_and_borrow_nothing(
    equity: Decimal, share: Decimal | None
) -> None:
    amount = None if share is None else equity * share
    limits = suggested(equity, "INR", amount)
    validate(limits)
    assert limits.max_gross_exposure.amount <= equity
    assert limits.max_leverage == 1
    if amount is not None and equity <= 1_000_000_000_000:
        assert limits.max_order_notional.amount >= min(amount, limits.max_gross_exposure.amount)
