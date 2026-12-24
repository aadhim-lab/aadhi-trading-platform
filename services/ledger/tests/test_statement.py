"""Comparing the books with a venue statement (V3-12.02): every difference is found, and
nothing is changed to hide one."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_ledger.statement import Books, compare
from aadhi_ledger.store import TradeRecord
from aadhi_sdk.ids import new_id
from hypothesis import example, given, settings
from hypothesis import strategies as st

from .conftest import ACCOUNT, OTHER_ACCOUNT, RELIANCE, SIMBANK, T0, TCS, TENANT_B, World
from .test_service import open_account

D = Decimal
REQ = pytest.mark.req("V3-12.02")
PATH = f"/v1/accounts/{ACCOUNT}/statement-reconciliations"
END = T0 + timedelta(hours=2)


# -- the comparison itself ----------------------------------------------------------------


def record(n: int, side: str = "BUY", quantity: str = "10", price: str = "100", *, fees: str = "0", instrument: str = SIMBANK, execution: bool = True) -> TradeRecord:  # fmt: skip
    return TradeRecord(
        trade_id=new_id("fill"), account_id=ACCOUNT, instrument_id=instrument,
        side=models.Side(side), quantity=D(quantity), price=D(price), currency="INR",
        multiplier=D(1), executed_at=T0 + timedelta(minutes=n), source_type="FILL",
        source_event_id=new_id("event"), source_confidence=models.SourceConfidence.SYNTHETIC,
        simulated=True, fees=[("brokerage", D(fees))] if D(fees) else [],
        venue="PAPER", recorded_at=T0,
        natural_key=f"PAPER|{ACCOUNT}|X{n}" if execution else None,
    )  # fmt: skip


def row(r: TradeRecord, n: int | None = None, **changes: Any) -> dict[str, Any]:
    """The statement line that agrees with a trade in the books."""
    key = r.natural_key.split("|")[2] if r.natural_key else f"V{n}"
    return {
        "venue_execution_id": key, "instrument_id": r.instrument_id, "side": r.side.value,
        "quantity": str(r.quantity), "price": {"amount": str(r.price), "currency": r.currency},
        "fees": {"amount": str(sum((a for _, a in r.fees), D(0))), "currency": r.currency},
        "executed_at": r.executed_at.isoformat(),
    } | changes  # fmt: skip


def held(trades: list[TradeRecord]) -> dict[str, Decimal]:
    total: dict[str, Decimal] = {}
    for r in trades:
        signed = r.quantity if r.side is models.Side.BUY else -r.quantity
        total[r.instrument_id] = total.get(r.instrument_id, D(0)) + signed
    return {k: v for k, v in total.items() if v != 0}


def statement(rows: list[dict[str, Any]], positions: dict[str, Decimal] | None = None, cash: dict[str, str] | None = None) -> models.VenueStatement:  # fmt: skip
    return models.VenueStatement.model_validate(
        {
            "venue": "PAPER", "origin": "SIMULATED", "period_start": T0.isoformat(),
            "period_end": END.isoformat(), "trades": rows,
            "positions": None if positions is None else [
                {"instrument_id": k, "quantity": str(v)} for k, v in positions.items()
            ],
            "cash": None if cash is None else [
                {"amount": v, "currency": k} for k, v in cash.items()
            ],
        }
    )  # fmt: skip


def kinds(found: list[dict[str, Any]]) -> list[tuple[str, str | None]]:
    return sorted((b["kind"], b["field"]) for b in found)


@REQ
def test_a_statement_that_agrees_has_no_breaks() -> None:
    trades = [record(1), record(2, "SELL", "4", "101.5", fees="2.35"), record(3, instrument=TCS)]
    result = compare(
        statement([row(r) for r in trades], held(trades), {"INR": "5000"}),
        Books(trades, held(trades), {"INR": D("5000.00")}),
    )
    assert result.breaks == []
    assert (result.compared, result.matched) == (["TRADES", "POSITIONS", "CASH"], 3)


@REQ
def test_each_kind_of_trade_break_is_named() -> None:
    trades = [record(n) for n in range(1, 7)]
    rows = [
        row(trades[0], quantity="11"),
        row(trades[1], price={"amount": "100.05", "currency": "INR"}),
        row(trades[2], side="SELL"),
        row(trades[3], fees={"amount": "1", "currency": "INR"}),
        row(trades[4], executed_at=(T0 + timedelta(minutes=50)).isoformat()),
        # trades[5] is missing from the statement
        row(record(9)),  # an execution the books do not have
        row(trades[0], quantity="11"),  # listed twice
    ]
    found = compare(statement(rows), Books(trades, {}, None)).breaks
    assert kinds(found) == [
        ("DUPLICATE_IN_STATEMENT", None),
        ("TRADE_DIFFERS", "executed_at"),
        ("TRADE_DIFFERS", "fees"),
        ("TRADE_DIFFERS", "price"),
        ("TRADE_DIFFERS", "quantity"),
        ("TRADE_DIFFERS", "side"),
        ("TRADE_NOT_IN_LEDGER", None),
        ("TRADE_NOT_IN_STATEMENT", None),
    ]
    by_kind = {(b["kind"], b["field"]): b for b in found}
    quantity = by_kind[("TRADE_DIFFERS", "quantity")]
    assert (quantity["ledger"], quantity["statement"], quantity["trade_id"]) == ("10", "11", trades[0].trade_id)  # fmt: skip
    assert by_kind[("TRADE_NOT_IN_STATEMENT", None)]["trade_id"] == trades[5].trade_id
    assert by_kind[("TRADE_NOT_IN_LEDGER", None)]["venue_execution_id"] == "X9"
    assert all(b["detail"] for b in found)


@REQ
def test_a_statement_without_fees_does_not_compare_fees() -> None:
    trade = record(1, fees="12.5")
    line = row(trade) | {"fees": None}
    assert compare(statement([line]), Books([trade], {}, None)).breaks == []


@REQ
def test_a_time_printed_in_whole_seconds_is_compared_to_the_second() -> None:
    """A fill carries a fraction of a second; a statement usually prints none."""
    trade = record(1).model_copy(
        update={"executed_at": T0 + timedelta(minutes=1, microseconds=437291)}
    )
    whole = (T0 + timedelta(minutes=1)).isoformat()
    assert (
        compare(statement([row(trade, executed_at=whole)]), Books([trade], {}, None)).breaks == []
    )
    # The next second is a different time, and so is a different fraction when one is given.
    for other in (timedelta(minutes=1, seconds=1), timedelta(minutes=1, microseconds=437292)):
        found = compare(
            statement([row(trade, executed_at=(T0 + other).isoformat())]),
            Books([trade], {}, None),
        ).breaks
        assert kinds(found) == [("TRADE_DIFFERS", "executed_at")]
    # The same holds for a trade paired without a venue ID.
    bare = record(2, execution=False).model_copy(
        update={"executed_at": T0 + timedelta(minutes=2, microseconds=5)}
    )
    line = row(bare, 2, executed_at=(T0 + timedelta(minutes=2)).isoformat())
    assert compare(statement([line]), Books([bare], {}, None)).matched == 1


@REQ
def test_a_trade_without_a_venue_id_is_paired_by_what_it_is() -> None:
    known, other = record(1, execution=False), record(2, execution=False)
    found = compare(
        statement([row(known, 1), row(other, 2, quantity="3")]), Books([known, other], {}, None)
    )
    # The first pairs; the second differs in quantity, so each side has one left over.
    assert found.matched == 1
    assert kinds(found.breaks) == [("TRADE_NOT_IN_LEDGER", None), ("TRADE_NOT_IN_STATEMENT", None)]


@REQ
def test_a_trade_with_a_venue_id_is_never_paired_with_another_id() -> None:
    trade = record(1)
    line = row(trade) | {"venue_execution_id": "X999"}
    found = compare(statement([line]), Books([trade], {}, None))
    assert kinds(found.breaks) == [("TRADE_NOT_IN_LEDGER", None), ("TRADE_NOT_IN_STATEMENT", None)]


@REQ
def test_positions_and_cash_differ_in_either_direction() -> None:
    books = Books([], {SIMBANK: D(10), TCS: D(-3)}, {"INR": D("100.50"), "USD": D(7)})
    found = compare(
        statement([], {SIMBANK: D(9), RELIANCE: D(1)}, {"INR": "100.5", "USDT": "2"}), books
    ).breaks
    seen = [
        (b["kind"], b["instrument_id"] or b["field"], b["ledger"], b["statement"]) for b in found
    ]
    holdings = [
        ("POSITION_DIFFERS", SIMBANK, "10", "9"),
        ("POSITION_DIFFERS", TCS, "-3", "0"),
        ("POSITION_DIFFERS", RELIANCE, "0", "1"),
    ]
    assert seen == [
        *sorted(holdings, key=lambda b: b[1]),
        ("CASH_DIFFERS", "USD", "7", "0"),
        ("CASH_DIFFERS", "USDT", "0", "2"),
    ]


@REQ
def test_sections_the_statement_lacks_are_not_called_compared() -> None:
    assert compare(statement([]), Books([], {SIMBANK: D(1)}, {"INR": D(1)})).compared == ["TRADES"]
    # Cash the ledger does not track cannot be compared either.
    assert compare(statement([], {}, {"INR": "5"}), Books([], {}, None)).compared == ["TRADES", "POSITIONS"]  # fmt: skip


SEEDS = ("drop", "add", "quantity", "price", "side", "fees", "time", "duplicate", "position", "cash")  # fmt: skip


@REQ
@settings(max_examples=150, deadline=None)
@example(count=1, seeds=[("duplicate", 0), ("add", 0), ("drop", 0), ("add", 0)])
@given(
    count=st.integers(1, 12),
    seeds=st.lists(st.tuples(st.sampled_from(SEEDS), st.integers(0, 11)), max_size=8),
)
def test_every_seeded_break_is_found_and_nothing_else(
    count: int, seeds: list[tuple[str, int]]
) -> None:
    trades = [
        record(n, "BUY" if n % 3 else "SELL", str(5 + n), str(D("100.25") + n), fees=str(n))
        for n in range(1, count + 1)
    ]
    rows: dict[str, dict[str, Any]] = {r.natural_key or "": row(r) for r in trades}
    positions = held(trades)
    cash = {"INR": "1000"}
    expected: set[tuple[str, str | None, str | None]] = set()
    dropped: set[str] = set()
    extra: list[dict[str, Any]] = []
    added = 0
    for seed, pick in seeds:
        target = trades[pick % count]
        key = target.natural_key or ""
        execution = key.split("|")[2]
        if seed == "add":
            # Numbered by how many were added, not by the length of ``extra``, which a
            # later drop shortens: two added trades must never share an execution.
            added += 1
            fresh = record(100 + added)
            extra.append(row(fresh))
            expected.add(("TRADE_NOT_IN_LEDGER", None, extra[-1]["venue_execution_id"]))
        elif seed == "position":
            positions[SIMBANK] = positions.get(SIMBANK, D(0)) + 1
            expected.add(("POSITION_DIFFERS", "quantity", None))
        elif seed == "cash":
            cash["INR"] = str(D(cash["INR"]) + D("0.01"))
            expected.add(("CASH_DIFFERS", "INR", None))
        elif key in dropped:
            continue
        elif seed == "drop":
            dropped.add(key)
            del rows[key]
            extra[:] = [line for line in extra if line["venue_execution_id"] != execution]
            expected -= {e for e in expected if e[2] == execution}
            expected.add(("TRADE_NOT_IN_STATEMENT", None, execution))
        elif seed == "duplicate":
            extra.append(dict(rows[key]))
            expected.add(("DUPLICATE_IN_STATEMENT", None, execution))
        elif seed == "quantity":
            rows[key]["quantity"] = str(D(rows[key]["quantity"]) + 1)
            expected.add(("TRADE_DIFFERS", "quantity", execution))
        elif seed == "price":
            amount = D(rows[key]["price"]["amount"]) + D("0.05")
            rows[key]["price"] = {"amount": str(amount), "currency": "INR"}
            expected.add(("TRADE_DIFFERS", "price", execution))
        elif seed == "side":
            rows[key]["side"] = "SELL" if target.side is models.Side.BUY else "BUY"
            expected.add(("TRADE_DIFFERS", "side", execution))
        elif seed == "fees":
            amount = D(rows[key]["fees"]["amount"]) + D("0.5")
            rows[key]["fees"] = {"amount": str(amount), "currency": "INR"}
            expected.add(("TRADE_DIFFERS", "fees", execution))
        elif seed == "time":
            rows[key]["executed_at"] = (target.executed_at + timedelta(seconds=1)).isoformat()
            expected.add(("TRADE_DIFFERS", "executed_at", execution))
    found = compare(
        statement([*rows.values(), *extra], positions, cash),
        Books(trades, held(trades), {"INR": D(1000)}),
    ).breaks
    assert {(b["kind"], b["field"], b["venue_execution_id"]) for b in found} == expected


# -- through the service ------------------------------------------------------------------


def fills(world: World) -> list[models.EventEnvelope]:
    events = [
        world.fill(SIMBANK, "BUY", "10", "100", fees={"brokerage": "5"}),
        world.fill(SIMBANK, "SELL", "4", "110", fees={"brokerage": "2", "taxes": "1.5"}),
        world.fill(TCS, "BUY", "3", "3500.25"),
    ]
    world.apply(*events)
    return events


def lines(events: list[models.EventEnvelope]) -> list[dict[str, Any]]:
    return [
        {
            "venue_execution_id": e.payload["venue_execution_id"],
            "instrument_id": e.payload["instrument_id"], "side": e.payload["side"],
            "quantity": e.payload["quantity"], "price": e.payload["price"],
            "fees": {"amount": e.payload["fees"]["total"], "currency": "INR"},
            "executed_at": e.payload["executed_at"],
        }
        for e in events
    ]  # fmt: skip


def body(world: World, events: list[models.EventEnvelope], **changes: Any) -> dict[str, Any]:
    """The statement that agrees with the books as they stand."""
    world.clock.now = END
    return {
        "venue": "PAPER", "origin": "SIMULATED", "period_start": T0.isoformat(),
        "period_end": END.isoformat(), "trades": lines(events),
        "positions": [
            {"instrument_id": p["instrument_id"], "quantity": p["quantity"]}
            for p in world.positions()
        ],
        "cash": world.portfolio()["cash"],
    } | changes  # fmt: skip


def submit(world: World, statement_body: dict[str, Any], **kwargs: Any) -> Any:
    return world.client.post(
        PATH, json=statement_body, headers=kwargs.pop("headers", None) or world.user() | world.key()
    )


@REQ
def test_the_books_reconcile_with_their_own_statement(world: World) -> None:
    open_account(world, cash="100000")
    events = fills(world)
    response = submit(world, body(world, events))
    assert response.status_code == 201, response.text
    result = response.json()
    assert (result["status"], result["breaks"]) == ("RECONCILED", [])
    assert result["compared"] == ["TRADES", "POSITIONS", "CASH"]
    assert (result["statement_trades"], result["ledger_trades"], result["matched_trades"]) == (3, 3, 3)  # fmt: skip
    assert result["simulated"] is True and len(result["statement_sha256"]) == 64
    again = world.get(f"{PATH}/{result['statement_reconciliation_id']}")
    assert again == result
    assert world.get(PATH)["items"] == [result]


@REQ
def test_seeded_breaks_are_all_reported_and_the_books_do_not_change(world: World) -> None:
    open_account(world, cash="100000")
    events = fills(world)
    agreed = body(world, events)
    before = (world.entries(), world.positions(), world.portfolio()["cash"])
    rows = lines(events)
    rows[0]["quantity"] = "12"
    outside = {
        "venue_execution_id": "EXT-1", "instrument_id": RELIANCE, "side": "BUY", "quantity": "1",
        "price": {"amount": "2500", "currency": "INR"}, "fees": None,
        "executed_at": (T0 + timedelta(minutes=30)).isoformat(),
    }  # fmt: skip
    seeded = agreed | {
        "trades": [rows[0], rows[2], outside],  # rows[1] is left out
        "positions": [*agreed["positions"], {"instrument_id": RELIANCE, "quantity": "1"}],
        "cash": [{"amount": "1", "currency": "INR"}],
    }
    result = submit(world, seeded).json()
    assert result["status"] == "EXCEPTION"
    assert kinds(result["breaks"]) == [
        ("CASH_DIFFERS", "INR"),
        ("POSITION_DIFFERS", "quantity"),
        ("TRADE_DIFFERS", "quantity"),
        ("TRADE_NOT_IN_LEDGER", None),
        ("TRADE_NOT_IN_STATEMENT", None),
    ]
    assert (result["statement_trades"], result["ledger_trades"], result["matched_trades"]) == (3, 3, 2)  # fmt: skip
    # Nothing was adjusted to make the two agree.
    assert (world.entries(), world.positions(), world.portfolio()["cash"]) == before


@REQ
def test_positions_and_cash_are_taken_at_the_end_of_the_period(world: World) -> None:
    open_account(world, cash="100000")
    events = fills(world)
    agreed = body(world, events)
    # A trade after the period changes the books today but not the comparison.
    world.clock.now = END + timedelta(hours=1)
    world.apply(world.fill(SIMBANK, "BUY", "50", "100", at=END + timedelta(minutes=10)))
    assert submit(world, agreed).json()["status"] == "RECONCILED"
    # A period that starts after the first trade does not expect it in the statement.
    later = agreed | {
        "period_start": (T0 + timedelta(minutes=1, seconds=30)).isoformat(),
        "trades": lines(events)[1:],
    }
    result = submit(world, later).json()
    assert (result["status"], result["ledger_trades"]) == ("RECONCILED", 2)


@REQ
def test_an_imported_account_compares_trades_and_holdings_but_not_cash(world: World) -> None:
    first = world.imported(RELIANCE, "BUY", "10", "2500")
    world.apply(first)
    world.clock.now = END
    trade = first.payload
    statement_body = {
        "venue": "ZERODHA", "origin": "USER_PROVIDED", "period_start": T0.isoformat(),
        "period_end": END.isoformat(),
        "trades": [
            {
                "venue_execution_id": trade["broker_trade_id"], "instrument_id": RELIANCE,
                "side": "BUY", "quantity": "10", "price": trade["price"],
                "executed_at": trade["executed_at"],
            }
        ],
        "positions": [{"instrument_id": RELIANCE, "quantity": "10"}],
        "cash": [{"amount": "42", "currency": "INR"}],
    }  # fmt: skip
    result = submit(world, statement_body).json()
    assert (result["status"], result["compared"]) == ("RECONCILED", ["TRADES", "POSITIONS"])
    assert (result["simulated"], result["origin"]) == (False, "USER_PROVIDED")


@REQ
def test_the_same_request_gives_the_same_finding_and_a_changed_one_is_refused(world: World) -> None:
    open_account(world, cash="100000")
    statement_body = body(world, fills(world))
    headers = world.user() | world.key()
    first = submit(world, statement_body, headers=headers).json()
    assert submit(world, statement_body, headers=headers).json() == first
    assert len(world.get(PATH)["items"]) == 1
    changed = statement_body | {"cash": None}
    assert submit(world, changed, headers=headers).status_code == 409


@REQ
def test_a_statement_is_refused_when_it_cannot_be_compared(world: World) -> None:
    open_account(world, cash="100000")
    good = body(world, fills(world))
    future = good | {"period_end": (END + timedelta(days=1)).isoformat()}
    assert submit(world, future).status_code == 422
    backwards = good | {"period_start": END.isoformat(), "period_end": T0.isoformat()}
    assert submit(world, backwards).status_code == 422
    assert submit(world, good | {"tenant_id": TENANT_B}).status_code == 422
    assert submit(world, good | {"origin": "BROKER_VERIFIED"}).status_code == 422
    assert world.get(PATH)["items"] == []


@REQ
def test_an_account_the_ledger_has_never_seen_has_no_books_to_compare(world: World) -> None:
    world.clock.now = END
    empty = {
        "venue": "PAPER", "origin": "SIMULATED", "period_start": T0.isoformat(),
        "period_end": END.isoformat(), "trades": [],
    }  # fmt: skip
    assert submit(world, empty).status_code == 404
    by_service = world.service_caller("ingress") | world.key()
    assert submit(world, empty, headers=by_service).status_code == 404


@REQ
def test_only_those_with_the_account_may_hand_in_or_read_a_statement(world: World) -> None:
    open_account(world, cash="100000")
    statement_body = body(world, fills(world))
    result = submit(world, statement_body).json()
    one = f"{PATH}/{result['statement_reconciliation_id']}"

    without = world.user(accounts=(OTHER_ACCOUNT,))
    assert submit(world, statement_body, headers=without | world.key()).status_code == 404
    assert world.client.get(PATH, headers=without).status_code == 404
    assert world.client.get(one, headers=without).status_code == 404
    # Another workspace sees nothing of it, even with the account's ID.
    stranger = world.user(tenant=TENANT_B)
    assert world.client.get(PATH, headers=stranger).json()["items"] == []
    assert world.client.get(one, headers=stranger).status_code == 404
    # Under another account's path the finding does not exist.
    both = world.user(accounts=(ACCOUNT, OTHER_ACCOUNT))
    elsewhere = one.replace(ACCOUNT, OTHER_ACCOUNT)
    assert world.client.get(elsewhere, headers=both).status_code == 404

    # The import service and the order manager may hand one in; the risk service may not.
    for name, status in (("ingress", 201), ("oms", 201), ("risk", 403), ("control", 403)):
        response = submit(world, statement_body, headers=world.service_caller(name) | world.key())
        assert response.status_code == status, name
    assert world.client.get(PATH, headers=world.service_caller("risk")).status_code == 200


@REQ
def test_findings_are_listed_newest_first_in_pages(world: World) -> None:
    open_account(world, cash="100000")
    statement_body = body(world, fills(world))
    made = [submit(world, statement_body).json()["statement_reconciliation_id"] for _ in range(3)]
    first = world.get(PATH, params={"limit": 2})
    assert [r["statement_reconciliation_id"] for r in first["items"]] == made[:0:-1]
    rest = world.get(PATH, params={"limit": 2, "cursor": first["next_cursor"]})
    assert [r["statement_reconciliation_id"] for r in rest["items"]] == made[:1]
    assert rest.get("next_cursor") is None
