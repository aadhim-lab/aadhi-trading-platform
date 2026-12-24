"""Activity outside the platform (V3-12.02): what a venue statement shows that the platform
did not do is detected once, reported, and cleared only when the two sides agree again."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_ledger.statement import Books, compare, outside
from hypothesis import given
from hypothesis import strategies as st

from .conftest import ACCOUNT, OTHER_ACCOUNT, RELIANCE, SIMBANK, T0, TENANT_B, World
from .test_service import open_account
from .test_statement import END, body, fills, held, record, row, statement, submit

D = Decimal
REQ = pytest.mark.req("V3-12.02")
PATH = f"/v1/accounts/{ACCOUNT}/external-activity"
ELSEWHERE = {
    "venue_execution_id": "EXT-1", "instrument_id": RELIANCE, "side": "BUY", "quantity": "2",
    "price": {"amount": "2500", "currency": "INR"}, "fees": None,
    "executed_at": (T0 + timedelta(minutes=30)).isoformat(),
}  # fmt: skip


def activity(world: World, **params: Any) -> list[dict[str, Any]]:
    return world.get(PATH, params=params)["items"]  # type: ignore[no-any-return]


def exceptions(world: World) -> list[dict[str, Any]]:
    return [e.payload for e in world.outbox() if e.event_type == "reconcile.exception/v1"]


def closures(world: World) -> list[dict[str, Any]]:
    return [e.payload for e in world.outbox() if e.event_type == "reconcile.resolved/v1"]


# -- telling outside activity from an ordinary difference ---------------------------------


@REQ
def test_an_execution_the_books_lack_is_a_trade_made_elsewhere() -> None:
    trades = [record(1), record(2)]
    given_statement = statement([row(r) for r in trades] + [ELSEWHERE])
    [found] = outside(given_statement, compare(given_statement, Books(trades, {}, None)).breaks)
    assert (found.kind, found.case_kind, found.venue_execution_id) == ("TRADE", "UNKNOWN_FILL", "EXT-1")  # fmt: skip
    assert (found.instrument_id, found.quantity, found.side) == (RELIANCE, D(2), models.Side.BUY)
    assert found.key == "TRADE|PAPER|EXT-1"


@REQ
def test_cash_and_holdings_are_outside_activity_only_when_every_trade_agrees() -> None:
    trades = [record(1)]
    books = Books(trades, held(trades), {"INR": D(1000)})
    moved = statement([row(trades[0])], {SIMBANK: D(15)}, {"INR": "400"})
    found = outside(moved, compare(moved, books).breaks)
    assert sorted((f.kind, f.case_kind) for f in found) == [
        ("HOLDING_CHANGE", "POSITION_MISMATCH"),
        ("WITHDRAWAL", "CASH_MISMATCH"),
    ]
    by_kind = {f.kind: f for f in found}
    assert by_kind["WITHDRAWAL"].amount == models.Money(amount=D(600), currency="INR")
    assert (by_kind["HOLDING_CHANGE"].quantity, by_kind["HOLDING_CHANGE"].instrument_id) == (D(5), SIMBANK)  # fmt: skip
    paid_in = statement([row(trades[0])], held(trades), {"INR": "1250.5"})
    [deposit] = outside(paid_in, compare(paid_in, books).breaks)
    assert (deposit.kind, deposit.amount) == ("DEPOSIT", models.Money(amount=D("250.5"), currency="INR"))  # fmt: skip

    # With a trade that differs, the same cash difference may simply follow from it.
    unclear = statement([row(trades[0], quantity="11")], {SIMBANK: D(11)}, {"INR": "900"})
    breaks = compare(unclear, books).breaks
    assert {b["kind"] for b in breaks} == {"TRADE_DIFFERS", "POSITION_DIFFERS", "CASH_DIFFERS"}
    assert outside(unclear, breaks) == []


@REQ
@given(count=st.integers(0, 8), added=st.sets(st.integers(100, 140), max_size=6))
def test_every_execution_made_elsewhere_is_found_once(count: int, added: set[int]) -> None:
    trades = [record(n) for n in range(1, count + 1)]
    extra = [row(record(n)) for n in sorted(added)]
    given_statement = statement([row(r) for r in trades] + extra + extra[:1])
    found = outside(given_statement, compare(given_statement, Books(trades, {}, None)).breaks)
    assert sorted(f.venue_execution_id or "" for f in found) == sorted(f"X{n}" for n in added)
    assert all(f.kind == "TRADE" for f in found)


# -- through the service ------------------------------------------------------------------


@REQ
def test_a_trade_made_elsewhere_is_detected_and_reported(world: World) -> None:
    open_account(world, cash="100000")
    events = fills(world)
    agreed = body(world, events)
    before = (world.entries(), world.positions())
    assert world.portfolio()["reconciliation_status"] == "NOT_APPLICABLE"

    finding = submit(world, agreed | {"trades": [*agreed["trades"], ELSEWHERE]}).json()
    [item] = activity(world)
    assert finding["external_activity_ids"] == [item["external_activity_id"]]
    assert (item["kind"], item["status"], item["venue"]) == ("TRADE", "OPEN", "PAPER")
    assert (item["venue_execution_id"], item["instrument_id"], item["side"], item["quantity"]) == ("EXT-1", RELIANCE, "BUY", "2")  # fmt: skip
    assert item["price"] == {"amount": "2500", "currency": "INR"}
    assert item["occurred_at"] == ELSEWHERE["executed_at"].replace("+00:00", "Z")
    assert item["statement_reconciliation_id"] == finding["statement_reconciliation_id"]
    assert item["simulated"] is True and item["resolved_at"] is None

    # Reported: a case is open, the event that blocks new exposure is written, and the
    # account says it does not reconcile.
    [announced] = exceptions(world)
    assert (announced["kind"], announced["status"]) == ("UNKNOWN_FILL", "OPEN")
    assert (announced["case_id"], announced["external_activity_id"]) == (item["case_id"], item["external_activity_id"])  # fmt: skip
    assert world.portfolio()["reconciliation_status"] == "EXCEPTION"
    # Detected, not booked: the books are as they were.
    assert (world.entries(), world.positions()) == before


@REQ
def test_the_same_activity_in_a_second_statement_is_not_reported_twice(world: World) -> None:
    open_account(world, cash="100000")
    agreed = body(world, fills(world))
    seeded = agreed | {"trades": [*agreed["trades"], ELSEWHERE]}
    first = submit(world, seeded).json()
    second = submit(world, seeded).json()
    assert second["statement_reconciliation_id"] != first["statement_reconciliation_id"]
    assert second["external_activity_ids"] == first["external_activity_ids"]
    assert len(activity(world)) == 1 and len(exceptions(world)) == 1


@REQ
def test_it_is_cleared_when_the_books_have_the_trade(world: World) -> None:
    open_account(world, cash="100000")
    events = fills(world)
    agreed = body(world, events)
    submit(world, agreed | {"trades": [*agreed["trades"], ELSEWHERE]})
    # A statement that ends before the trade's time says nothing about it.
    earlier = agreed | {"period_end": (T0 + timedelta(minutes=10)).isoformat()}
    assert submit(world, earlier).json()["status"] == "RECONCILED"
    assert activity(world)[0]["status"] == "OPEN"
    assert world.portfolio()["reconciliation_status"] == "EXCEPTION"

    late = world.fill(RELIANCE, "BUY", "2", "2500", at=T0 + timedelta(minutes=30), execution="EXT-1")  # fmt: skip
    world.apply(late)
    finding = submit(world, body(world, [*events, late])).json()
    assert (finding["status"], finding["external_activity_ids"]) == ("RECONCILED", [])
    [item] = activity(world)
    assert item["status"] == "RESOLVED" and item["resolved_at"] is not None
    assert item["resolution"] == "BOOKED"
    assert item["resolved_by_statement_reconciliation_id"] == finding["statement_reconciliation_id"]
    assert activity(world, status="OPEN") == []
    assert world.portfolio()["reconciliation_status"] == "RECONCILED"
    # The same case is announced closed, once, so that whoever blocked on it can let go.
    [opened], [closed] = exceptions(world), closures(world)
    assert (closed["case_id"], closed["status"]) == (opened["case_id"], "RESOLVED")
    assert closed["external_activity_id"] == item["external_activity_id"]
    assert closed["resolved_at"] is not None and opened["resolved_at"] is None
    submit(world, body(world, [*events, late]))
    assert len(closures(world)) == 1


@REQ
def test_a_mistaken_execution_is_withdrawn_by_a_later_statement_that_covers_its_time(
    world: World,
) -> None:
    """A mistyped execution ID, or a trade that never happened, cannot be booked. Without a
    way to withdraw it the case would stay open for ever."""
    open_account(world, cash="100000")
    agreed = body(world, fills(world))
    submit(world, agreed | {"trades": [*agreed["trades"], ELSEWHERE]})
    assert world.portfolio()["reconciliation_status"] == "EXCEPTION"

    # Another venue's statement is no evidence about this one.
    submit(world, agreed | {"venue": "OTHER", "trades": [], "positions": None, "cash": None})
    assert activity(world)[0]["status"] == "OPEN"

    finding = submit(world, agreed).json()
    assert finding["status"] == "RECONCILED"
    [item] = activity(world)
    assert (item["status"], item["resolution"]) == ("RESOLVED", "NOT_IN_LATER_STATEMENT")
    assert item["resolved_by_statement_reconciliation_id"] == finding["statement_reconciliation_id"]
    [opened], [closed] = exceptions(world), closures(world)
    assert (closed["case_id"], closed["status"]) == (opened["case_id"], "RESOLVED")
    assert world.portfolio()["reconciliation_status"] == "RECONCILED"
    # If the venue lists it again, it is reported again as a new case.
    submit(world, agreed | {"trades": [*agreed["trades"], ELSEWHERE]})
    [again] = activity(world)
    assert (again["status"], again["resolution"]) == ("OPEN", None)
    assert again["case_id"] != item["case_id"] and len(exceptions(world)) == 2


@REQ
def test_a_withdrawal_and_a_transfer_are_detected_when_every_trade_agrees(world: World) -> None:
    open_account(world, cash="100000")
    agreed = body(world, fills(world))
    books_cash = D(agreed["cash"][0]["amount"])
    moved = agreed | {
        "cash": [{"amount": str(books_cash - 25000), "currency": "INR"}],
        "positions": [*agreed["positions"], {"instrument_id": RELIANCE, "quantity": "7"}],
    }
    finding = submit(world, moved).json()
    items = {i["kind"]: i for i in activity(world)}
    assert set(items) == {"WITHDRAWAL", "HOLDING_CHANGE"}
    assert sorted(finding["external_activity_ids"]) == sorted(i["external_activity_id"] for i in items.values())  # fmt: skip
    assert items["WITHDRAWAL"]["amount"] == {"amount": "25000", "currency": "INR"}
    assert (items["HOLDING_CHANGE"]["instrument_id"], items["HOLDING_CHANGE"]["quantity"]) == (RELIANCE, "7")  # fmt: skip
    assert items["WITHDRAWAL"]["occurred_at"] is None
    assert sorted(e["kind"] for e in exceptions(world)) == ["CASH_MISMATCH", "POSITION_MISMATCH"]

    # A later statement on which cash and holdings agree clears both.
    world.clock.now = END + timedelta(hours=1)
    later = agreed | {"period_end": world.clock.now.isoformat()}
    assert submit(world, later).json()["status"] == "RECONCILED"
    assert {i["status"] for i in activity(world)} == {"RESOLVED"}
    assert {i["resolution"] for i in activity(world)} == {"AGREES_AGAIN"}
    assert sorted(c["case_id"] for c in closures(world)) == sorted(e["case_id"] for e in exceptions(world))  # fmt: skip
    assert world.portfolio()["reconciliation_status"] == "RECONCILED"


@REQ
def test_a_cash_difference_beside_a_trade_difference_is_not_called_a_withdrawal(
    world: World,
) -> None:
    open_account(world, cash="100000")
    agreed = body(world, fills(world))
    rows = [dict(line) for line in agreed["trades"]]
    rows[0]["quantity"] = "11"
    finding = submit(
        world, agreed | {"trades": rows, "cash": [{"amount": "1", "currency": "INR"}]}
    ).json()
    assert finding["status"] == "EXCEPTION" and finding["external_activity_ids"] == []
    assert activity(world) == [] and exceptions(world) == []
    # The account still does not reconcile, and says so.
    assert world.portfolio()["reconciliation_status"] == "EXCEPTION"


@REQ
def test_external_activity_is_paged_and_stays_with_its_account(world: World) -> None:
    open_account(world, cash="100000")
    agreed = body(world, fills(world))
    extra = [ELSEWHERE | {"venue_execution_id": f"EXT-{n}"} for n in range(1, 4)]
    submit(world, agreed | {"trades": [*agreed["trades"], *extra]})
    first = world.get(PATH, params={"limit": 2})
    rest = world.get(PATH, params={"limit": 2, "cursor": first["next_cursor"]})
    seen = [i["venue_execution_id"] for i in first["items"] + rest["items"]]
    assert sorted(seen) == ["EXT-1", "EXT-2", "EXT-3"] and rest.get("next_cursor") is None

    assert world.client.get(PATH, headers=world.user(accounts=(OTHER_ACCOUNT,))).status_code == 404
    assert world.client.get(PATH, headers=world.user(tenant=TENANT_B)).json()["items"] == []
    assert world.client.get(PATH, params={"status": "MAYBE"}, headers=world.user()).status_code == 422  # fmt: skip
    # The risk service may read it: it decides what an open case blocks.
    assert len(world.client.get(PATH, headers=world.service_caller("risk")).json()["items"]) == 3
    assert world.client.get(PATH, headers=world.service_caller("control")).status_code == 403
