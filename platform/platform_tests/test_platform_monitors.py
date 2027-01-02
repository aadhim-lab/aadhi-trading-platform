"""The monitors, run for real against a database with every service's tables in it."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_risk.engine import ENDED_ONLY_REDUCES
from aadhi_sdk import db, testing

from .conftest import PLATFORM, REPO, tool

pytestmark = [pytest.mark.req("V3-17.01"), pytest.mark.at("AT-10")]

SCRIPT = PLATFORM / "monitoring" / "write-monitors.sh"
SQL = PLATFORM / "monitoring" / "monitors.sql"
LAG = 'aadhi_event_oldest_waiting_seconds{service="%s"}'
REACH = 'aadhi_role_reaches_too_far{service="%s"}'

Count = Callable[[], dict[str, float]]


@pytest.fixture(scope="module")
def database() -> testing.TestDatabase:
    tool("psql")
    made = testing.postgres().create_database()
    for folder in sorted((REPO / "services").glob("*/migrations")):
        service = folder.parent.name
        asyncio.run(db.migrate(made.service_dsn(service), service=service, directory=folder))
    return made


@pytest.fixture
def admin(database: testing.TestDatabase) -> Iterator[psycopg.Connection[Any]]:
    with psycopg.connect(database.admin_dsn, autocommit=True) as conn:
        yield conn
        # The Passport's table refuses this, and its one row disturbs no other test. The bots'
        # track record refuses it too, and only the owner of a test database can pass that.
        conn.execute("SET session_replication_role = replica")
        conn.execute(
            """TRUNCATE oms.orders, risk.risk_decisions, risk.mandates, risk.outbox, risk.audit_outbox,
                        oms.bots, research.cost_observations, research.guided_starts CASCADE"""
        )


def run(database: testing.TestDatabase, state: Path) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ["PATH"],
        "AADHI_STATE": str(state),
        "AADHI_BACKUP_SOURCE_DSN": database.admin_dsn,
    }
    return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True)


@pytest.fixture
def count(database: testing.TestDatabase, tmp_path: Path) -> Count:
    def _count() -> dict[str, float]:
        done = run(database, tmp_path)
        assert done.returncode == 0, done.stderr
        lines = (tmp_path / "metrics" / "monitors.prom").read_text().splitlines()
        for line in lines:  # what the monitoring can read, and nothing else
            assert re.fullmatch(r'aadhi_[a-z_]+(\{([a-z_]+="[A-Za-z0-9_-]*",?)+\})? [0-9.]+', line), line  # fmt: skip
        return {name: float(value) for name, value in (line.rsplit(" ", 1) for line in lines)}

    return _count


def approve(
    conn: psycopg.Connection[Any], name: str, signature: str | None, mandate: str, seen: str | None = None
) -> None:  # fmt: skip
    conn.execute(
        """INSERT INTO risk.risk_decisions
             (tenant_id, risk_decision_id, account_id, intent_id, client_order_id, intent_hash,
              outcome, decided_at, decision, intent)
           VALUES ('t1', %(n)s, 'a1', %(n)s, %(n)s, 'h', 'APPROVED', now(),
                   jsonb_build_object('passport_event_hash', %(s)s::text, 'mandate_id', %(m)s::text,
                     'checks', jsonb_build_array(jsonb_build_object(
                       'check', 'mandate_not_expired', 'passed', true, 'observed', %(o)s::text))),
                   '{}')""",
        {"n": name, "s": signature, "m": mandate, "o": seen},
    )


def allow(conn: psycopg.Connection[Any], name: str, ends_in: str, revoked: bool = False) -> None:
    conn.execute(
        """INSERT INTO risk.mandates
             (tenant_id, mandate_id, account_id, status, terms, terms_hash, currency, max_capital,
              max_loss, expires_at, proposed_by, created_at, revoked_at)
           VALUES ('t1', %s, 'a1', %s, '{}', 'h', 'INR', 1, 1, now() + %s::interval, 'u1', now(),
                   CASE WHEN %s THEN now() - interval '1 minute' END)""",
        [name, "REVOKED" if revoked else "APPROVED", ends_in, revoked],
    )


def test_a_new_platform_is_quiet(count: Count) -> None:
    metrics = count()
    services = {p.parent.name for p in (REPO / "services").glob("*/migrations")}
    assert {REACH % s for s in services} <= metrics.keys()
    assert metrics.pop("aadhi_monitors_last_success_timestamp_seconds") > 1_700_000_000
    assert set(metrics.values()) == {0}


def test_an_approval_without_its_signature_is_found(
    admin: psycopg.Connection[Any], count: Count
) -> None:
    signed = "ab" * 32
    admin.execute(
        """INSERT INTO passport.passport_events
             (tenant_id, decision_id, sequence, event_type, event_time, knowledge_time, event_hash,
              signing_key_id, event)
           VALUES ('t1', 'd1', 0, 'DECISION_MADE', now(), now(), %s, 'k1', '{}')""",
        [signed],
    )
    approve(admin, "signed", signed, "none")
    assert count()["aadhi_passport_unsigned_approvals"] == 0
    approve(admin, "no-hash", None, "none")
    approve(admin, "unknown-hash", "cd" * 32, "none")
    assert count()["aadhi_passport_unsigned_approvals"] == 2


@pytest.mark.req("V3-06.13")
def test_an_email_that_does_not_leave_is_late(admin: psycopg.Connection[Any], count: Count) -> None:
    admin.execute(
        """INSERT INTO control.tenants (tenant_id, name, kind) VALUES ('t9', 'T', 'INDIVIDUAL');
           INSERT INTO control.users (user_id, email, display_name, password_hash)
           VALUES ('u9', 'u9@example.com', 'U', 'x')"""
    )
    try:
        for name, minutes, tries, sent in (
            ("sent", 90, 1, True), ("untried", 80, 0, False), ("old", 60 * 13, 2, False),
        ):  # fmt: skip
            admin.execute(
                """INSERT INTO control.emails
                     (email_id, tenant_id, user_id, kind, subject, created_at, tries, sent_at)
                   VALUES (%s, 't9', 'u9', 'ALERTS', 's', now() - make_interval(mins => %s), %s,
                           CASE WHEN %s THEN now() END)""",
                [name, minutes, tries, sent],
            )
        assert count()["aadhi_email_oldest_waiting_seconds"] == 0
        admin.execute("UPDATE control.emails SET tries = 1 WHERE email_id = 'untried'")
        assert 4790 < count()["aadhi_email_oldest_waiting_seconds"] < 4900
    finally:
        admin.execute(
            "DELETE FROM control.emails; DELETE FROM control.users WHERE user_id = 'u9'; "
            "DELETE FROM control.tenants WHERE tenant_id = 't9'"
        )


def test_an_event_nobody_took_is_late_and_one_without_a_reader_is_not(
    admin: psycopg.Connection[Any], count: Count
) -> None:
    def queue(topic: str, minutes: int, taken: bool = False) -> None:
        admin.execute(
            """INSERT INTO risk.outbox (event_id, tenant_id, topic, envelope, published_at)
               VALUES (gen_random_uuid()::text, 't1', %(t)s,
                       jsonb_build_object('event_type', %(t)s::text, 'ingest_time',
                                          now() - make_interval(mins => %(m)s)),
                       CASE WHEN %(p)s THEN now() END)""",
            {"t": topic, "m": minutes, "p": taken},
        )

    queue("nobody.listens/v1", 90)
    queue("risk.decision/v1", 60, taken=True)
    assert count()[LAG % "risk"] == 0
    queue("risk.decision/v1", 10)
    queue("risk.decision/v1", 1)
    assert 595 <= count()[LAG % "risk"] <= 660
    admin.execute(
        """INSERT INTO risk.audit_outbox (tenant_id, draft, created_at)
           VALUES ('t1', '{}', now() - interval '5 minutes')"""
    )
    metrics = count()
    assert 295 <= metrics[LAG % "risk_audit"] <= 360
    assert metrics[LAG % "oms"] == 0


def test_every_service_that_sends_events_is_watched(admin: psycopg.Connection[Any]) -> None:
    rows = admin.execute(
        "SELECT schemaname || '.' || tablename FROM pg_tables WHERE tablename LIKE '%outbox'"
    ).fetchall()
    assert rows
    for (table,) in rows:
        assert f"FROM {table} WHERE" in SQL.read_text(), table


def test_replay_reaching_orders_is_found(admin: psycopg.Connection[Any], count: Count) -> None:
    admin.execute("GRANT USAGE ON SCHEMA oms TO svc_replay")
    try:
        metrics = count()
    finally:
        admin.execute("REVOKE USAGE ON SCHEMA oms FROM svc_replay")
    assert metrics[REACH % "replay"] == 1
    assert metrics[REACH % "oms"] == 0


def test_a_tenant_table_without_row_level_security_is_found(
    admin: psycopg.Connection[Any], count: Count
) -> None:
    admin.execute("CREATE TABLE ledger.forgotten (tenant_id text NOT NULL)")
    try:
        assert count()["aadhi_tenant_tables_unprotected"] == 1
    finally:
        admin.execute("DROP TABLE ledger.forgotten")


def test_costs_far_from_the_model_show_once_there_are_enough_trades(
    admin: psycopg.Connection[Any], count: Count
) -> None:
    def trade(first: int, last: int, actual: str, superseded: bool = False) -> None:
        admin.execute(
            """INSERT INTO research.cost_observations
                 (tenant_id, tca_id, superseded, venue_id, asset_class, currency, side, turnover,
                  executed_at, expected_explicit, actual_explicit, expected_slippage,
                  actual_slippage, executed_quantity, simulated)
               SELECT 't1', 'tca' || n, %s, 'XNSE', 'EQUITY', 'INR', 'BUY', 1000, now(), 1, 1, 1,
                      %s::numeric, 1, true
               FROM generate_series(%s::int, %s::int) n""",
            [superseded, actual, first, last],
        )

    ratio = 'aadhi_cost_actual_to_expected_ratio{venue="XNSE",asset_class="EQUITY",currency="INR"}'
    trade(1, 49, "3")
    trade(100, 200, "50", superseded=True)
    assert ratio not in count()
    trade(50, 50, "3")
    assert count()[ratio] == 2


def test_permissions_that_ended_are_found(admin: psycopg.Connection[Any], count: Count) -> None:
    allow(admin, "good", "30 days")
    allow(admin, "ending", "2 days")
    allow(admin, "expired", "-1 minute")
    allow(admin, "revoked", "30 days", revoked=True)
    for n, (mandate, state) in enumerate(
        [("good", "RUNNING"), ("ending", "RUNNING"), ("revoked", "RUNNING"), ("expired", "STOPPED")]
    ):
        admin.execute(
            """INSERT INTO oms.bots
                 (tenant_id, bot_id, account_id, name, kind, strategy_id, strategy_version_id, spec,
                  spec_hash, mandate_id, instrument_ids, schedule, parameters, currency, capital,
                  state, book, idempotency_key, request_hash, created_by, created_at, updated_at)
               VALUES ('t1', %(b)s, 'a1', 'b', 'k', 's', 'v', '{}', 'h', %(m)s, '[]', '{}', '{}',
                       'INR', 1, %(s)s, '{}', %(b)s, 'h', 'u1', now(), now())""",
            {"b": f"b{n}", "m": mandate, "s": state},
        )
    approve(admin, "o1", None, "good")
    approve(admin, "o2", None, "ending")
    metrics = count()
    assert metrics["aadhi_running_bots_permission_ending"] == 2
    assert metrics["aadhi_approvals_on_ended_permission"] == 0
    approve(admin, "o3", None, "expired")
    approve(admin, "o4", None, "revoked")
    assert count()["aadhi_approvals_on_ended_permission"] == 2
    # What only reduces a position may go after the end date, and not after a withdrawal.
    approve(admin, "o5", None, "expired", seen=ENDED_ONLY_REDUCES)
    assert count()["aadhi_approvals_on_ended_permission"] == 2
    approve(admin, "o6", None, "revoked", seen=ENDED_ONLY_REDUCES)
    assert count()["aadhi_approvals_on_ended_permission"] == 3


def test_a_connector_or_legal_rule_that_ends_soon_is_counted(
    admin: psycopg.Connection[Any], count: Count
) -> None:
    connector, rule = ("CONNECTOR", "SIM"), ("LEGAL_RULE", "EQUITY:GENERATED")

    def record(
        version: int, ends: str | None, *, suspended: bool = False, of: tuple[str, str] = connector
    ) -> float:
        admin.execute(
            """INSERT INTO risk.permits (permit_id, kind, subject, version, suspended, valid_until,
                                         reason, decided_by, decided_at)
               VALUES (%(k)s || %(v)s, %(k)s, %(n)s, %(v)s, %(s)s, now() + %(e)s::interval,
                       'test', 'monitor test', now())""",
            {"k": of[0], "n": of[1], "v": version, "s": suspended, "e": ends},
        )
        return count()["aadhi_permits_ending"]

    try:
        assert count()["aadhi_permits_ending"] == 0, "nothing has an end date yet"
        assert record(2, "15 days") == 0
        assert record(3, "13 days") == 1
        assert record(2, "13 days", of=rule) == 2, "each has its own newest record"
        assert record(4, "-1 minute") == 2, "ended, and nobody has decided what next"
        assert record(5, "-1 minute", suspended=True) == 1
        assert record(6, None) == 1
        assert record(3, None, of=rule) == 0
    finally:
        admin.execute("DELETE FROM risk.permits WHERE decided_by = 'monitor test'")


def test_a_daily_test_of_an_autopilot_that_is_missed_or_fails_is_found(
    admin: psycopg.Connection[Any], count: Count
) -> None:
    now = datetime.now(UTC)

    def plan(
        name: str, due_in: float | None, checked: float | None, tried: float | None,
        chosen: str | None = None, *, practice: bool = False,
    ) -> dict[str, float]:  # fmt: skip
        """One guided start, with its times in hours from now."""

        def at(hours: float | None) -> str | None:
            return (now + timedelta(hours=hours)).isoformat() if hours is not None else None

        pilot = {
            "last_checked_at": at(checked), "last_tried_at": at(tried), "turned_on_at": at(-49),
            "selected_candidate_id": chosen, "practice": practice,
        }  # fmt: skip
        assert pilot.keys() <= models.GuidedAutopilot.model_fields.keys()
        assert {"finished_at", "autopilot"} <= models.GuidedStartPlan.model_fields.keys()
        admin.execute(
            """INSERT INTO research.guided_starts
                 (tenant_id, guided_start_id, created_by, status, record, autopilot_due_at)
               VALUES ('t1', %s, 'u1', 'DONE', %s, %s)""",
            [name, json.dumps({"finished_at": at(-50), "autopilot": pilot}), at(due_in)],
        )
        return {
            key.removeprefix("aadhi_autopilot"): value
            for key, value in count().items() if key.startswith("aadhi_autopilot")
        }  # fmt: skip

    last = "_last_test_timestamp_seconds"
    off = plan("off", None, None, None)
    assert last not in off and set(off.values()) == {0}, "one that is off is not looked at"

    fine = plan("fine", 23, -1, -1, "c1")
    assert (fine["s_on"], fine["_tests_missed"], fine["_tests_failed"]) == (1, 0, 0)
    assert fine[last] == pytest.approx((now - timedelta(hours=1)).timestamp(), abs=1)

    # A test in which nothing passed was made all the same, and one under way is not missed.
    none = plan("nothing-passes", 23, -2, -2)
    assert (none["_tests_missed"], none["_tests_failed"]) == (0, 0)
    assert plan("under-way", -0.5, -24.5, -24.5, "c1", practice=True)["_tests_missed"] == 0

    failed = plan("failed", 5, -25, -1, "c1")
    assert (failed["_tests_missed"], failed["_tests_failed"]) == (0, 1)
    assert plan("never-completed", 5, None, -1)["_tests_failed"] == 2

    missed = plan("missed", -2, None, None)
    assert (missed["_tests_missed"], missed["_tests_failed"]) == (1, 2)
    assert missed[last] == pytest.approx((now - timedelta(hours=50)).timestamp(), abs=1)
    assert [missed[f'_choices{{choice="{c}"}}'] for c in ("passed", "practice", "none")] == [
        2,
        1,
        3,
    ]
    assert missed["s_on"] == 6


@pytest.mark.req("V3-17.04")
def test_an_order_refused_because_a_service_did_not_answer_counts_against_trading(
    admin: psycopg.Connection[Any], count: Count
) -> None:
    def order(name: str, state: str, reasons: str, risk: str | None, days_ago: int = 0) -> None:
        admin.execute(
            """INSERT INTO oms.orders
                 (tenant_id, order_id, account_id, client_order_id, request_hash, state, intent,
                  intent_hash, decision_id, risk_decision_id, reason_codes, quantity, venue,
                  created_at, updated_at)
               VALUES ('t1', %(n)s, 'a1', %(n)s, 'h', %(s)s, '{}', 'h', 'd', %(r)s, %(c)s::jsonb, 1,
                       'PAPER', now() - make_interval(days => %(d)s), now())""",
            {"n": name, "s": state, "c": reasons, "r": risk, "d": days_ago},
        )

    def refusal(name: str, checks: str) -> None:
        admin.execute(
            """INSERT INTO risk.risk_decisions
                 (tenant_id, risk_decision_id, account_id, intent_id, client_order_id, intent_hash,
                  outcome, decided_at, decision, intent)
               VALUES ('t1', %(n)s, 'a1', %(n)s, %(n)s, 'h', 'REJECTED', now(),
                       jsonb_build_object('checks', %(c)s::jsonb), '{}')""",
            {"n": name, "c": checks},
        )

    silent = '["INCOMPLETE_EVIDENCE"]'
    order("filled", "FILLED", '["OK"]', "r0")
    order("over-the-limit", "RISK_REJECTED", '["RISK_LIMIT"]', "r1")
    refusal("no-policy", '[{"check": "risk_policy", "passed": false}]')
    order("the-person-set-no-limits", "RISK_REJECTED", silent, "no-policy")
    refusal("suspended", '[{"check": "instrument_active", "passed": false}]')
    order("the-instrument-is-suspended", "RISK_REJECTED", '["INELIGIBLE"]', "suspended")
    order("long-ago", "RISK_REJECTED", silent, None, days_ago=31)
    metrics = count()
    assert metrics["aadhi_orders_asked"] == 4
    assert metrics["aadhi_orders_unanswered"] == 0

    order("risk-did-not-answer", "RISK_REJECTED", silent, None)
    order("no-record", "REJECTED", silent, None)
    order("risk-did-not-confirm", "REJECTED", silent, "r2")
    refusal("unsigned", '[{"check": "decision_recorded", "passed": false}]')
    order("could-not-be-signed", "RISK_REJECTED", silent, "unsigned")
    refusal("no-instrument", '[{"check": "instrument_active", "passed": false}]')
    order("data-did-not-answer", "RISK_REJECTED", silent, "no-instrument")
    refusal("no-account", '[{"check": "account_state", "passed": false}]')
    order("ledger-did-not-answer", "RISK_REJECTED", '["INCOMPLETE_EVIDENCE", "RISK_LIMIT"]', "no-account")  # fmt: skip
    metrics = count()
    assert metrics["aadhi_orders_asked"] == 10
    assert metrics["aadhi_orders_unanswered"] == 6


def test_a_failed_count_leaves_the_old_time_for_the_alarm(
    database: testing.TestDatabase, tmp_path: Path
) -> None:
    assert run(database, tmp_path).returncode == 0
    written = tmp_path / "metrics" / "monitors.prom"
    before = written.read_text()
    broken = testing.TestDatabase(database.host, database.port, "not_there", database.admin_user)
    assert run(broken, tmp_path).returncode != 0
    assert written.read_text() == before
    assert [p.name for p in written.parent.iterdir()] == ["monitors.prom"]
