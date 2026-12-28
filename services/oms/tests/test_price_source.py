"""The record of every order says whose price it was made on when that price may not be
shared, and says nothing new when it may."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_oms import pricing
from aadhi_oms.orders.core import _manual_candidate
from aadhi_oms.orders.ports import Unavailable
from aadhi_sdk import canonical, sharing

from .conftest import World
from .test_bots import DCA, BotWorld
from .test_bots import world as bot_world  # noqa: F401  (a fixture)
from .test_rebalance import Desk

pytestmark = pytest.mark.req("V3-14.05")

COINDCX = {"provider": "CoinDCX", "venue": "COINDCX", "data_source": "EXCHANGE_PUBLIC_INTERNAL", "sharing": "NOT_FOR_SHARING"}  # fmt: skip
NOTICE = "Contains figures derived from CoinDCX prices. Not for sharing."


def thing(**fields: Any) -> Any:
    return SimpleNamespace(**({"venue": "SIM", "data_source": "SYNTHETIC"} | fields))


def test_generated_prices_and_a_persons_own_history_are_open() -> None:
    assert pricing.restricted_sources(thing()) == []
    assert pricing.restricted_sources(thing(data_source="USER_HISTORY"), thing()) == []
    simulated = {"provider": "Simulated market", "venue": "SIM", "data_source": "SYNTHETIC", "sharing": "OPEN"}  # fmt: skip
    assert pricing.restricted_sources(thing(price_source=simulated), thing(price_source=simulated)) == []  # fmt: skip


def test_the_data_services_own_word_is_copied_as_it_is() -> None:
    assert pricing.restricted_sources(thing(price_source=COINDCX), thing(price_source=COINDCX)) == [COINDCX]  # fmt: skip
    # The quote alone naming a restricted source is enough.
    assert pricing.restricted_sources(thing(), thing(price_source=COINDCX)) == [COINDCX]
    as_model = models.PriceSource.model_validate(COINDCX)
    assert pricing.restricted_sources(thing(price_source=as_model)) == [COINDCX]


@pytest.mark.parametrize(
    ("instrument", "quote", "provider", "kind"),
    [
        (thing(venue="COINDCX", data_source="EXCHANGE_PUBLIC_INTERNAL"), None, "CoinDCX", "EXCHANGE_PUBLIC_INTERNAL"),
        (thing(venue="NSE", data_source="LICENSED"), None, "exchange", "LICENSED"),
        (thing(), thing(data_source="LICENSED"), "exchange", "LICENSED"),  # the quote is not ours to share
        (thing(data_source="SOMETHING_NEW"), None, "exchange", "SOMETHING_NEW"),
        (thing(data_source=None), None, "exchange", "UNKNOWN"),
        # A named source that does not say it is open is not open.
        (thing(price_source={"provider": "X", "venue": "X", "data_source": "LICENSED", "sharing": "ASK"}), None, "X", "LICENSED"),
    ],
)  # fmt: skip
def test_anything_not_known_to_be_open_is_not_for_sharing(
    instrument: Any, quote: Any, provider: str, kind: str
) -> None:
    [source] = pricing.restricted_sources(instrument, quote)
    assert (source["provider"], source["data_source"]) == (provider, kind)
    assert sharing.is_restricted(source)
    assert sharing.record_notice([pricing.mark({}, [source])]) is not None


def test_a_record_on_open_prices_keeps_the_form_and_hash_it_had(world: World) -> None:
    intent = models.OrderIntent.model_validate(world.submit()["intent"])
    plain = _manual_candidate(intent)
    assert "price_sources" not in plain and "sharing_notice" not in plain
    again = _manual_candidate(intent, sources=[])
    assert {k: v for k, v in again.items() if k not in ("candidate_id", "candidate_hash")} == {
        k: v for k, v in plain.items() if k not in ("candidate_id", "candidate_hash")
    }
    # The hash is over exactly what is recorded, and the model's new fields are not in it.
    rest = {k: v for k, v in plain.items() if k != "candidate_hash"}
    assert plain["candidate_hash"] == canonical.sha256_hex(rest)
    marked = _manual_candidate(intent, sources=[COINDCX])
    assert marked["price_sources"] == [COINDCX] and marked["sharing_notice"] == NOTICE
    assert marked["candidate_hash"] == canonical.sha256_hex({k: v for k, v in marked.items() if k != "candidate_hash"})  # fmt: skip


def restrict(world: Any, *, traded: bool = False) -> None:
    """The instrument is now priced by an exchange whose terms forbid sharing. With
    ``traded`` it is also a coin, the one kind of market risk lets through at real prices."""
    market = world.h.market
    listed = market.instruments[world.instrument]
    update: dict[str, Any] = {"venue": "COINDCX", "data_source": models.DataSource.EXCHANGE_PUBLIC_INTERNAL}  # fmt: skip
    if traded:
        update["asset_class"] = models.AssetClass.CRYPTO_SPOT
    market.instruments[world.instrument] = listed.model_copy(update=update)


def test_an_order_placed_by_hand_records_whose_price_it_was(world: World) -> None:
    open_order = world.submit()
    [(kind, candidate), *_] = world.h.timeline(world.tenant, open_order["intent"]["decision_id"])
    assert kind == "CANDIDATE_ADMITTED"
    assert "price_sources" not in candidate and "sharing_notice" not in candidate

    restrict(world)
    order = world.submit()
    [(kind, candidate), *_] = world.h.timeline(world.tenant, order["intent"]["decision_id"])
    assert kind == "CANDIDATE_ADMITTED"
    assert candidate["price_sources"] == [COINDCX] and candidate["sharing_notice"] == NOTICE
    assert candidate["simulated"] is True


def test_the_source_is_never_taken_from_the_request(world: World) -> None:
    restrict(world)
    response = world.h.client.post(
        "/v1/orders", headers=world.trader | world.h.key(),
        json=world.h.request(world.account, world.instrument) | {"price_sources": [], "sharing_notice": None},
    )  # fmt: skip
    if response.status_code == 202:  # a contract that tolerates the extra keys must ignore them
        [(_, candidate), *_] = world.h.timeline(world.tenant, response.json()["intent"]["decision_id"])  # fmt: skip
        assert candidate["price_sources"] == [COINDCX]
    else:
        assert response.status_code == 422


def test_when_the_data_service_cannot_say_the_record_is_marked_and_the_order_still_decided(
    world: World,
) -> None:
    """Nothing is assumed to be free to share. The order keeps its record, as every decision
    must, and risk, which cannot price it either, refuses it."""
    world.h.market.down = True
    order = world.submit()
    world.h.market.down = False
    assert order["state"] == "RISK_REJECTED" and order["venue_order_id"] is None
    [(kind, candidate), *_] = world.h.timeline(world.tenant, order["intent"]["decision_id"])
    assert kind == "CANDIDATE_ADMITTED"
    assert candidate["price_sources"] == [pricing.UNKNOWN]
    assert candidate["sharing_notice"] == "Contains figures derived from exchange prices. Not for sharing."  # fmt: skip


def test_a_bot_order_records_whose_price_it_was(bot_world: BotWorld) -> None:  # noqa: F811
    world = bot_world
    world.history("100", "100", "100")
    restrict(world)
    bot = world.started(DCA)
    world.tick(bot["bot_id"])
    (order,) = world.orders(bot["bot_id"])
    [(kind, candidate), *_] = world.h.timeline(world.tenant, order["decision_id"])
    assert kind == "CANDIDATE_ADMITTED" and candidate["policy_version"] == "bot-rules@1"
    assert candidate["price_sources"] == [COINDCX] and candidate["sharing_notice"] == NOTICE


# -- the answers people see ----------------------------------------------------------------


def _seen(world: Any, order_id: str) -> dict[str, Any]:
    response = world.h.client.get(f"/v1/orders/{order_id}", headers=world.trader)
    assert response.status_code == 200, response.text
    return dict(response.json())


def test_an_order_and_its_fills_carry_the_line_that_must_stay_with_them(world: World) -> None:
    open_order = _seen(world, world.submit(type="MARKET", quantity="10")["order_id"])
    assert open_order["fills"], "the order is expected to fill"
    assert open_order.get("sharing_notice") is None
    assert all(fill.get("sharing_notice") is None for fill in open_order["fills"])

    restrict(world, traded=True)
    order = _seen(world, world.submit(type="MARKET", quantity="10")["order_id"])
    assert order["fills"] and order["simulated"] is True
    assert order["sharing_notice"] == NOTICE
    assert all(fill["sharing_notice"] == NOTICE for fill in order["fills"])
    # The list says the same of each order, and the earlier order is as it was.
    listed = world.h.client.get("/v1/orders", headers=world.trader, params={"account_id": world.account})  # fmt: skip
    assert listed.status_code == 200, listed.text
    by_id = {item["order_id"]: item for item in listed.json()["items"]}
    assert by_id[order["order_id"]]["sharing_notice"] == NOTICE
    assert by_id[open_order["order_id"]].get("sharing_notice") is None


def test_the_line_is_what_was_true_when_the_order_was_made(world: World) -> None:
    restrict(world, traded=True)
    order = world.submit(type="MARKET", quantity="10")
    # The instrument is later served from generated prices again: the order's figures are
    # still the restricted provider's.
    listed = world.h.market.instruments[world.instrument]
    world.h.market.instruments[world.instrument] = listed.model_copy(
        update={"venue": "SIM", "data_source": models.DataSource.SYNTHETIC}
    )
    assert _seen(world, order["order_id"])["sharing_notice"] == NOTICE


def test_a_refused_order_made_with_no_word_from_the_data_service_is_marked(world: World) -> None:
    world.h.market.down = True
    order = world.submit()
    world.h.market.down = False
    assert _seen(world, order["order_id"])["sharing_notice"] == "Contains figures derived from exchange prices. Not for sharing."  # fmt: skip


@pytest.mark.req("V3-13.08")
def test_a_preview_carries_the_line_too(world: World) -> None:
    body = world.h.request(world.account, world.instrument, type="MARKET", quantity="10")
    plain = world.h.client.post("/v1/orders/preview", headers=world.trader, json=body)
    assert plain.status_code == 200, plain.text
    assert plain.json().get("sharing_notice") is None
    restrict(world, traded=True)
    marked = world.h.client.post("/v1/orders/preview", headers=world.trader, json=body)
    assert marked.status_code == 200, marked.text
    assert marked.json()["sharing_notice"] == NOTICE and marked.json()["simulated"] is True


def test_a_bot_order_carries_the_line(bot_world: BotWorld) -> None:  # noqa: F811
    world = bot_world
    world.history("100", "100", "100")
    restrict(world, traded=True)
    bot = world.started(DCA)
    world.tick(bot["bot_id"])
    (order,) = world.orders(bot["bot_id"])
    seen = _seen(world, order["order_id"])
    assert seen["sharing_notice"] == NOTICE
    assert seen["fills"] and all(fill["sharing_notice"] == NOTICE for fill in seen["fills"])


def test_a_bots_own_money_carries_the_line_once_it_has_decided_on_such_prices(
    bot_world: BotWorld,  # noqa: F811
) -> None:
    world = bot_world
    world.history("100", "100", "100")
    bot = world.started(DCA)
    assert world.get(bot["bot_id"]).get("sharing_notice") is None
    world.tick(bot["bot_id"])
    assert world.get(bot["bot_id"]).get("sharing_notice") is None  # generated prices

    restrict(world, traded=True)
    world.bar("100")
    world.tick(bot["bot_id"])
    seen = world.get(bot["bot_id"])
    assert seen["sharing_notice"] == NOTICE and seen["simulated"] is True
    listed = world.client.get("/v1/bots", headers=world.trader)
    assert listed.status_code == 200, listed.text
    assert [b["sharing_notice"] for b in listed.json()["items"] if b["bot_id"] == bot["bot_id"]] == [NOTICE]  # fmt: skip
    # Its value and result still rest on those prices after the provider changes.
    market = world.h.market
    market.instruments[world.instrument] = market.instruments[world.instrument].model_copy(
        update={"venue": "SIM", "data_source": models.DataSource.SYNTHETIC}
    )
    world.bar("100")
    world.tick(bot["bot_id"])
    assert world.get(bot["bot_id"])["sharing_notice"] == NOTICE


def test_a_rebalance_proposal_carries_the_line(world: World) -> None:
    desk = Desk(world)
    weights = {world.instrument: "50"}
    assert desk.propose(weights).get("sharing_notice") is None
    restrict(world, traded=True)
    proposal = desk.propose(weights)
    assert proposal["sharing_notice"] == NOTICE and proposal["simulated"] is True


def test_sources_are_merged_without_losing_or_repeating_any() -> None:
    other = COINDCX | {"provider": "Other", "venue": "OTHER"}
    once = pricing.merged([COINDCX], [other, COINDCX], [])
    assert len(once) == 2 and COINDCX in once and other in once
    assert pricing.merged(once, [COINDCX]) == once
    assert pricing.notice([]) is None and pricing.notice(None) is None
    assert pricing.notice(once) == "Contains figures derived from CoinDCX and Other prices. Not for sharing."  # fmt: skip


def test_an_unreadable_quote_is_recorded_as_an_unknown_source(world: World) -> None:
    """The instrument is known but its quote cannot be read: the order manager says
    "unknown, not for sharing" and does not end in an error."""
    oms = world.h.oms
    market = oms.market
    assert market is not None

    class Unreadable:
        async def instrument(self, tenant_id: str, instrument_id: str) -> Any:
            return await market.instrument(tenant_id, instrument_id)

        async def quote(self, tenant_id: str, instrument_id: str) -> Any:
            raise Unavailable("quote: unreadable")

    oms.market = Unreadable()  # type: ignore[assignment]
    try:
        found = world.h.run(oms.price_sources(world.tenant, world.instrument))
    finally:
        oms.market = market
    assert found == [pricing.UNKNOWN]
