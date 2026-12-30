"""AT-17, abuse and failure: after a crash, do the records of all services still agree?"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from typing import Any

import psycopg
import pytest
from aadhi_sdk import testing

SERVER = Path(__file__).resolve().parents[3] / "platform/server"
QUERY = (SERVER / "books.sql").read_text()

FILL = "UPDATE oms.fills SET quantity = quantity / 2"
BREAKS = {
    "an order counts exactly its own fills": [FILL],
    "every fill is in the ledger with its quantity and price": [
        FILL, "UPDATE oms.fills SET price = price + 1", "DELETE FROM ledger.trades"
    ],
    "every fill in the ledger is a fill of an order": ["DELETE FROM oms.fills"],
    "every trade is booked": ["DELETE FROM ledger.trade_bookings"],
    "every booking adds up to nothing in each currency": [
        "UPDATE ledger.ledger_entries SET amount = amount + 1 WHERE direction = 'DEBIT'"
    ],
    "risk and the ledger hold the same quantity of everything": [
        "DELETE FROM risk.positions", "DELETE FROM ledger.positions",
        "UPDATE risk.positions SET quantity = quantity * 2",
    ],
    "risk holds nothing back for an order that has ended": [
        "UPDATE risk.reservations SET status = 'WORKING'"
    ],
    "no order is stuck on its way or has an unknown outcome": [
        "UPDATE oms.orders SET state = 'UNKNOWN'"
    ],
    "risk approved exactly the order that was released": [
        "UPDATE oms.orders SET intent_hash = repeat('0', 64)",
        "UPDATE risk.risk_decisions SET outcome = 'REJECTED'",
    ],
    "every approval of risk is in the Passport": [
        "DELETE FROM passport.passport_events WHERE event_type = 'RISK_DECIDED'"
    ],
    "every Passport event follows the one before it": [
        "DELETE FROM passport.passport_events WHERE sequence = 1",
        "UPDATE passport.passport_events SET previous_hash = repeat('0', 64) WHERE sequence = 2",
    ],
    "the last event of every decision is the one on record": [
        "DELETE FROM passport.passport_events e USING passport.decision_heads h "
        "WHERE h.decision_id = e.decision_id AND e.sequence = h.next_sequence - 1"
    ],
    "nothing that one service must tell another is waiting": [
        "UPDATE oms.outbox SET published_at = NULL WHERE outbox_id = "
        "(SELECT max(outbox_id) FROM oms.outbox WHERE topic = 'trade.fill/v1')",
        "UPDATE oms.follow_ups SET done_at = NULL",
    ],
    "the ledger could use every event it was given": ["UPDATE ledger.inbox SET status = 'PARKED'"],
    "no account has an open difference": [
        "INSERT INTO ledger.reconciliation_cases (tenant_id, case_id, account_id, status, "
        "opened_at, record) VALUES ('t', 'c', 'a', 'OPEN', now(), '{}')"
    ],
}  # fmt: skip
"""For each rule, what a record that was lost or damaged would look like."""

SAME = "risk and the ledger hold the same quantity of everything"
RISK_CLOSED = "UPDATE risk.positions SET quantity = 0, expiry = now() - interval '1 hour'"
SPLIT = (
    "INSERT INTO risk.share_changes (tenant_id, corporate_action_id, instrument_id, effective_at, "
    "numerator, denominator, received_at, updated_at) SELECT tenant_id, 'ca', instrument_id, "
    "updated_at + {}, 2, 1, now(), updated_at - interval '1 day' FROM risk.positions"
)


def _ledger(**fields: str) -> str:
    """The ledger's record of the position with other fields."""
    built = ", ".join(f"'{name}', {value}" for name, value in fields.items())
    return f"UPDATE ledger.positions SET record = record || jsonb_build_object({built})"


ENDED = "now() - interval '1 hour'"
FINAL = "jsonb_build_object('price', '1')"
WAITING = [
    # Risk closed an ended contract by itself, and nobody has read the account since.
    ([RISK_CLOSED, _ledger(expiry=ENDED)], False),
    # The ledger did book the end, and risk did not close: that is a fault.
    ([_ledger(expiry=ENDED, final_settlement=FINAL, quantity="'0'")], True),
    # Not ended yet: neither may have closed it.
    ([RISK_CLOSED, _ledger(expiry="now() + interval '1 day'")], True),
    # A split that the ledger, or risk, applies when it next looks at the account.
    (["UPDATE risk.positions SET quantity = quantity * 2", _ledger(next_action_at=ENDED)], False),
    ([_ledger(quantity="'7'"), SPLIT.format("interval '1 millisecond'")], False),
    # Risk was there after the split, so the difference is not from it.
    ([_ledger(quantity="'7'"), SPLIT.format("interval '-1 hour'")], True),
]
"""What was done to a position, and whether the two records then break the rule."""


