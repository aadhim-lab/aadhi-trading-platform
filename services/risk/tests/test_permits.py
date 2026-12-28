"""The register of connectors and legal rules: what the operator records on the server is what
risk refuses by, from that moment, and nothing else can change it (ADR 0049)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from aadhi_risk import cli
from aadhi_risk.permits import CONNECTOR, LEGAL_RULE
from aadhi_sdk import eligibility
from aadhi_sdk.safety import is_simulated

from .conftest import World, failed

pytestmark = [pytest.mark.at("AT-15"), pytest.mark.req("V3-02.01")]
BY = ("--reason", "Contract in doubt", "--by", "Test operator")
RESTS_ON = ("--evidence", "contract 7")


class Register:
    def __init__(self, capsys: pytest.CaptureFixture[str]) -> None:
        self._capsys = capsys

    def run(self, *args: str, code: int = 0) -> str:
        assert cli.main(["permits", *args]) == code
        out = self._capsys.readouterr()
        return out.err if code else out.out


@pytest.fixture
def register(
    world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Iterator[Register]:
    monkeypatch.setenv("AADHI_DATABASE_URL", world.h.database.service_dsn("risk"))
    world.set_policy()
    yield Register(capsys)
    world.sql("DELETE FROM permits WHERE decided_by NOT LIKE 'migration %'")


def confirm(world: World, decision: dict[str, Any]) -> Any:
    rid = decision["reservation"]["reservation_id"]
    return world.step(rid, "confirm", intent_hash=decision["intent_hash"])


def fill(world: World, decision: dict[str, Any], quantity: str = "10") -> None:
    assert confirm(world, decision).status_code == 200
    done = world.step(decision["reservation"]["reservation_id"], "release", reason="FILLED",
                      fill_quantity=quantity, fill_price="100", venue_execution_id=decision["intent_id"])  # fmt: skip
    assert done.status_code == 200, done.text


def named(world: World, *, not_in_force_only: bool = False) -> list[str]:
    """What the order manager is told to cancel."""
    answer = world.client.post(
        "/internal/v1/risk/limit-checks", headers=world.oms | world.key(),
        params={"not_in_force_only": "true"} if not_in_force_only else None,
    )  # fmt: skip
    assert answer.status_code == 200, answer.text
    return [intent for item in answer.json()["items"] for intent in item["intent_ids"]]


@pytest.mark.parametrize(
    ("which", "check"),
    [
        (("--connector", "SIM"), "connector_in_force"),
        (("--connector", "PAPER"), "connector_in_force"),
        (("--legal-rule", "EQUITY:GENERATED"), "legal_rule_in_force"),
    ],
)
def test_a_suspension_stops_new_exposure_until_it_is_allowed_again(
    world: World, register: Register, which: tuple[str, str], check: str
) -> None:
    fill(world, world.reserve())
    waiting = world.reserve()  # approved, not yet sent
    leaving = world.reserve(side="SELL", quantity="5", limit_price="100.05")
    resting = world.reserve(limit_price="99.00")
    assert confirm(world, resting).status_code == 200
    assert named(world) == []

    assert "SUSPENDED" in register.run("suspend", *which, *BY)
    refused = world.reserve()
    assert failed(refused) == {check} and refused["reason_codes"] == ["INELIGIBLE"]
    [seen] = [c["observed"] for c in refused["checks"] if c["check"] == check]
    assert seen == f"{which[1]} SUSPENDED"
    # An approval given before does not get past it, and holds nothing any more.
    late = confirm(world, waiting)
    assert late.status_code == 409 and late.json()["reason_codes"] == ["INELIGIBLE"]
    # What rests and would add exposure is named for cancelling. The way out stays open.
    assert named(world) == [resting["intent_id"]]
    assert confirm(world, leaving).status_code == 200
    assert named(world) == [resting["intent_id"]]
    assert world.reserve(side="SELL", quantity="5", limit_price="100.05")["outcome"] == "APPROVED"

    register.run("allow", *which, "--no-end-date", *RESTS_ON, *BY)
    assert named(world) == [] and world.reserve()["outcome"] == "APPROVED"


def test_the_way_out_never_opens_a_position_on_the_other_side(
    world: World, register: Register
) -> None:
    fill(world, world.reserve())  # 10 held
    ready = world.reserve(side="SELL", quantity="18", limit_price="100.05")
    sales = [world.reserve(side="SELL", quantity="6", limit_price="100.05") for _ in range(2)]
    for sale in sales:
        assert confirm(world, sale).status_code == 200
    register.run("suspend", "--connector", "SIM", *BY)
    assert confirm(world, ready).status_code == 409
    # Two sales of 6 rest against 10: the older one stays, the younger could open a short.
    assert named(world) == [sales[1]["intent_id"]]
    assert named(world, not_in_force_only=True) == [sales[1]["intent_id"]]
    for sale in sales:
        rid = sale["reservation"]["reservation_id"]
        assert world.step(rid, "release", reason="CANCELED").status_code == 200

    assert failed(world.reserve(side="SELL", quantity="18", limit_price="100.05")) == {"connector_in_force"}  # fmt: skip
    first = world.reserve(side="SELL", limit_price="100.05")
    assert first["outcome"] == "APPROVED" and confirm(world, first).status_code == 200
    again = world.reserve(side="SELL", limit_price="100.05")
    assert failed(again) == {"connector_in_force"}, "the first sale already closes it all"
    assert named(world) == []


def test_what_a_loss_limit_names_and_what_an_ended_permit_names_come_together(
    world: World, register: Register
) -> None:
    fill(world, world.reserve())
    buy = world.reserve(limit_price="99.00")
    flip = world.reserve(side="SELL", quantity="18", limit_price="100.05")
    for order in (buy, flip):
        assert confirm(world, order).status_code == 200
    world.h.portfolio.set(world.account, "970000")
    assert named(world) == [buy["intent_id"]], "the rule of a loss limit"
    # The short question, asked before the venue matches, leaves out what a price caused.
    assert named(world, not_in_force_only=True) == []
    register.run("suspend", "--connector", "SIM", *BY)
    assert named(world) == [buy["intent_id"], flip["intent_id"]]
    assert named(world, not_in_force_only=True) == [buy["intent_id"], flip["intent_id"]]


@pytest.mark.req("V3-23.11")
def test_an_end_date_works_by_itself_and_a_suspension_does_not_move_it(
    world: World, register: Register
) -> None:
    which = ("--legal-rule", "equity:generated")
    until = datetime.now(UTC) + timedelta(hours=1)
    register.run("allow", *which, "--until", until.isoformat(), *RESTS_ON, *BY)
    resting = world.reserve()
    assert confirm(world, resting).status_code == 200 and named(world) == []
    world.h.clock.advance(minutes=61)
    assert failed(world.reserve()) == {"legal_rule_in_force"}
    assert named(world) == [resting["intent_id"]]
    assert named(world, not_in_force_only=True) == [resting["intent_id"]]
    assert until.isoformat() in register.run("suspend", *which, *BY)


def test_an_order_approved_before_the_register_is_held_to_all_of_it(
    world: World, register: Register
) -> None:
    resting = world.reserve()
    assert confirm(world, resting).status_code == 200
    world.sql("UPDATE reservations SET venue = NULL, legal_subject = NULL WHERE tenant_id = %s", [world.tenant])  # fmt: skip
    assert named(world) == []
    register.run("suspend", "--connector", "COINDCX", *BY)
    assert named(world) == [resting["intent_id"]], "where it trades is not known"
    assert world.reserve()["outcome"] == "APPROVED", "this one is known to trade elsewhere"


def test_the_operator_is_told_what_cannot_be_recorded(register: Register) -> None:
    sim, forever = ("--connector", "SIM"), "--no-end-date"
    told = register.run("suspend", "--connector", "SYM", *BY, code=1)
    assert "SYM is not on record" in told and "SIM" in told
    register.run("suspend", "--connector", "no such name", *BY, code=1)
    register.run("suspend", "--legal-rule", "SHARES:REAL", *BY, code=1)
    register.run("suspend", *sim, "--reason", " ", "--by", "me", code=1)
    register.run("allow", *sim, forever, "--evidence", " ", *BY, code=1)
    register.run("allow", *sim, "--until", "2020-01-01T00:00:00+00:00", *RESTS_ON, *BY, code=1)
    register.run("allow", *sim, "--until", "2099-01-01T00:00:00", *RESTS_ON, *BY, code=1)
    register.run("allow", "--connector", "NEWVENUE", forever, *RESTS_ON, *BY, code=1)
    register.run("allow", "--connector", "NEWVENUE", forever, "--new", *RESTS_ON, *BY)
    assert "CONNECTOR NEWVENUE: IN_FORCE, no end date" in register.run("list")


def test_the_history_is_kept_and_only_the_operators_command_adds_to_it(
    world: World, register: Register
) -> None:
    register.run("suspend", "--connector", "SIM", *BY)
    register.run("allow", "--connector", "SIM", "--no-end-date", *RESTS_ON, *BY)
    history = world.sql("SELECT version, suspended, decided_by, evidence_ref FROM permits WHERE subject = 'SIM' ORDER BY version")  # fmt: skip
    assert history[1:] == [(2, True, "Test operator", None), (3, False, "Test operator", "contract 7")]  # fmt: skip
    with psycopg.connect(world.h.database.service_dsn("risk"), autocommit=True) as conn:
        assert conn.execute("UPDATE permits SET suspended = true").rowcount == 0
        assert conn.execute("DELETE FROM permits").rowcount == 0
        with pytest.raises(psycopg.errors.RaiseException, match="never emptied"):
            conn.execute("TRUNCATE permits")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO permits SELECT 'x', kind, subject, 9, false, NULL, 'x', NULL, 'x', now() "
                "FROM permits WHERE subject = 'SIM' AND version = 3"
            )


def test_every_market_the_eligibility_table_opens_is_on_record(world: World) -> None:
    """Opening a row of the table without recording its legal rule would refuse every order."""
    on_record = {(k, s) for k, s in world.sql("SELECT kind, subject FROM permits")}
    for rule in eligibility.matrix():
        if rule.allowed and is_simulated(rule.mode):
            assert (LEGAL_RULE, f"{rule.asset_class.value}:{rule.prices.value}") in on_record
    assert {(CONNECTOR, "SIM"), (CONNECTOR, "PAPER"), (CONNECTOR, "COINDCX")} <= on_record
