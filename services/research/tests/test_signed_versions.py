"""Only the rules that were signed when a version was saved are tested (ADR 0062)."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_research.main import create_app, version_signer_from_env
from aadhi_research.strategy.service import StrategyService
from aadhi_research.strategy.signing import HttpVersionSigner, NoVersionSigner
from aadhi_research.strategy.store import InMemoryResearchStore
from aadhi_research.strategy.templates import TEMPLATES
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.req("V3-08.03"), pytest.mark.at("AT-04")]

TREND = next(t for t in TEMPLATES if t.kind is models.StrategyKind.TREND_FOLLOWING)


class Passports:
    """The Passport service as it answers: one record for a version, for ever."""

    def __init__(self) -> None:
        self.kept: dict[str, dict[str, Any]] = {}
        self.answer: httpx.Response | None = None
        self.changed: dict[str, Any] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/internal/v1/passport/strategy-versions"
        assert request.headers["authorization"] == "Bearer token-of-research"
        if self.answer is not None:
            return self.answer
        said = models.StrategyVersionStatement.model_validate_json(request.content).to_wire()
        held = self.kept.setdefault(said["strategy_version_id"], said)
        if held != said:
            return httpx.Response(409, json={})
        record = {
            "decision_id": said["strategy_version_id"], "tenant_id": TENANT, "sequence": 0,
            "event_type": "STRATEGY_VERSION", "event_time": said["created_at"],
            "knowledge_time": said["created_at"], "payload": said, "payload_hash": "0" * 64,
            "previous_hash": None, "event_hash": "0" * 64, "supersedes_sequence": None,
            "schema_version": 1, "signing_key_id": "key", "signature": "signed", "simulated": True,
        }  # fmt: skip
        return httpx.Response(201, json=record | self.changed)


TENANT = new_id("tenant")


class World:
    def __init__(self) -> None:
        self.passports = Passports()
        client = httpx.AsyncClient(
            transport=httpx.MockTransport(self.passports), base_url="http://passport"
        )

        async def token(tenant: str) -> str:
            assert tenant == TENANT
            return "token-of-research"

        self.store = InMemoryResearchStore()
        self.service = StrategyService(self.store, signer=HttpVersionSigner(client, token))
        self.who = Principal(
            subject=new_id("user"), tenant_id=TENANT, actor_type="USER",
            roles=frozenset({models.Role.RETAIL_TRADER}), mfa=True, mode_ceiling=models.ExecutionMode.PAPER,
        )  # fmt: skip

    async def strategy(self) -> str:
        body = models.StrategyCreate(name="Signed", kind=TREND.kind, spec=TREND.spec)
        return (await self.service.create(self.who, body, new_id("event"))).strategy_id

    async def save(self, strategy_id: str, **risk: str) -> models.StrategyVersion:
        spec = {**TREND.spec, "risk": {**TREND.spec["risk"], **risk}}
        body = models.StrategyVersionCreate(spec=spec)
        return await self.service.create_version(self.who, strategy_id, body, new_id("event"))


def test_a_version_is_signed_before_it_is_kept_and_found_as_signed_later() -> None:
    async def story() -> None:
        world = World()
        version = await world.save(await world.strategy())
        assert list(world.passports.kept) == [version.strategy_version_id]
        assert world.passports.kept[version.strategy_version_id]["spec_hash"] == version.spec_hash
        await world.service.require_signed(TENANT, version)
        other = version.model_copy(update={"spec_hash": "b" * 64})
        with pytest.raises(ApiError, match="not the rules that were signed") as refused:
            await world.service.require_signed(TENANT, other)
        assert refused.value.status == 409

    asyncio.run(story())


@pytest.mark.parametrize("answer", [500, 403, 201])
def test_a_version_that_cannot_be_signed_is_not_kept(answer: int) -> None:
    async def story() -> None:
        world = World()
        strategy = await world.strategy()
        world.passports.answer = httpx.Response(answer, json={"nothing": "of use"})
        with pytest.raises(ApiError) as refused:
            await world.save(strategy)
        assert refused.value.status == 503
        assert (await world.service.get(world.who, strategy)).versions == []
        world.passports.answer = None
        assert (await world.save(strategy)).version == 1

    asyncio.run(story())


@pytest.mark.parametrize(
    "changed", [{"signature": ""}, {"tenant_id": new_id("tenant")}, {"payload": None}]
)
def test_an_answer_that_is_not_the_record_asked_for_is_no_signature(changed: dict[str, Any]) -> None:  # fmt: skip
    async def story() -> None:
        world = World()
        version = await world.save(await world.strategy())
        if "payload" in changed:
            other = {**world.passports.kept[version.strategy_version_id], "spec_hash": "b" * 64}
            world.passports.changed = {"payload": other}
        else:
            world.passports.changed = changed
        with pytest.raises(ApiError) as refused:
            await world.service.require_signed(TENANT, version)
        assert refused.value.status == 503

    asyncio.run(story())


def test_saving_the_same_rules_again_signs_nothing() -> None:
    async def story() -> None:
        world = World()
        strategy = await world.strategy()
        await world.save(strategy)
        with pytest.raises(ApiError, match="Nothing changed"):
            await world.save(strategy)
        assert len(world.passports.kept) == 1
        assert (await world.save(strategy, stop_loss_pct="3")).version == 2
        assert len(world.passports.kept) == 2

    asyncio.run(story())


def test_a_deployed_service_without_its_passport_service_saves_no_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AADHI_PASSPORT_URL", raising=False)
    monkeypatch.setenv("AADHI_ENV", "production")
    signer, client = version_signer_from_env()
    assert isinstance(signer, NoVersionSigner) and client is None
    app = create_app(store=InMemoryResearchStore())
    version = models.StrategyVersion(
        strategy_version_id=new_id("strategy_version"), strategy_id=new_id("strategy"), version=1,
        spec=TREND.spec, spec_hash="a" * 64, sdk_version="1", created_by=new_id("user"),
        created_at="2026-01-01T00:00:00Z",
    )  # fmt: skip
    with pytest.raises(ApiError) as refused:
        asyncio.run(app.state.strategies.require_signed(TENANT, version))
    assert refused.value.status == 503