@pytest.fixture(scope="module")
def platform_database() -> testing.TestDatabase:
    """A database of its own: the check is about everything that is in it."""
    from tests.acceptance._platform import migrated

    return asyncio.run(migrated(testing.postgres().create_database()))


def _broken(conn: psycopg.Connection[Any]) -> dict[str, int]:
    # The services of a test run ahead of the database's clock: here nothing is too young.
    conn.execute("SET LOCAL aadhi.settle = '-1 day'")
    return {rule: count for count, rule in conn.execute(QUERY).fetchall() if count}  # type: ignore[call-overload]


@pytest.mark.at("AT-17")
@pytest.mark.req("V3-10.06")
@pytest.mark.scenario("AT-17.23")
async def test_after_a_crash_the_records_of_all_services_agree(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An order fills, one rests, one is refused by risk, and the order manager dies after the
    venue took a fourth. Once it is back and the events are delivered, all records agree.
    Then each of them is damaged in turn, and the check names the rule that is broken."""
    ws, take = organisation, platform.venue.submit
    bought = await platform.call("submitOrder", ws.manager, json=await ws.order())
    assert bought["state"] == "FILLED"
    await ws.resting_order()
    refused = await platform.ask("submitOrder", ws.manager, json=await ws.order(quantity="1000"))
    assert "RISK_REJECTED" in refused.text

    async def dies(order: Any) -> None:
        await take(order)
        raise asyncio.CancelledError

    monkeypatch.setattr(platform.venue, "submit", dies)
    with pytest.raises(asyncio.CancelledError):
        await platform.ask("submitOrder", ws.manager, json=await ws.order())
    monkeypatch.setattr(platform.venue, "submit", take)
    with psycopg.connect(platform.database.admin_dsn) as conn:
        assert "no order is stuck on its way or has an unknown outcome" in _broken(conn)

    await platform.restart_oms()
    await platform.deliver()
    platform.advance(seconds=5)
    await platform.deliver()
    with psycopg.connect(platform.database.admin_dsn) as conn:
        assert _broken(conn) == {}
        conn.rollback()
        rules = [rule for _, rule in _all(conn)]
        assert rules == list(BREAKS), "each rule is broken below"
        for rule, damages in BREAKS.items():
            for damage in damages:
                conn.rollback()
                conn.execute("SET LOCAL session_replication_role = replica")  # no trigger helps
                assert conn.execute(damage).rowcount > 0, damage
                assert rule in _broken(conn), damage
        for steps, fault in WAITING:
            conn.rollback()
            for step in steps:
                assert conn.execute(step).rowcount > 0, step  # type: ignore[call-overload]
            assert (SAME in _broken(conn)) is fault, steps
        conn.rollback()

    # The command itself, as the operator runs it: counts and rules, and nobody's record.
    done = _run(platform.database.admin_dsn)
    assert done.returncode == 0 and done.stdout.count("ok  ") == len(BREAKS), done.stdout
    platform.sql("UPDATE oms.orders SET filled_quantity = 0 WHERE state = 'FILLED'")
    done = _run(platform.database.admin_dsn)
    assert done.returncode == 1 and "BROKEN  an order counts exactly its own fills" in done.stdout
    assert not any(i in done.stdout for i in (ws.tenant_id, ws.account, bought["order_id"]))
    assert _run(platform.database.admin_dsn, "1; DROP TABLE x").returncode == 1


def _all(conn: psycopg.Connection[Any]) -> list[tuple[int, str]]:
    conn.execute("SET LOCAL aadhi.settle = '-1 day'")
    return conn.execute(QUERY).fetchall()  # type: ignore[call-overload,no-any-return]


def _run(dsn: str, *minutes: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SERVER / "books.sh"), *(minutes or ["0"])],
        env={"PATH": f"{testing._binary_dir()}:/usr/bin:/bin", "AADHI_BACKUP_SOURCE_DSN": dsn},
        capture_output=True, text=True, timeout=60,
    )  # fmt: skip
