"""Outside calls are impossible without a key and a budget, and bounded with them.

Evidence for V3-09.11 (every agent has a budget), V3-06.06 (budget and trace) and
V3-24.09 (AI tokens metered by tenant, with a quota).
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from decimal import Decimal
from typing import Any

import pytest
from aadhi_assistant.main import create_app
from aadhi_assistant.providers import AnthropicProvider, RulesProvider, provider_for
from aadhi_assistant.service import AssistantService
from aadhi_assistant.settings import GatewaySettings
from aadhi_assistant.store import MemoryStore, Reservation
from aadhi_contracts import models
from aadhi_sdk import testing
from hypothesis import given
from hypothesis import strategies as st

from .conftest import ACCOUNT, TENANT_B, Scripted, World, build_world, external

pytestmark = [pytest.mark.at("AT-11"), pytest.mark.req("V3-09.11", "V3-06.06")]

EVERYTHING = {
    "AADHI_AI_PROVIDER": "anthropic",
    "AADHI_AI_API_KEY": "not-a-secret-test-key",
    "AADHI_AI_MONTHLY_BUDGET_USD": "25",
    "AADHI_AI_INPUT_PRICE_PER_MTOK_USD": "4",
    "AADHI_AI_OUTPUT_PRICE_PER_MTOK_USD": "20",
}


def configure(monkeypatch: pytest.MonkeyPatch, **values: str) -> GatewaySettings:
    for name in [*EVERYTHING, "AADHI_AI_MODEL", "AADHI_AI_API_KEY_FILE"]:
        monkeypatch.delenv(name, raising=False)
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    return GatewaySettings.from_env()


def test_with_nothing_configured_no_outside_model_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = configure(monkeypatch)
    assert settings.external is None
    assert isinstance(provider_for(settings), RulesProvider)


@pytest.mark.parametrize("missing", [name for name in EVERYTHING if name != "AADHI_AI_PROVIDER"])
def test_an_outside_model_needs_a_key_a_budget_and_both_prices(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """Each of the four alone keeps outside calls off, and so does a budget of zero."""
    settings = configure(monkeypatch, **{k: v for k, v in EVERYTHING.items() if k != missing})
    assert settings.external is None and "off until" in settings.reason
    assert isinstance(provider_for(settings), RulesProvider)
    zero = configure(monkeypatch, **EVERYTHING | {missing: "0"})
    if missing != "AADHI_AI_API_KEY":
        assert zero.external is None and isinstance(provider_for(zero), RulesProvider)


def test_with_all_of_them_the_outside_model_is_used_and_the_key_is_never_printed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    key_file = tmp_path / "key"
    key_file.write_text("not-a-secret-file-key\n")
    values = {k: v for k, v in EVERYTHING.items() if k != "AADHI_AI_API_KEY"}
    settings = configure(monkeypatch, **values, AADHI_AI_API_KEY_FILE=str(key_file))
    assert settings.external is not None and settings.external.api_key == "not-a-secret-file-key"
    assert settings.external.model == "claude-opus-5-6"
    assert settings.external.monthly_budget == Decimal("25")
    assert "not-a-secret" not in repr(settings) and "not-a-secret" not in str(settings.external)
    assert isinstance(provider_for(settings), AnthropicProvider)
    with pytest.raises(RuntimeError, match="AADHI_AI_PROVIDER must be one of"):
        configure(monkeypatch, **EVERYTHING | {"AADHI_AI_PROVIDER": "somewhere-else"})


def test_an_outside_model_cannot_be_wired_in_without_a_budget() -> None:
    with pytest.raises(RuntimeError, match="needs a key, a monthly budget and prices"):
        AssistantService(MemoryStore(), Scripted(), {}, GatewaySettings(None, "off"))
    with pytest.raises(RuntimeError, match="needs a key, a monthly budget and prices"):
        create_app(store=MemoryStore(), provider=Scripted(), clients={},
                   settings=GatewaySettings(None, "off"))  # fmt: skip


def test_answering_from_the_records_costs_nothing_and_is_still_counted(world: World) -> None:
    run = world.run("RISK_ASSISTANT", account_id=ACCOUNT)
    assert run["provider"] == "RULES" and run["model"] == "rules-v1"
    assert run["usage"] == {"input_tokens": 0, "output_tokens": 0, "cost": None}
    assert len(run["trace"]["prompt_sha256"]) == 64 and len(run["trace"]["output_sha256"]) == 64
    usage = world.usage()
    models.AssistantUsage.model_validate(usage)
    assert usage["runs"] == 1 and usage["cost"] is None and usage["external_calls_enabled"] is False
    assert usage["tokens_remaining"] == usage["token_limit"] == 2_000_000


@pytest.mark.req("V3-24.09")
def test_a_model_call_is_metered_at_the_configured_prices(modelled: World) -> None:
    assert modelled.model is not None
    modelled.model.tokens = (1_200, 300)
    run = modelled.run("RISK_ASSISTANT", account_id=ACCOUNT)
    # 1200 x 4 / 1,000,000 + 300 x 20 / 1,000,000
    assert run["usage"] == {
        "input_tokens": 1200, "output_tokens": 300,
        "cost": {"amount": "0.01080000", "currency": "USD"},
    }  # fmt: skip
    assert run["trace"]["provider_request_id"] == "req_test"
    modelled.run("EXECUTION_MONITOR", account_id=ACCOUNT)
    usage = modelled.usage()
    assert (usage["runs"], usage["input_tokens"], usage["output_tokens"]) == (2, 2400, 600)
    assert usage["cost"] == {"amount": "0.02160000", "currency": "USD"}
    assert usage["tokens_remaining"] == 2_000_000 - 3000, "nothing stays reserved after a run"
    month = usage["month"]
    spent, reserved = modelled.client.portal.call(modelled.store.platform, month)  # type: ignore[union-attr]
    assert (spent, reserved) == (Decimal("0.0216"), Decimal(0))


@given(
    st.integers(0, 10**7), st.integers(0, 10**6),
    st.decimals(0, 1000, places=4), st.decimals(0, 1000, places=4),
)  # fmt: skip
def test_cost_is_exact_and_never_rounded_down(
    tokens_in: int, tokens_out: int, price_in: Decimal, price_out: Decimal
) -> None:
    """Property: the cost is the exact product rounded up at the eighth place, so the sum
    of what was counted is never less than what the provider charged."""
    settings = external()
    assert settings.external is not None
    object.__setattr__(settings.external, "input_price_per_million", price_in)
    object.__setattr__(settings.external, "output_price_per_million", price_out)
    service = AssistantService(MemoryStore(), Scripted(), {}, settings)
    exact = (tokens_in * price_in + tokens_out * price_out) / Decimal(1_000_000)
    cost = service._cost(tokens_in, tokens_out)
    assert exact <= cost < exact + Decimal("0.00000001")
    assert cost == cost.quantize(Decimal("0.00000001"))


@pytest.fixture(params=["memory", "postgres"])
def tight(request: pytest.FixtureRequest) -> Iterator[World]:
    """A workspace allowed 6,000 tokens a month."""
    database = (
        request.getfixturevalue("assistant_database") if request.param == "postgres" else None
    )
    yield from build_world(
        request.param, database, model=True, settings=external(tenant_monthly_tokens=6_000)
    )


@pytest.mark.req("V3-24.09")
def test_a_workspace_that_used_its_tokens_gets_no_further_call(tight: World) -> None:
    assert tight.model is not None
    tight.model.tokens = (2_500, 1_500)
    first = tight.run("RISK_ASSISTANT", account_id=ACCOUNT)
    assert first["status"] == "COMPLETED"
    second = tight.run("RISK_ASSISTANT", account_id=ACCOUNT)
    assert second["status"] == "BUDGET_EXCEEDED" and second["statements"] == []
    assert second["status_detail"] == "This workspace has used its tokens for the month."
    assert second["usage"]["cost"] == {"amount": "0", "currency": "USD"}
    assert len(tight.model.requests) == 1, "the model was not called a second time"
    assert tight.usage()["tokens_remaining"] == 2_000
    other = tight.who("elsewhere", tenant=TENANT_B)
    assert (
        tight.ask("PRODUCT_SPECIALIST", other, instrument_id=_instrument()).json()["status"]
        == "COMPLETED"
    )


def _instrument() -> str:
    from .conftest import INSTRUMENT

    return INSTRUMENT


@pytest.fixture(params=["memory", "postgres"])
def poor(request: pytest.FixtureRequest) -> Iterator[World]:
    """A platform with a monthly budget of five cents."""
    database = (
        request.getfixturevalue("assistant_database") if request.param == "postgres" else None
    )
    yield from build_world(request.param, database, model=True, settings=external("0.05"))


def test_the_platforms_monthly_budget_stops_calls_for_every_workspace(poor: World) -> None:
    """Each call reserves the most it can cost (about 4.5 cents here). After one run has
    spent a cent, the next cannot be reserved within five, whoever asks."""
    assert poor.model is not None
    assert poor.run("RISK_ASSISTANT", account_id=ACCOUNT)["status"] == "COMPLETED"
    refused = poor.run("RISK_ASSISTANT", account_id=ACCOUNT)
    assert refused["status"] == "BUDGET_EXCEEDED"
    assert (
        refused["status_detail"] == "The platform's monthly AI budget does not allow another call."
    )
    elsewhere = poor.ask(
        "PRODUCT_SPECIALIST", poor.who("elsewhere", tenant=TENANT_B), instrument_id=_instrument()
    )
    assert elsewhere.json()["status"] == "BUDGET_EXCEEDED"
    assert len(poor.model.requests) == 1
    assert poor.usage()["tokens_remaining"] == 2_000_000 - 1_500, (
        "a refused reservation holds nothing"
    )


def test_a_call_whose_outcome_is_unknown_is_counted_at_the_most_it_could_cost(
    modelled: World,
) -> None:
    from aadhi_assistant.providers import ModelTimeout

    assert modelled.model is not None
    modelled.model.error = ModelTimeout("The model did not answer in time.")
    run = modelled.run("RISK_ASSISTANT", account_id=ACCOUNT)
    assert run["status"] == "TIMED_OUT"
    assert Decimal(run["usage"]["cost"]["amount"]) > Decimal("0.04")
    assert run["usage"]["input_tokens"] > 2_000


def test_concurrent_reservations_never_exceed_either_limit(
    assistant_database: testing.TestDatabase,
) -> None:
    """Forty reservations at once against room for exactly seven."""
    from aadhi_assistant.pg import PostgresStore
    from aadhi_sdk.db import Database

    async def race(store: Any) -> list[str | None]:
        one = Reservation("2031-01", 1_000, Decimal("0.10"))
        try:
            return list(
                await asyncio.gather(
                    *(
                        store.reserve(TENANT_B, one, token_limit=7_999, budget=Decimal("100"))
                        for _ in range(20)
                    ),
                    *(
                        store.reserve(TENANT_B, one, token_limit=10**9, budget=Decimal("0.75"))
                        for _ in range(20)
                    ),
                )
            )
        finally:
            close = getattr(store, "close", None)
            if close:
                await close()

    for store in (
        MemoryStore(),
        PostgresStore(Database(assistant_database.service_dsn("assistant"), service="assistant")),
    ):
        results = asyncio.run(race(store))
        assert results.count(None) == 7, results
        assert set(results) <= {None, "WORKSPACE", "PLATFORM"}
