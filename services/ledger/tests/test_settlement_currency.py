"""What VORO asks the ledger before it costs a trade (V3-09.17): the currency an account
settles in, as it was announced, and the rate in force for converting into it."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_ledger import fx
from aadhi_sdk.ids import new_id

from .conftest import ACCOUNT, OTHER_ACCOUNT, SIMBANK, TENANT_B, World
from .test_service import open_account

pytestmark = [pytest.mark.req("V3-09.17"), pytest.mark.at("AT-13")]

PATH = f"/internal/v1/accounts/{ACCOUNT}/settlement-currency"


def ask(world: World, currency: str = "USDT", *, path: str = PATH, headers: Any = None) -> Any:
    return world.client.get(
        path, params={"currency": currency}, headers=headers or world.service_caller("research")
    )


def answer(world: World, currency: str = "USDT") -> models.SettlementCurrency:
    response = ask(world, currency)
    assert response.status_code == 200, response.text
    return models.SettlementCurrency.model_validate(response.json())


def record(world: World, value: str, as_of: datetime, currency: str = "USDT") -> str:
    made = world.client.post(
        f"/v1/accounts/{ACCOUNT}/fx-rates", headers=world.user() | world.key(),
        json={"from_currency": currency, "rate": value, "as_of": as_of.isoformat(), "origin": "SIMULATED"},
    )  # fmt: skip
    assert made.status_code == 201, made.text
    return str(made.json()["fx_rate_id"])


def test_only_an_announced_account_has_a_currency(world: World) -> None:
    assert ask(world).status_code == 404
    # A trade that arrives before the announcement makes the account in the trade's currency.
    # That is a guess, and it is not given out.
    world.deliver(world.fill(SIMBANK, "BUY", "10", "100"))
    assert ask(world).status_code == 404
    open_account(world, base="USD")
    assert answer(world).base_currency == "USD"


def test_the_rate_in_force_now_comes_with_where_it_is_from(world: World) -> None:
    open_account(world)
    assert answer(world).rate is None and answer(world).rate_stale is False
    now = world.clock()
    record(world, "82", now - timedelta(hours=9))
    latest = record(world, "83.5", now - timedelta(hours=2))
    record(world, "1.1", now - timedelta(hours=1), currency="EUR")
    found = answer(world)
    assert found.account_id == ACCOUNT and found.base_currency == "INR"
    assert found.rate is not None and found.rate_stale is False
    assert (found.rate.fx_rate_id, found.rate.rate) == (latest, Decimal("83.5"))
    assert (found.rate.from_currency, found.rate.to_currency) == ("USDT", "INR")
    assert found.rate.origin.value == "SIMULATED"
    # Its own currency needs no rate, and one never recorded has none.
    assert answer(world, "INR").rate is None and answer(world, "GBP").rate is None


def test_an_old_rate_is_given_as_old(world: World) -> None:
    open_account(world)
    record(world, "83", world.clock() - fx.STALE_AFTER - timedelta(minutes=1))
    found = answer(world)
    assert found.rate is not None and found.rate_stale is True


def test_only_research_may_ask_and_only_for_its_own_tenant(world: World) -> None:
    open_account(world)
    assert ask(world).status_code == 200
    assert ask(world, headers=world.user()).status_code == 403
    for service in ("oms", "risk", "tca", "control", "ingress"):
        assert ask(world, headers=world.service_caller(service)).status_code == 403, service
    elsewhere = world.service_caller("research", TENANT_B)
    assert ask(world, headers=elsewhere).status_code == 404
    assert ask(world, headers=elsewhere | {"X-Tenant-Id": new_id("tenant")}).status_code == 404
    other = f"/internal/v1/accounts/{OTHER_ACCOUNT}/settlement-currency"
    assert ask(world, path=other).status_code == 404
    assert world.client.get(PATH, params={"currency": "INR"}).status_code == 401
    for wrong in ("inr", "", "I", "INR;DROP"):
        assert ask(world, wrong).status_code == 422, wrong
