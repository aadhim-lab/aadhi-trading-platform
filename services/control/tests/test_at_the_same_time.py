"""Different changes to one workspace at the same moment."""

from __future__ import annotations

import threading
import time
from typing import Any

import psycopg
import pytest

from .conftest import World, key

pytestmark = pytest.mark.req("V3-15.02")


@pytest.mark.parametrize("change", ["createAccount", "createInvitation"])
def test_a_change_that_waits_for_the_audit_trail_holds_up_nobody_who_has_it(
    world: World, change: str
) -> None:
    """Every record of the trail looks at the workspace's row, through its foreign key. A
    change that has locked that row against such a look, and then waits for the trail, would
    stand in the way of the record it waits for: the database ends one of the two."""
    admin = world.new_workspace()
    if change == "createAccount":
        path, body = "/v1/accounts", {"name": "One", "kind": "PAPER", "base_currency": "INR"}
    else:
        world.step_up(admin)
        path, body = "/v1/invitations", {"email": "new@example.com", "roles": ["RISK_OFFICER"]}
    answers: list[Any] = []

    def ask() -> None:
        answers.append(world.client.post(path, json=body, headers=admin.auth | key()))

    asking = threading.Thread(target=ask)
    try:
        with psycopg.connect(world.database.admin_dsn) as conn:
            conn.execute(
                "SELECT 1 FROM control.audit_heads WHERE tenant_id = %s FOR UPDATE",
                [admin.tenant_id],
            )
            asking.start()
            waiting = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock' AND query LIKE '%audit_heads%' AND datname = current_database()"
            for _ in range(100):
                if world.admin_sql(waiting)[0][0]:
                    break
                time.sleep(0.05)
            else:
                pytest.fail(f"the change never came to the audit trail: {answers}")
            # What inserting a record does; it fails at once where it would have to wait.
            conn.execute(
                "SELECT 1 FROM control.tenants WHERE tenant_id = %s FOR KEY SHARE NOWAIT",
                [admin.tenant_id],
            )
    finally:
        asking.join(10)
    assert answers and answers[0].status_code == 201, answers
