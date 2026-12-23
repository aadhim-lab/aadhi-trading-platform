"""A finished order is compared with the books and the Passport is told (V3-27.05)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import psycopg
import pytest
from aadhi_contracts import models
from aadhi_ledger import reconcile
from aadhi_ledger.ports import InstrumentTerms
from aadhi_ledger.reconcile import Evidence, PassportDelivery, compare
from aadhi_ledger.store import OrderRecord, TradeRecord
from aadhi_sdk import testing
from aadhi_sdk.ids import new_id
from aadhi_sdk.outbox import HttpDelivery, OutboxRelay, OutboxTable
from hypothesis import given
from hypothesis import strategies as st

from .conftest import (
    ACCOUNT,
    OTHER_ACCOUNT,
    RELIANCE,
    SIMBANK,
    TCS,
    TENANT_A,
    TENANT_B,
    World,
    build_world,
)

OUTCOME = "reconcile.outcome/v1"
NOW = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
ORDER, DECISION = new_id("order"), new_id("decision")


def found(world: World, order_id: str | None = None) -> list[dict[str, Any]]:
    """Findings, newest first, as a person who holds the account reads them."""
    params = {"order_id": order_id} if order_id else {}
    return world.get(f"/v1/accounts/{ACCOUNT}/reconciliations", params=params)["items"]  # type: ignore[no-any-return]


def checks(finding: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["name"]: c for c in finding["checks"]}


def outcomes(world: World) -> list[models.EventEnvelope]:
    return [e for e in world.outbox() if e.event_type == OUTCOME]


# -- through the service, on both stores ----------------------------------------------------


@pytest.mark.req("V3-27.05")
def test_a_filled_order_whose_fills_position_and_cash_agree_is_reconciled(world: World) -> None:
    order_id = new_id("order")
    first = world.fill(SIMBANK, "BUY", "6", "1500", order=order_id, fees={"brokerage": "20", "taxes": "3.5"})  # fmt: skip
    second = world.fill(SIMBANK, "BUY", "4", "1501.25", order=order_id)
    working = world.order(order_id, SIMBANK, "BUY", "10", state="PARTIALLY_FILLED", filled="6", state_sequence=4)  # fmt: skip
    world.apply(first, working)
    assert found(world) == [], "an order that is still working is not compared"
    filled = world.order(order_id, SIMBANK, "BUY", "10", state="FILLED", filled="10")
    world.apply(second, filled)

    (finding,) = found(world)
    assert finding["status"] == "RECONCILED" and finding["order_state"] == "FILLED"
    assert finding["order_id"] == order_id and finding["instrument_id"] == SIMBANK
    assert finding["decision_id"] == filled.payload["intent"]["decision_id"]
    assert finding["simulated"] is True
    by_name = checks(finding)
    assert list(by_name) == ["FILL", "POSITION", "CASH"]
    assert all(c["agrees"] and c["detail"] is None for c in by_name.values())
    assert by_name["FILL"]["expected"] == by_name["FILL"]["found"] == "10"
    assert by_name["POSITION"]["expected"] == by_name["POSITION"]["found"] == "10"
    # 6 x 1500 + 4 x 1501.25 = 15005, and 23.5 of fees, all paid out.
    assert by_name["CASH"]["expected"] == by_name["CASH"]["found"] == "-15028.5"

    (event,) = outcomes(world)
    assert event.payload == finding and event.simulated is True
    assert event.partition_key == ACCOUNT and event.tenant_id == TENANT_A
    assert event.correlation_id == finding["decision_id"]

    # Told again, nothing new is found and nothing new is recorded.
    assert world.apply(filled)["duplicates"] == 1
    world.apply(world.imported(RELIANCE, "BUY", "1", "2500"))
    assert len(found(world)) == 1 and len(outcomes(world)) == 1


@pytest.mark.req("V3-27.05")
def test_the_order_state_may_arrive_before_its_fills(world: World) -> None:
    order_id = new_id("order")
    world.apply(world.order(order_id, SIMBANK, "SELL", "5", state="FILLED", filled="5"))
    assert found(world) == [], "the fills are still on their way"
    world.clock.advance(seconds=30)
    world.apply(world.fill(SIMBANK, "SELL", "5", "1500", order=order_id, fees={"brokerage": "10"}))
    (finding,) = found(world)
    assert finding["status"] == "RECONCILED"
    assert checks(finding)["POSITION"]["found"] == "-5", "a short position"
    assert checks(finding)["CASH"]["found"] == "7490", "proceeds in, fee out"


@pytest.mark.req("V3-27.05")
def test_an_old_state_never_replaces_a_newer_one(world: World) -> None:
    order_id = new_id("order")
    decision = new_id("decision")
    world.apply(world.fill(SIMBANK, "BUY", "3", "1500", order=order_id))
    world.apply(world.order(order_id, SIMBANK, "BUY", "3", state="FILLED", filled="3", decision=decision, state_sequence=6))  # fmt: skip
    world.apply(world.order(order_id, SIMBANK, "BUY", "3", state="WORKING", filled="0", decision=decision, state_sequence=3))  # fmt: skip
    (finding,) = found(world)
    assert finding["status"] == "RECONCILED" and finding["order_state"] == "FILLED"


@pytest.mark.req("V3-27.05")
def test_a_fill_that_never_arrives_is_an_exception_after_the_wait(world: World) -> None:
    order_id = new_id("order")
    world.apply(world.fill(SIMBANK, "BUY", "6", "1500", order=order_id))
    world.apply(world.order(order_id, SIMBANK, "BUY", "10", state="FILLED", filled="10"))
    assert found(world) == []
    world.clock.advance(minutes=3)
    world.apply(world.imported(RELIANCE, "BUY", "1", "2500"))  # any later delivery for the account
    (finding,) = found(world)
    assert finding["status"] == "EXCEPTION"
    by_name = checks(finding)
    assert by_name["FILL"] == {
        "name": "FILL", "agrees": False, "expected": "10", "found": "6",
        "detail": "The order reports more filled than the fills the ledger has received.",
    }  # fmt: skip
    assert by_name["POSITION"]["agrees"] and by_name["CASH"]["agrees"], "what was booked is right"

    # The same finding is not recorded again; the missing fill, when it comes, clears it.
    world.apply(world.imported(RELIANCE, "BUY", "1", "2500"))
    assert len(found(world)) == 1
    world.apply(world.fill(SIMBANK, "BUY", "4", "1500", order=order_id))
    newest, older = found(world, order_id)
    assert (newest["status"], older["status"]) == ("RECONCILED", "EXCEPTION")
    assert older == finding, "the earlier finding is kept as it was"
    assert [e.payload["status"] for e in outcomes(world)] == ["EXCEPTION", "RECONCILED"]


@pytest.mark.req("V3-27.05")
def test_more_booked_than_the_order_reports_is_an_exception_at_once(world: World) -> None:
    order_id = new_id("order")
    world.apply(
        world.fill(SIMBANK, "BUY", "6", "1500", order=order_id),
        world.order(order_id, SIMBANK, "BUY", "10", state="CANCELED", filled="6"),
    )
    assert found(world)[0]["status"] == "RECONCILED", "a part-filled, cancelled order agrees"
    # A fill the order manager never counted, after the order was found to agree.
    world.apply(world.fill(SIMBANK, "BUY", "2", "1500", order=order_id))
    newest = found(world)[0]
    assert newest["status"] == "EXCEPTION"
    assert checks(newest)["FILL"]["expected"] == "6" and checks(newest)["FILL"]["found"] == "8"
    assert "more for this order" in checks(newest)["FILL"]["detail"]


@pytest.mark.req("V3-27.05")
def test_a_fill_that_cannot_be_booked_is_an_exception_until_it_can(world: World) -> None:
    order_id = new_id("order")
    unknown = new_id("instrument")
    fill = world.fill(unknown, "BUY", "5", "100", order=order_id)
    assert world.apply(fill)["parked"] == 1
    world.apply(world.order(order_id, unknown, "BUY", "5", state="FILLED", filled="5"))
    (finding,) = found(world)
    assert finding["status"] == "EXCEPTION"
    by_name = checks(finding)
    assert by_name["FILL"]["found"] == "0" and "could not be booked" in by_name["FILL"]["detail"]
    assert by_name["CASH"]["agrees"] and by_name["POSITION"]["agrees"], "nothing was booked"

    world.market.instruments[unknown] = InstrumentTerms(unknown, "INR", Decimal(1), "EQUITY", "SIM", "NEWCO")  # fmt: skip
    world.apply(world.imported(RELIANCE, "BUY", "1", "2500"))  # brings the parked fill back
    newest = found(world, order_id)[0]
    assert newest["status"] == "RECONCILED" and checks(newest)["FILL"]["found"] == "5"


@pytest.mark.req("V3-27.05")
@pytest.mark.parametrize("state", ["CANCELED", "REJECTED", "EXPIRED", "RISK_REJECTED"])
def test_an_order_that_ended_without_a_fill_is_reconciled_with_nothing_booked(
    world: World, state: str
) -> None:
    order_id = new_id("order")
    world.apply(world.order(order_id, TCS, "BUY", "10", state=state, filled="0"))
    (finding,) = found(world)
    assert finding["status"] == "RECONCILED" and finding["order_state"] == state
    assert {c["name"]: (c["expected"], c["found"]) for c in finding["checks"]} == {
        "FILL": ("0", "0"), "POSITION": ("0", "0"), "CASH": ("0", "0"),
    }  # fmt: skip


@pytest.mark.req("V3-27.05")
def test_what_is_not_final_or_has_no_decision_is_never_called_reconciled(world: World) -> None:
    unknown, manual = new_id("order"), new_id("order")
    world.apply(
        world.fill(SIMBANK, "BUY", "5", "1500", order=unknown),
        world.order(unknown, SIMBANK, "BUY", "5", state="UNKNOWN", filled="5"),
        world.fill(SIMBANK, "BUY", "1", "1500", order=manual),
        world.order(manual, SIMBANK, "BUY", "1", state="FILLED", filled="1", decision=None),
    )
    world.clock.advance(hours=1)
    world.apply(world.imported(RELIANCE, "BUY", "1", "2500"))
    assert found(world) == [] and outcomes(world) == []


@pytest.mark.req("V3-27.05", "V3-13.15")
def test_findings_are_read_by_those_who_may_read_the_account(world: World) -> None:
    mine, theirs = new_id("order"), new_id("order")
    world.apply(world.order(mine, TCS, "BUY", "1", state="CANCELED", filled="0"))
    world.apply(world.order(theirs, TCS, "BUY", "1", state="CANCELED", filled="0", account=OTHER_ACCOUNT))  # fmt: skip
    for _ in range(4):
        world.apply(world.order(new_id("order"), TCS, "BUY", "1", state="EXPIRED", filled="0"))
    assert len(found(world)) == 5 and len(found(world, mine)) == 1
    assert all(f["account_id"] == ACCOUNT for f in found(world))

    path = f"/v1/accounts/{ACCOUNT}/reconciliations"
    seen: list[str] = []
    cursor: str | None = None
    while True:
        page = world.get(path, params={"limit": 2} | ({"cursor": cursor} if cursor else {}))
        seen += [f["reconciliation_id"] for f in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == [f["reconciliation_id"] for f in found(world)] and seen == sorted(seen, reverse=True)  # fmt: skip

    outsider = world.user(accounts=(OTHER_ACCOUNT,))
    assert world.client.get(path, headers=outsider).status_code == 404
    stranger = world.user(TENANT_B, (ACCOUNT,))
    assert world.client.get(path, headers=stranger).json()["items"] == []
    assert world.client.get(path, headers=world.service_caller("risk")).status_code == 200
    assert world.client.get(path, headers=world.service_caller("research")).status_code == 403
    assert world.client.get(path).status_code == 401
    by_ingress = world.deliver(world.order(new_id("order"), TCS, "BUY", "1", state="FILLED", filled="1"), by="ingress")  # fmt: skip
    assert by_ingress.status_code == 403, "only the order manager reports an order's state"


def test_a_finding_cannot_be_changed_in_the_database(
    ledger_database: testing.TestDatabase,
) -> None:
    for world in build_world("postgres", ledger_database):
        world.apply(world.order(new_id("order"), TCS, "BUY", "1", state="CANCELED", filled="0"))
        with psycopg.connect(ledger_database.service_dsn("ledger"), autocommit=True) as conn:
            count = "SELECT count(*) FROM ledger.order_reconciliations"
            assert conn.execute(count).fetchone() == (0,), "no tenant, no rows"
            assert conn.execute("SELECT count(*) FROM ledger.orders").fetchone() == (0,)
            conn.execute("SELECT set_config('app.tenant_id', %s, false)", [TENANT_A])
            assert conn.execute(count).fetchone() == (1,)
            for statement in (
                "UPDATE ledger.order_reconciliations SET status = 'RECONCILED'",
                "DELETE FROM ledger.order_reconciliations",
                "TRUNCATE ledger.order_reconciliations",
            ):
                with pytest.raises(psycopg.Error):
                    conn.execute(statement)


# -- the comparison itself ------------------------------------------------------------------


def an_order(filled: str, *, side: str = "BUY", since: datetime | None = NOW) -> OrderRecord:
    return OrderRecord(
        order_id=ORDER, account_id=ACCOUNT, decision_id=DECISION, instrument_id=SIMBANK,
        side=models.Side(side), state="FILLED", state_sequence=5,
        filled_quantity=Decimal(filled), simulated=True, final_since=since,
    )  # fmt: skip


def a_fill(quantity: str, price: str, *, side: str = "BUY", fee: str = "0", instrument: str = SIMBANK, multiplier: str = "1") -> TradeRecord:  # fmt: skip
    return TradeRecord(
        trade_id=new_id("fill"), account_id=ACCOUNT, instrument_id=instrument,
        side=models.Side(side), quantity=Decimal(quantity), price=Decimal(price), currency="INR",
        multiplier=Decimal(multiplier), executed_at=NOW, source_type="FILL",
        source_event_id=new_id("event"), source_confidence=models.SourceConfidence.SYNTHETIC,
        simulated=True, fees=[("brokerage", Decimal(fee))] if fee != "0" else [],
        order_id=ORDER, recorded_at=NOW,
    )  # fmt: skip


def evidence(order: OrderRecord, fills: list[TradeRecord], **changes: Any) -> Evidence:
    """Books that agree with ``fills``, with any figure replaced by ``changes``."""
    signed = sum((f.quantity if f.side is models.Side.BUY else -f.quantity for f in fills), Decimal(0))  # fmt: skip
    base: dict[str, Any] = {
        "order": order, "fills": fills, "unbooked": 0,
        "instrument_trades": [(f.side, f.quantity) for f in fills],
        "position": signed if fills else None, "cash_posted": reconcile.expected_cash(fills),
    }  # fmt: skip
    return Evidence(**(base | changes))


def agreement(result: list[dict[str, Any]] | None) -> dict[str, bool]:
    assert result is not None
    return {c["name"]: c["agrees"] for c in result}


@pytest.mark.req("V3-27.05")
def test_each_check_fails_alone_and_says_what_it_found() -> None:
    order = an_order("10")
    fills = [a_fill("10", "100", fee="5")]
    late = NOW + timedelta(hours=1)
    assert agreement(compare(evidence(order, fills), late)) == {"FILL": True, "POSITION": True, "CASH": True}  # fmt: skip

    wrong_position = compare(evidence(order, fills, position=Decimal(9)), late)
    assert agreement(wrong_position) == {"FILL": True, "POSITION": False, "CASH": True}
    assert wrong_position is not None and wrong_position[1]["expected"] == "10"
    assert wrong_position[1]["found"] == "9"
    assert "not the sum" in wrong_position[1]["detail"]

    no_position = compare(evidence(order, fills, position=None), late)
    assert no_position is not None and no_position[1]["found"] is None
    assert not no_position[1]["agrees"] and "no position" in no_position[1]["detail"]

    wrong_cash = compare(evidence(order, fills, cash_posted=Decimal("-1000")), late)
    assert agreement(wrong_cash) == {"FILL": True, "POSITION": True, "CASH": False}
    assert wrong_cash is not None
    assert (wrong_cash[2]["expected"], wrong_cash[2]["found"]) == ("-1005", "-1000")

    unposted = compare(evidence(order, fills, cash_posted=None), late)
    assert unposted is not None and unposted[2]["found"] is None and not unposted[2]["agrees"]
    assert "no posting" in unposted[2]["detail"]

    stray = [a_fill("10", "100", instrument=TCS)]
    other_instrument = compare(evidence(order, stray), late)
    assert other_instrument is not None and not other_instrument[0]["agrees"]
    assert "another instrument" in other_instrument[0]["detail"]
    other_side = compare(evidence(order, [a_fill("10", "100", side="SELL")]), late)
    assert other_side is not None and not other_side[0]["agrees"]

    for result in (wrong_position, wrong_cash, other_instrument):
        assert reconcile.finding(order, result, late).status.value == "EXCEPTION"
    assert reconcile.finding(order, compare(evidence(order, fills), late) or [], late).status.value == "RECONCILED"  # fmt: skip


@pytest.mark.req("V3-27.05")
def test_the_wait_is_only_for_fills_that_may_still_arrive() -> None:
    order = an_order("10")
    short = evidence(order, [a_fill("6", "100")])
    assert compare(short, NOW + timedelta(seconds=119)) is None
    assert compare(short, NOW + timedelta(seconds=120)) is not None
    over = evidence(order, [a_fill("11", "100")])
    assert agreement(compare(over, NOW))["FILL"] is False, "too much never waits"
    unbooked = evidence(order, [a_fill("6", "100")], unbooked=1)
    assert agreement(compare(unbooked, NOW))["FILL"] is False, "a known problem never waits"
    # Enough quantity, but one fill could not be booked: still not agreed.
    assert agreement(compare(evidence(order, [a_fill("10", "100")], unbooked=1), NOW))["FILL"] is False  # fmt: skip


quantities = st.decimals(min_value=Decimal("0.001"), max_value=Decimal("100000"), places=3)
prices = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("1000000"), places=2)
fees = st.decimals(min_value=Decimal("0"), max_value=Decimal("5000"), places=2)
some_fills = st.lists(st.tuples(quantities, prices, fees), min_size=1, max_size=6)


@pytest.mark.req("V3-27.05")
@given(some_fills, st.sampled_from(["BUY", "SELL"]), st.sampled_from(["1", "25", "0.001"]))
def test_books_that_match_always_reconcile_and_any_other_figure_never_does(
    parts: list[tuple[Decimal, Decimal, Decimal]], side: str, multiplier: str
) -> None:
    fills = [a_fill(str(q), str(p), side=side, fee=str(f), multiplier=multiplier) for q, p, f in parts]  # fmt: skip
    total = sum((q for q, _, _ in parts), Decimal(0))
    order = an_order(str(total), side=side)
    assert all(agreement(compare(evidence(order, fills), NOW)).values())
    # Exact arithmetic: value and fees, with the sign of the side.
    value = sum((q * p * Decimal(multiplier) for q, p, _ in parts), Decimal(0))
    paid = sum((f for _, _, f in parts), Decimal(0))
    assert reconcile.expected_cash(fills) == (value if side == "SELL" else -value) - paid
    smallest = Decimal("0.000000001")
    off_cash = evidence(order, fills, cash_posted=reconcile.expected_cash(fills) + smallest)
    assert agreement(compare(off_cash, NOW)) == {"FILL": True, "POSITION": True, "CASH": False}
    held = total if side == "BUY" else -total
    off_position = evidence(order, fills, position=held + smallest)
    assert agreement(compare(off_position, NOW))["POSITION"] is False
    off_order = an_order(str(total - smallest), side=side)
    assert agreement(compare(evidence(off_order, fills), NOW))["FILL"] is False


# -- telling the Passport -------------------------------------------------------------------


class Passport:
    """Stands in for the Passport service's append endpoint."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer = 201

    def client(self) -> httpx.AsyncClient:
        def handler(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            if self.answer == 0:
                raise httpx.ConnectError("no route")
            return httpx.Response(self.answer, json={})

        return httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://passport")


async def token_for(tenant_id: str) -> str:
    return f"ledger-token-for-{tenant_id}"


@pytest.fixture
def pg(ledger_database: testing.TestDatabase) -> Any:
    yield from build_world("postgres", ledger_database)


@pytest.mark.req("V3-27.05")
def test_the_relay_writes_each_finding_to_the_decisions_passport(pg: World) -> None:
    world = pg
    order_id = new_id("order")
    world.apply(world.fill(SIMBANK, "BUY", "6", "1500", order=order_id))
    world.apply(world.order(order_id, SIMBANK, "BUY", "10", state="FILLED", filled="10"))
    world.clock.advance(minutes=5)
    world.apply(world.imported(RELIANCE, "BUY", "1", "2500"))
    (finding,) = found(world)
    assert finding["status"] == "EXCEPTION"

    passport = Passport()
    delivery = PassportDelivery(None, token_for, passport.client())
    assert delivery.topics == [OUTCOME]
    relay = OutboxRelay(world.store.database, delivery, table=OutboxTable(order_by="seq"), topics=delivery.topics)  # fmt: skip
    portal = world.client.portal
    assert portal is not None

    # While the Passport is down or refuses the ledger, the finding waits and is tried again.
    for answer in (0, 503, 401):
        passport.answer = answer
        result = portal.call(relay.drain)
        assert (result.published, result.failed) == (0, 1), answer
    passport.requests.clear()
    passport.answer = 201
    assert portal.call(relay.drain).published == 1
    (request,) = passport.requests
    assert request.method == "POST" and request.url.path == "/internal/v1/passport/events"
    assert request.headers["Authorization"] == f"Bearer ledger-token-for-{TENANT_A}"
    assert request.headers["Idempotency-Key"] == f"reconciled-{finding['reconciliation_id']}"
    body = json.loads(request.content)
    models.PassportEventAppend.model_validate(body)
    models.PassportReconciliationPayload.model_validate(body["payload"])
    assert body == {
        "decision_id": finding["decision_id"], "event_type": "RECONCILED",
        "event_time": finding["reconciled_at"],
        "payload": {"status": "EXCEPTION", "outcome_ref": finding["reconciliation_id"]},
    }  # fmt: skip
    assert portal.call(relay.drain).published == 0, "sent once"
    assert len(passport.requests) == 1

    # The later, agreeing finding follows, and only findings go to the Passport.
    world.apply(world.fill(SIMBANK, "BUY", "4", "1500", order=order_id))
    assert portal.call(relay.drain).published == 1
    assert json.loads(passport.requests[-1].content)["payload"]["status"] == "RECONCILED"
    assert len(passport.requests) == 2


@pytest.mark.req("V3-27.05")
@pytest.mark.parametrize("answer", [404, 409, 422])
def test_a_refusal_that_will_not_change_does_not_hold_later_findings(answer: int) -> None:
    passport = Passport()
    passport.answer = answer
    delivery = PassportDelivery(None, token_for, passport.client())
    envelope = {"payload": {"reconciliation_id": "rcn_x", "decision_id": "dec_x", "status": "RECONCILED", "reconciled_at": NOW.isoformat()}}  # fmt: skip
    publish = delivery.publish(topic=OUTCOME, key=ACCOUNT, value=json.dumps(envelope).encode(), event_id="evt_x", tenant_id=TENANT_A)  # fmt: skip
    asyncio.run(publish)
    assert len(passport.requests) == 1


@pytest.mark.req("V3-27.05")
def test_other_events_go_to_their_subscribers_and_not_to_the_passport() -> None:
    passport, seen = Passport(), []

    def subscriber(request: httpx.Request) -> httpx.Response:
        seen.append(request.url)
        return httpx.Response(200, json={})

    routed = HttpDelivery(
        {"ledger.posted/v1": ["http://tca/in"], OUTCOME: ["http://web/in"]}, token_for,
        httpx.AsyncClient(transport=httpx.MockTransport(subscriber)),
    )  # fmt: skip
    delivery = PassportDelivery(routed, token_for, passport.client())
    assert delivery.topics == ["ledger.posted/v1", OUTCOME]
    finding = {"payload": {"reconciliation_id": "rcn_x", "decision_id": "dec_x", "status": "RECONCILED", "reconciled_at": NOW.isoformat()}}  # fmt: skip

    async def run() -> None:
        await delivery.publish(topic="ledger.posted/v1", key=ACCOUNT, value=b"{}", event_id="evt_1", tenant_id=TENANT_A)  # fmt: skip
        await delivery.publish(topic=OUTCOME, key=ACCOUNT, value=json.dumps(finding).encode(), event_id="evt_2", tenant_id=TENANT_A)  # fmt: skip
        await delivery.close()

    asyncio.run(run())
    assert [str(u) for u in seen] == ["http://tca/in", "http://web/in"]
    assert len(passport.requests) == 1
    assert PassportDelivery(routed, token_for, None).topics == ["ledger.posted/v1", OUTCOME]
    assert PassportDelivery(None, token_for, None).topics == []
