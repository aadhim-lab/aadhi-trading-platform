"""Counting opened screens: only by consent, and never anything about trading (ADR 0038)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest
from aadhi_control import product_analytics
from aadhi_sdk import testing

from .conftest import Person, World, key

pytestmark = [pytest.mark.req("V3-06.20"), pytest.mark.at("AT-09")]

CHOICE = "/v1/me/product-analytics"
REPORT = Path(__file__).resolve().parents[3] / "platform/server/product-report.sh"


def choose(world: World, person: Person, allowed: bool, version: int | None = None) -> Any:
    body = {"allowed": allowed, "notice_version": version or product_analytics.NOTICE_VERSION}
    return world.client.put(CHOICE, headers=person.auth | key(), json=body)


def opened(world: World, person: Person, *screens: str, **extra: Any) -> Any:
    body = {"client": "WEB", "screens": list(screens), **extra}
    return world.client.post("/v1/product-events", headers=person.auth | key(), json=body)


def stored(world: World, person: Person) -> dict[str, int]:
    rows = world.admin_sql(
        "SELECT screen, opened FROM product_use WHERE user_id = %s", [person.user_id]
    )
    return {str(screen): int(times) for screen, times in rows}


def test_nothing_is_stored_until_the_person_says_yes(world: World) -> None:
    person = world.new_workspace()
    asked = world.client.get(CHOICE, headers=person.auth).json()
    assert asked["allowed"] is False and asked["decided_at"] is None and asked["notice"]
    assert opened(world, person, "HOME").json() == {"counted": 0}
    assert stored(world, person) == {}

    chosen = choose(world, person, True)
    assert chosen.status_code == 200 and chosen.json()["allowed"] is True
    assert chosen.json()["decided_at"]
    assert opened(world, person, "HOME", "RISK", "HOME").json() == {"counted": 3}
    opened(world, person, "HOME")
    assert stored(world, person) == {"HOME": 3, "RISK": 1}


def test_one_persons_yes_says_nothing_about_a_colleague(world: World) -> None:
    admin = world.new_workspace()
    colleague = world.invite(admin, ["RESEARCHER"])
    choose(world, admin, True)
    assert world.client.get(CHOICE, headers=colleague.auth).json()["allowed"] is False
    assert opened(world, colleague, "HOME").json() == {"counted": 0}


def test_a_no_deletes_what_was_counted_and_the_answers_stay(world: World) -> None:
    person = world.new_workspace()
    choose(world, person, True)
    opened(world, person, "MARKETS")
    assert choose(world, person, False).json()["allowed"] is False
    assert stored(world, person) == {}
    assert opened(world, person, "MARKETS").json() == {"counted": 0}
    answers = world.admin_sql(
        "SELECT allowed FROM product_consents WHERE user_id = %s ORDER BY answer", [person.user_id]
    )
    assert answers == [(True,), (False,)]


def test_a_new_notice_asks_again(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    person = world.new_workspace()
    choose(world, person, True)
    monkeypatch.setattr(product_analytics, "NOTICE_VERSION", 2)
    asked = world.client.get(CHOICE, headers=person.auth).json()
    assert asked["allowed"] is False and asked["decided_at"] is None
    assert opened(world, person, "HOME").json() == {"counted": 0}
    assert choose(world, person, True, version=1).status_code == 409
    assert choose(world, person, True, version=2).json()["allowed"] is True


def test_a_repeated_request_counts_once(world: World) -> None:
    person = world.new_workspace()
    choose(world, person, True)
    headers = person.auth | key()
    body = {"client": "ANDROID", "screens": ["BOTS"]}
    for _ in range(2):
        assert world.client.post("/v1/product-events", headers=headers, json=body).json() == {
            "counted": 1
        }
    assert stored(world, person) == {"BOTS": 1}


@pytest.mark.parametrize(
    "extra", [{"account_id": "acc_1"}, {"order": {"quantity": "10"}}, {"note": "bought SIMBANK"}]
)
def test_trading_data_has_no_way_in(world: World, extra: dict[str, Any]) -> None:
    person = world.new_workspace()
    choose(world, person, True)
    assert opened(world, person, "TRADE", **extra).status_code == 422
    assert opened(world, person, "SIMBANK").status_code == 422
    assert opened(world, person).status_code == 422
    assert stored(world, person) == {}
    columns = world.admin_sql(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'control' AND table_name = 'product_use'"
    )
    assert {str(c) for (c,) in columns} == {
        "tenant_id", "user_id", "day", "client", "screen", "opened",
    }  # fmt: skip


def test_counts_end_after_180_days_and_with_the_membership(world: World) -> None:
    admin = world.new_workspace()
    member = world.invite(admin, ["RESEARCHER"])
    choose(world, member, True)
    opened(world, member, "HOME")
    world.admin_sql(
        "UPDATE product_use SET day = current_date - 181 WHERE user_id = %s", [member.user_id]
    )
    opened(world, member, "REPORTS")
    assert stored(world, member) == {"REPORTS": 1}
    world.step_up(admin)
    removed = world.client.delete(f"/v1/members/{member.user_id}", headers=admin.auth | key())
    assert removed.status_code == 204, removed.text
    assert stored(world, member) == {}


def test_the_operators_report_hides_small_groups(world: World) -> None:
    people = [world.new_workspace("INDIVIDUAL") for _ in range(5)]
    for person in people:
        choose(world, person, True)
        opened(world, person, "COSTS", "COSTS")
    opened(world, people[0], "AUDIT")
    binaries = testing._binary_dir()
    done = subprocess.run(
        ["bash", str(REPORT)],
        env={"PATH": f"{binaries}:/usr/bin:/bin", "AADHI_BACKUP_SOURCE_DSN": world.database.admin_dsn},
        capture_output=True, text=True,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    lines = {line.split("|")[0].strip(): line for line in done.stdout.splitlines() if "|" in line}
    assert [cell.strip() for cell in lines["COSTS"].split("|")] == ["COSTS", "5", "10"]
    assert [cell.strip() for cell in lines["AUDIT"].split("|")] == ["AUDIT", "fewer than 5", ""]
    assert not any(
        person.email in done.stdout or person.user_id in done.stdout for person in people
    )
