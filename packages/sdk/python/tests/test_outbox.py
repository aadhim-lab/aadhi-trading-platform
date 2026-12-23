"""Direct delivery of events to subscribed services, and its configuration."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from aadhi_sdk.outbox import ROUTES_ENV, HttpDelivery, relay_from_env, routes_from_env

pytestmark = pytest.mark.req("V3-13.15")

LEDGER = "http://ledger/internal/v1/ledger/events"
TCA = "http://tca/internal/v1/tca/events"


class Subscribers:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []
        self.status: dict[str, int] = {}

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.calls.append((url, json.loads(request.content), dict(request.headers)))
        return httpx.Response(self.status.get(url, 200), json={})


async def token_for(tenant_id: str) -> str:
    return f"token-for-{tenant_id}"


def delivery(subscribers: Subscribers, routes: dict[str, list[str]]) -> HttpDelivery:
    client = httpx.AsyncClient(transport=httpx.MockTransport(subscribers.handler))
    return HttpDelivery(routes, token_for, client)


async def send(
    to: HttpDelivery, topic: str = "trade.fill/v1", tenant: str | None = "ten_1"
) -> None:
    envelope = {
        "event_id": "evt_1",
        "event_type": topic,
        "tenant_id": tenant,
        "payload": {"q": "1.50"},
    }
    await to.publish(
        topic=topic, key="acc_1", value=json.dumps(envelope).encode(), event_id="evt_1", tenant_id=tenant
    )  # fmt: skip


async def test_an_event_goes_to_every_subscriber_with_the_tenants_token() -> None:
    subscribers = Subscribers()
    await send(delivery(subscribers, {"trade.fill/v1": [LEDGER, TCA]}))
    assert [url for url, _, _ in subscribers.calls] == [LEDGER, TCA]
    for _, body, headers in subscribers.calls:
        assert body["events"][0]["payload"] == {"q": "1.50"}, "the stored envelope, unchanged"
        assert headers["authorization"] == "Bearer token-for-ten_1"
        assert headers["idempotency-key"] == "event-evt_1"


async def test_delivery_fails_unless_every_subscriber_confirms() -> None:
    subscribers = Subscribers()
    subscribers.status[TCA] = 503
    with pytest.raises(RuntimeError, match="503"):
        await send(delivery(subscribers, {"trade.fill/v1": [LEDGER, TCA]}))
    with pytest.raises(LookupError):
        await send(delivery(subscribers, {"trade.fill/v1": [LEDGER]}), topic="other.thing/v1")
    with pytest.raises(ValueError, match="tenant"):
        await send(delivery(subscribers, {"trade.fill/v1": [LEDGER]}), tenant=None)


def test_routes_come_from_the_environment_and_bad_ones_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(ROUTES_ENV, raising=False)
    assert routes_from_env() == {}
    assert relay_from_env("ingress", None) is None
    monkeypatch.setenv(ROUTES_ENV, json.dumps({"trade.fill/v1": [LEDGER]}))
    assert routes_from_env() == {"trade.fill/v1": [LEDGER]}
    for bad in ("not json", "[]", '{"t": "http://x"}', '{"t": ["ftp://x"]}', '{"t": [3]}'):
        monkeypatch.setenv(ROUTES_ENV, bad)
        with pytest.raises(RuntimeError, match=ROUTES_ENV):
            routes_from_env()
