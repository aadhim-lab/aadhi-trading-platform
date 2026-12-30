"""Alerts and the daily summary by email (ADR 0087), through the real service and database. The
last tests hand a message to a real mail server, through the relay and with TLS."""

from __future__ import annotations

import asyncio
import dataclasses
import re
import ssl
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email import message_from_bytes, policy
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from aadhi_contracts import models
from aadhi_control import email_alerts, mailer, relay
from aadhi_control.context import Control
from aadhi_control.main import create_app
from aadhi_control.settings import Settings
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from fastapi.testclient import TestClient

from .conftest import Authenticator, Person, World, key
from .test_account_notices import breach, open_account
from .test_alerts import deliver, price_alert
from .test_bot_notices import Told

pytestmark = [pytest.mark.req("V3-06.13"), pytest.mark.at("AT-09")]

URL = "/v1/me/email-alerts"
ALL_ON = {"bot_stopped": True, "loss_limit": True, "price_reached": True, "daily_summary": False}
OPEN = asyncio.open_connection
MAIL = {
    "smtp_host": "smtp.example.com",
    "smtp_username": "alerts@example.com",
    "smtp_from": "alerts@example.com",
    "smtp_password": "mailbox-password",
}


class Post:
    """The world with a mailbox. The mailer runs when a test says so, at the time it says."""

    def __init__(self, world: World, settings: Settings) -> None:
        self.world, self.settings = world, settings
        self.sent: list[tuple[str, EmailMessage]] = []
        self.fails: list[Exception] = []
        self.portfolios: dict[str, models.Portfolio] = {}
        self.later = timedelta()

    async def _send(self, address: str, message: EmailMessage) -> None:
        if self.fails:
            raise self.fails.pop(0)
        self.sent.append((address, message))

    async def _read(self, tenant_id: str, account_id: str) -> models.Portfolio | None:
        return self.portfolios.get(account_id)

    def now(self) -> datetime:
        return datetime.now(UTC) + self.later

    def run(self, *steps: str, after: timedelta = timedelta()) -> list[str]:
        """Let time pass, run the steps, and return the text of what was sent."""
        self.later += after
        before = len(self.sent)

        async def go() -> None:
            control = Control(self.settings)
            post = mailer.Mailer(control, self._send, self._read, clock=self.now)
            for step in steps or ("summarise", "gather", "deliver"):
                await getattr(post, step)()
            await control.close()

        asyncio.run(go())
        return [str(message.get_content()) for _, message in self.sent[before:]]

    def to(self, person: Person) -> list[EmailMessage]:
        return [message for address, message in self.sent if address == person.email]

    def choose(self, person: Person, **choices: Any) -> Any:
        body = {**ALL_ON, "time_zone": "Asia/Kolkata", **choices}
        return self.world.client.put(URL, headers=person.auth | key(), json=body)

    def ask_code(self, person: Person) -> Any:
        return self.world.client.post(f"{URL}/code", headers=person.auth | key())

    def confirm(self, person: Person, code: str) -> Any:
        return self.world.client.post(
            f"{URL}/confirm", headers=person.auth | key(), json={"code": code}
        )

    def code(self, person: Person) -> str:
        assert self.ask_code(person).status_code == 200
        self.run("deliver")
        found = re.search(r"Your code is (\d{6})", str(self.to(person)[-1].get_content()))
        assert found
        return found[1]

    def switch_on(self, person: Person, **choices: Any) -> None:
        assert self.choose(person, **choices).status_code == 200
        confirmed = self.confirm(person, self.code(person))
        assert confirmed.status_code == 200 and confirmed.json()["confirmed"] is True
        self.sent.clear()


@pytest.fixture
def post(settings: Settings, authenticator: Authenticator, database: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # fmt: skip
    with_mail = dataclasses.replace(settings, web_url="https://app.example.com", **MAIL)

    async def rest(self: mailer.Mailer) -> None:
        """The loop of the app itself stays still: the tests run the steps."""

    monkeypatch.setattr(mailer.Mailer, "start", rest)
    # Other tests share the database. What they left is not this test's post.
    app = create_app(with_mail)
    with TestClient(app, raise_server_exceptions=False) as client:
        world = World(client, with_mail, database, authenticator)
        world.admin_sql("DELETE FROM email_items")
        world.admin_sql("DELETE FROM emails")
        world.admin_sql("DELETE FROM email_choices")
        yield Post(world, with_mail)


def lose(post: Post, person: Person, account: str) -> None:
    done = deliver(post.world, "risk", person.tenant_id, breach(person, account, new_id("limit_breach")))  # fmt: skip
    assert done.json()["raised"] == 1


def portfolio(account_id: str, equity: str, **fields: Any) -> models.Portfolio:
    nothing = {"amount": "0", "currency": "INR"}
    return models.Portfolio.model_validate(
        {
            "account_id": account_id, "base_currency": "INR", "cash": [],
            "equity": {"amount": equity, "currency": "INR"}, "gross_exposure": nothing,
            "net_exposure": nothing, "realized_pnl": nothing, "unrealized_pnl": nothing,
            "fees_paid": nothing, "reconciliation_status": "NOT_APPLICABLE",
            "as_of": datetime.now(UTC), "mode": "PAPER", "simulated": True, "open_positions": 2,
            "valuation_complete": True,
        } | fields
    )  # fmt: skip


# Choices and the address ----------------------------------------------------------------------


def test_everything_is_off_until_a_person_asks_and_confirms(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    first = post.world.client.get(URL, headers=person.auth).json()
    assert first["available"] is True and first["address"] == person.email
    assert not any(first[k] for k in (*ALL_ON, "confirmed")) and first["notice"]

    lose(post, person, account)
    assert post.choose(person).json()["confirmed"] is False
    lose(post, person, account)
    assert post.run(after=timedelta(minutes=2)) == [], "the address was not confirmed"

    code = post.code(person)
    assert post.to(person)[-1]["Subject"].startswith("Confirm your email address")
    assert code not in post.to(person)[-1]["Subject"], "a subject shows on a locked phone"
    assert post.confirm(person, code).json()["confirmed"] is True
    lose(post, person, account)
    [text] = post.run(after=timedelta(minutes=2))
    assert text.count("A daily loss limit was reached") == 1, "only what came after the yes"


def test_a_wrong_code_counts_and_five_end_it(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    post.choose(person)
    code = post.code(person)
    wrong = f"{(int(code) + 1) % 1_000_000:06d}"
    for _ in range(5):
        assert post.confirm(person, wrong).status_code == 422
    assert post.confirm(person, code).status_code == 422, "the right one comes too late"
    assert post.world.client.get(URL, headers=person.auth).json()["confirmed"] is False


def test_codes_expire_and_cannot_be_asked_for_without_end(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    code = post.code(person)
    again = post.ask_code(person)
    assert again.status_code == 429 and 0 < int(again.headers["Retry-After"]) <= 61
    move = "UPDATE emails SET created_at = created_at - interval '2 minutes' WHERE user_id = %s"
    for _ in range(2):
        post.world.admin_sql(move, [person.user_id])
        assert post.ask_code(person).status_code == 200
    post.world.admin_sql(move, [person.user_id])
    assert post.ask_code(person).status_code == 429, "three in an hour"
    assert post.confirm(person, code).status_code == 422, "a newer code replaced it"
    post.run("deliver")
    newest = [re.search(r"code is (\d{6})", str(m.get_content())) for m in post.to(person)]
    post.world.admin_sql(
        "UPDATE email_choices SET code_expires_at = now() WHERE user_id = %s", [person.user_id]
    )
    assert all(m and post.confirm(person, m[1]).status_code == 422 for m in newest)


def test_a_time_zone_must_exist(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    # What browsers in India still say.
    assert post.choose(person, time_zone="Asia/Calcutta").status_code == 200
    assert post.choose(person, time_zone="Mars/Olympus").status_code == 422
    assert post.choose(person, time_zone="../etc/passwd").status_code == 422


def test_without_a_mailbox_nothing_can_be_confirmed(world: World) -> None:
    person = world.new_workspace("INDIVIDUAL")
    assert world.client.get(URL, headers=person.auth).json()["available"] is False
    assert world.client.post(f"{URL}/code", headers=person.auth | key()).status_code == 503


def test_choices_and_the_confirmation_are_in_the_audit_trail_without_the_address(post: Post) -> None:  # fmt: skip
    person = post.world.new_workspace("INDIVIDUAL")
    post.switch_on(person)
    rows = post.world.admin_sql(
        "SELECT action, record::text FROM audit_events WHERE tenant_id = %s AND action LIKE 'email%%' ORDER BY seq",
        [person.tenant_id],
    )
    assert [r[0] for r in rows] == ["email_alerts.changed", "email_alerts.address_confirmed"]
    assert all(person.email not in r[1] for r in rows)


# Alerts ---------------------------------------------------------------------------------------


@pytest.mark.req("V3-09.25")
def test_a_bot_that_stops_is_told_once(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    post.switch_on(person)
    told = Told(post.world, person)
    told.tell("RUNNING", 1)
    for _ in range(2):
        told.tell("HALTED", 2, "The strategy was suspended.")
    assert post.run() == [], "it waits a minute for more"
    [text] = post.run(after=timedelta(minutes=2))
    assert "Guided: Trend" in text and "The strategy was suspended." in text and "“Main”" in text
    assert "https://app.example.com/alerts" in text and "Simulated trading." in text
    assert "https://app.example.com/settings" in text, "how to switch it off"
    [message] = post.to(person)
    assert message["Subject"] == "A bot stopped by itself · AADHI Quant AI"
    assert post.run(after=timedelta(hours=2)) == []


@pytest.mark.req("V3-06.10")
def test_a_loss_limit_is_told_without_amounts_and_its_end_is_not(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person)
    lost = new_id("limit_breach")
    deliver(post.world, "risk", person.tenant_id, breach(person, account, lost))
    [text] = post.run(after=timedelta(minutes=2))
    assert "“Main” reached its daily loss limit" in text
    assert "5200" not in text and "5000" not in text
    deliver(post.world, "risk", person.tenant_id, breach(person, account, lost, "CLEARED"))
    assert post.run(after=timedelta(hours=2)) == []


@pytest.mark.parametrize("limit", ["MAX_DAILY_LOSS", "MAX_DRAWDOWN_PCT", "MAX_LOSING_STREAK", "MARGIN_SHORT"])  # fmt: skip
def test_every_limit_has_its_words(post: Post, limit: str) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person)
    deliver(post.world, "risk", person.tenant_id, breach(person, account, new_id("limit_breach"), limit=limit))  # fmt: skip
    assert len(post.run(after=timedelta(minutes=2))) == 1


@pytest.mark.req("V3-14.05")
def test_a_reached_price_names_the_level_and_never_the_market_price(post: Post) -> None:
    admin = post.world.new_workspace()
    colleague = post.world.invite(admin, ["TENANT_ADMIN"])
    post.switch_on(admin)
    post.switch_on(colleague)
    alert = price_alert(admin, new_id("price_alert"), price="120", triggered_price="123.45")
    deliver(post.world, "data", admin.tenant_id, alert, alert)
    [text] = post.run(after=timedelta(minutes=2))
    assert "SIMBANK is at or above the level you set, 120 INR" in text
    assert "123.45" not in text
    assert len(post.to(admin)) == 1 and post.to(colleague) == [], "it is personal"


def test_many_alerts_make_few_emails(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person)
    for _ in range(38):
        lose(post, person, account)
    [text] = post.run(after=timedelta(minutes=2))
    assert text.count("A daily loss limit was reached") == 38
    assert post.to(person)[0]["Subject"].startswith("38 alerts")
    # One new alert every two minutes for four hours.
    for _ in range(120):
        lose(post, person, account)
        post.run(after=timedelta(minutes=2))
    assert len(post.to(person)) < 20
    told = sum(str(m.get_content()).count("limit was reached") for m in post.to(person))
    waiting = post.world.admin_sql(
        "SELECT count(*) FROM email_items WHERE user_id = %s AND gathered_at IS NULL",
        [person.user_id],
    )
    assert told + waiting[0][0] == 38 + 120, "none is lost"


def test_a_workspace_cannot_use_up_the_mailbox(post: Post, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.setattr(mailer, "PER_WORKSPACE_A_DAY", 1)
    person, other = (post.world.new_workspace("INDIVIDUAL") for _ in range(2))
    accounts = {who.user_id: open_account(post.world, who) for who in (person, other)}
    for who in (person, other):
        post.switch_on(who)
    for who in (person, other):
        account = accounts[who.user_id]
        for _ in range(2):
            lose(post, who, account)
            post.run(after=timedelta(minutes=2))
    assert len(post.to(person)) == 1 and len(post.to(other)) == 1


@pytest.mark.req("V3-01.01")
def test_only_people_who_may_see_the_account_are_told(post: Post) -> None:
    admin = post.world.new_workspace()
    account = open_account(post.world, admin)
    trader = post.world.invite(admin, ["TRADER_OPERATOR"])
    stranger = post.world.new_workspace()
    for person in (admin, trader, stranger):
        post.switch_on(person)
    lose(post, admin, account)
    post.run(after=timedelta(minutes=2))
    assert [address for address, _ in post.sent] == [admin.email]


def test_switching_off_or_leaving_stops_what_waits(post: Post) -> None:
    admin = post.world.new_workspace()
    account = open_account(post.world, admin)
    second = post.world.invite(admin, ["TENANT_ADMIN"])
    post.switch_on(admin)
    post.switch_on(second)
    lose(post, admin, account)
    post.choose(admin, loss_limit=False)
    assert len(post.run("gather", after=timedelta(minutes=2))) == 0
    # The second person's email is made and not sent yet when they are removed.
    post.world.step_up(admin)
    gone = post.world.client.delete(f"/v1/members/{second.user_id}", headers=admin.auth | key())
    assert gone.status_code == 204, gone.text
    assert post.run("deliver") == []
    for table in ("email_choices", "email_items", "emails", "summary_values"):
        left = post.world.admin_sql(f"SELECT count(*) FROM {table} WHERE user_id = %s", [second.user_id])  # fmt: skip
        assert left == [(0,)], table


@pytest.fixture
def trader(post: Post) -> tuple[Person, Person, str]:
    """An administrator, and a trader of theirs who sees one account and gets its alerts."""
    admin = post.world.new_workspace()
    account = open_account(post.world, admin)
    person = post.world.invite(admin, ["TRADER_OPERATOR"])
    post.world.step_up(admin)
    replace(post, admin, person, "accounts", {"account_ids": [account]})
    post.world.sign_in(person)
    post.switch_on(person)
    return admin, person, account


def replace(post: Post, admin: Person, person: Person, what: str, body: dict[str, Any]) -> None:
    done = post.world.client.put(f"/v1/members/{person.user_id}/{what}", headers=admin.auth | key(), json=body)  # fmt: skip
    assert done.status_code == 200, done.text


WITHDRAWN = [("accounts", {"account_ids": []}), ("roles", {"roles": ["RESEARCHER"]})]


@pytest.mark.req("V3-01.01")
@pytest.mark.parametrize(("what", "body"), WITHDRAWN)
@pytest.mark.parametrize("made", [False, True])
def test_an_account_taken_away_is_in_no_email(post: Post, trader: tuple[Person, Person, str], what: str, body: dict[str, Any], made: bool) -> None:  # fmt: skip
    admin, person, account = trader
    lose(post, person, account)
    deliver(post.world, "data", person.tenant_id, price_alert(person, new_id("price_alert")))
    if made:  # the provider is down when it is first tried
        post.fails = [OSError("down")]
        assert post.run(after=timedelta(minutes=2)) == [] and post.fails == []
    replace(post, admin, person, what, body)
    [text] = post.run(after=timedelta(minutes=3))
    assert "A price alert was reached" in text, "their own alert still comes"
    assert "Main" not in text and "loss" not in text
    lose(post, person, account)
    assert post.run(after=timedelta(hours=1)) == []


@pytest.mark.req("V3-01.01")
@pytest.mark.parametrize(("what", "body"), WITHDRAWN)
def test_a_summary_of_an_account_taken_away_is_not_sent(post: Post, trader: tuple[Person, Person, str], what: str, body: dict[str, Any]) -> None:  # fmt: skip
    admin, person, account = trader
    assert post.choose(person, daily_summary=True).status_code == 200
    post.portfolios[account] = portfolio(account, "5")
    post.fails = [OSError("down")]
    assert post.run(after=at_the_next_summary(post, person)) == [] and post.fails == []
    replace(post, admin, person, what, body)
    assert post.run("deliver", after=timedelta(minutes=5)) == []


def test_a_kind_switched_off_leaves_an_email_that_was_made(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person)
    lose(post, person, account)
    deliver(post.world, "data", person.tenant_id, price_alert(person, new_id("price_alert")))
    post.fails = [OSError("down")]
    assert post.run(after=timedelta(minutes=2)) == [] and post.fails == []
    post.choose(person, loss_limit=False)
    [text] = post.run(after=timedelta(minutes=2))
    assert "A price alert was reached" in text and "loss limit" not in text
    left = post.world.admin_sql(
        "SELECT count(*) FROM email_items WHERE user_id = %s AND title || detail <> ''",
        [person.user_id],
    )
    assert left == [(0,)], "no text is kept"


def test_a_code_that_ended_or_was_replaced_is_not_sent(post: Post) -> None:
    late, eager = (post.world.new_workspace("INDIVIDUAL") for _ in range(2))
    assert post.ask_code(eager).status_code == 200
    post.world.admin_sql("UPDATE emails SET created_at = created_at - interval '2 minutes'")
    assert post.ask_code(eager).status_code == 200
    [text] = post.run("deliver")
    found = re.search(r"Your code is (\d{6})", text)
    assert found and post.confirm(eager, found[1]).status_code == 200, "only the newer one left"
    assert post.ask_code(late).status_code == 200
    assert post.run("deliver", after=timedelta(minutes=16)) == []


def test_a_code_is_not_sent_again_once_the_address_is_confirmed(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    code = post.code(person)
    # As after a crash between sending it and marking it as sent.
    post.world.admin_sql(
        "UPDATE emails SET sent_at = NULL, body = 'again' WHERE user_id = %s", [person.user_id]
    )
    assert post.confirm(person, code).status_code == 200
    assert post.run("deliver", after=timedelta(minutes=6)) == []


@pytest.mark.req("V3-01.01")
def test_a_code_works_for_one_person_and_one_address(post: Post) -> None:
    people = [post.world.new_workspace("INDIVIDUAL") for _ in range(2)]
    codes = [post.code(person) for person in people]
    assert codes[0] != codes[1], "one in a million"

    def confirmed(person: Person) -> bool:
        return bool(post.world.client.get(URL, headers=person.auth).json()["confirmed"])

    for person, code in zip(people, reversed(codes), strict=True):
        assert post.confirm(person, code).status_code == 422 and not confirmed(person)
    first, second = people
    assert post.confirm(first, codes[0]).status_code == 200 and confirmed(first)
    post.world.admin_sql(
        "UPDATE users SET email = 'new-' || email WHERE user_id = %s", [second.user_id]
    )
    assert post.confirm(second, codes[1]).status_code == 422, "it proved the earlier address"
    post.world.admin_sql(
        "UPDATE users SET email = substr(email, 5) WHERE user_id = %s", [second.user_id]
    )
    assert post.confirm(second, codes[1]).status_code == 200 and confirmed(second)


# Sending --------------------------------------------------------------------------------------


def test_a_failed_email_is_tried_again_and_then_given_up(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person)
    lose(post, person, account)
    post.fails = [OSError("down")]
    assert post.run(after=timedelta(minutes=2)) == []
    assert post.run() == [], "not at once"
    assert len(post.run(after=timedelta(minutes=2))) == 1

    lose(post, person, account)
    post.fails = [OSError("down")] * 9
    post.run(after=timedelta(minutes=2))
    for _ in range(9):
        post.run(after=timedelta(hours=2, minutes=1))
    assert len(post.fails) == 4, "five tries"
    [(sent, given_up, kept)] = post.world.admin_sql(
        "SELECT count(sent_at), count(given_up_at), count(body) FROM emails "
        "WHERE user_id = %s AND kind = 'ALERTS'",
        [person.user_id],
    )
    assert (sent, given_up, kept) == (1, 1, 0), "no text is kept"


def test_an_address_that_is_refused_is_not_tried_again(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person)
    lose(post, person, account)
    post.fails = [mailer.Refused("refused with 550")]
    post.run(after=timedelta(minutes=2))
    assert post.run(after=timedelta(hours=1)) == []


def test_while_the_provider_is_down_one_email_is_tried_and_a_code_goes_first(post: Post) -> None:
    people = [post.world.new_workspace("INDIVIDUAL") for _ in range(3)]
    for person in people:
        account = open_account(post.world, person)
        post.switch_on(person)
        lose(post, person, account)
    newcomer = post.world.new_workspace("INDIVIDUAL")
    post.run("gather", after=timedelta(minutes=2))
    post.fails = [mailer.Unreachable()]

    async def go() -> None:
        control = Control(post.settings)
        sender = mailer.Mailer(control, post._send, post._read, clock=post.now)
        tries = "SELECT coalesce(sum(tries), 0) FROM emails WHERE kind = 'ALERTS'"
        assert await sender.deliver() == 0
        assert post.world.admin_sql(tries) == [(1,)], "the others keep their tries"
        assert await sender.deliver() == 0 and post.sent == [], "not again at once"
        assert post.ask_code(newcomer).status_code == 200
        post.later += timedelta(minutes=2)
        assert await sender.deliver() == 4
        await control.close()

    asyncio.run(go())
    assert post.sent[0][0] == newcomer.email


def test_two_senders_at_once_send_one_email(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person)
    lose(post, person, account)
    post.later += timedelta(minutes=2)

    async def go() -> None:
        control = Control(post.settings)
        both = [mailer.Mailer(control, post._send, post._read, clock=post.now) for _ in range(2)]
        await asyncio.gather(*(m.gather() for m in both))
        await asyncio.gather(*(m.deliver() for m in both))
        await control.close()

    asyncio.run(go())
    assert len(post.to(person)) == 1


# Daily summary --------------------------------------------------------------------------------


def at_the_next_summary(post: Post, person: Person) -> timedelta:
    [(due,)] = post.world.admin_sql(
        "SELECT summary_due_at FROM email_choices WHERE user_id = %s", [person.user_id]
    )
    return timedelta(seconds=(due - post.now()).total_seconds() + 60)


def test_eight_in_the_morning_is_the_persons_own() -> None:
    evening = datetime(2026, 12, 29, 7, 44, tzinfo=UTC)  # 13:14 in India
    assert email_alerts.next_summary("Asia/Kolkata", evening) == datetime(2026, 12, 30, 2, 30, tzinfo=UTC)  # fmt: skip
    assert email_alerts.next_summary("America/New_York", evening) == datetime(2026, 12, 29, 13, tzinfo=UTC)  # fmt: skip
    # The clocks change in New York on 8 March 2026: still 08:00 there.
    before = datetime(2026, 3, 7, 14, tzinfo=UTC)
    local = email_alerts.next_summary("America/New_York", before).astimezone(ZoneInfo("America/New_York"))  # fmt: skip
    assert (local.day, local.hour) == (8, 8)


def test_the_summary_says_what_the_accounts_are_worth_and_how_that_changed(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person, daily_summary=True)
    post.portfolios[account] = portfolio(account, "1000000.10")
    assert post.run() == [], "not before eight"
    [first] = post.run(after=at_the_next_summary(post, person))
    assert "Account “Main”" in first and "Value now: 1,000,000.10 INR" in first
    assert "Since your summary" not in first and "Open positions now: 2" in first
    [message] = post.to(person)
    assert message["Subject"].startswith("Your summary of ") and "000" not in message["Subject"]
    assert re.search(r"\d{3}", first.split("\n")[0].replace("202", "")) is None, "no figure in the first line, which a phone shows"  # fmt: skip
    assert post.run(after=timedelta(minutes=5)) == [], "once a day"

    post.portfolios[account] = portfolio(account, "999000.35")
    [second] = post.run(after=at_the_next_summary(post, person))
    assert "INR\n  Since your summary of" in second and ": -999.75 INR" in second


def test_the_summary_counts_the_day_before(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person, daily_summary=True, loss_limit=False)
    wait = at_the_next_summary(post, person)
    zone = ZoneInfo("Asia/Kolkata")
    midnight = (post.now() + wait).astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)  # fmt: skip

    def filled(at: datetime) -> models.EventEnvelope:
        fill = models.Fill.model_validate(
            {
                "fill_id": new_id("fill"), "order_id": new_id("order"), "account_id": account,
                "instrument_id": new_id("instrument"), "venue": "PAPER",
                "venue_execution_id": new_id("fill"), "side": "BUY", "quantity": "1",
                "price": {"amount": "10", "currency": "INR"},
                "fees": {"currency": "INR", "total": "0"}, "executed_at": at, "simulated": True,
            }
        )  # fmt: skip
        return new_event("trade.fill/v1", fill, producer="oms", correlation_id="t", sequence=0,
                         tenant_id=person.tenant_id, event_time=at)  # fmt: skip

    inside = [filled(midnight - timedelta(minutes=1)), filled(midnight - timedelta(hours=24))]
    outside = [filled(midnight), filled(midnight - timedelta(hours=24, minutes=1))]
    assert deliver(post.world, "oms", person.tenant_id, *inside, *outside).status_code == 200
    assert deliver(post.world, "oms", person.tenant_id, *inside).status_code == 200, "sent twice"
    post.portfolios[account] = portfolio(account, "1")
    [text] = post.run(after=wait)
    assert "Simulated trades that day: 2\n" in text


@pytest.mark.req("V3-14.05")
@pytest.mark.parametrize(
    ("fields", "says"),
    [
        ({"sharing_notice": "Not for sharing."}, "may not be sent by email"),
        ({"valuation_complete": False}, "some positions have no price"),
    ],
)
def test_a_value_that_may_not_leave_or_is_not_whole_is_not_in_the_email(post: Post, fields: dict[str, Any], says: str) -> None:  # fmt: skip
    person = post.world.new_workspace("INDIVIDUAL")
    account = open_account(post.world, person)
    post.switch_on(person, daily_summary=True)
    post.portfolios[account] = portfolio(account, "777123", **fields)
    [text] = post.run(after=at_the_next_summary(post, person))
    assert says in text and "777" not in text


def test_a_summary_waits_for_the_ledger_a_while_and_then_goes_without(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    open_account(post.world, person)
    post.switch_on(person, daily_summary=True)
    assert post.run(after=at_the_next_summary(post, person)) == []
    [text] = post.run(after=timedelta(minutes=30))
    assert "could not be read" in text


def test_a_summary_that_is_hours_late_is_left_out(post: Post) -> None:
    person = post.world.new_workspace("INDIVIDUAL")
    post.switch_on(person, daily_summary=True)
    assert post.run(after=at_the_next_summary(post, person) + timedelta(hours=7)) == []
    assert len(post.run(after=at_the_next_summary(post, person))) == 1


def test_the_ledger_is_asked_as_the_service_and_without_own_use_prices(settings: Settings) -> None:
    import httpx
    import jwt

    seen: list[httpx.Request] = []
    account = new_id("account")

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, content=portfolio(account, "5").model_dump_json())

    async def go() -> list[models.Portfolio | None]:
        control = Control(settings)
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://l") as c:  # fmt: skip
            good = await mailer.portfolio_reader(control, c)(new_id("tenant"), account)
        broken = httpx.MockTransport(lambda _: httpx.Response(503))
        async with httpx.AsyncClient(transport=broken, base_url="http://l") as c:
            bad = await mailer.portfolio_reader(control, c)(new_id("tenant"), account)
        await control.close()
        return [good, bad]

    good, bad = asyncio.run(go())
    assert good is not None and good.equity.amount == Decimal(5) and bad is None
    token = seen[0].headers["Authorization"].removeprefix("Bearer ")
    claims = jwt.decode(token, options={"verify_signature": False})
    assert claims["scopes"] == ["service:control"] and claims["actor_type"] == "SERVICE"


# The mail server ------------------------------------------------------------------------------


def certificate(folder: Path, name: str) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """A server's context for ``name``, and a client's that trusts only this certificate."""
    own_key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(UTC)
    made = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(own_key.public_key()).serial_number(1)
        .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(own_key, hashes.SHA256())
    )  # fmt: skip
    file = folder / f"{name}.pem"
    file.write_bytes(
        made.public_bytes(serialization.Encoding.PEM)
        + own_key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )  # fmt: skip
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(file)
    return server, ssl.create_default_context(cafile=str(file))


class MailServer:
    """As much of SMTP as a client needs to hand over one message."""

    def __init__(self, recipient_answer: bytes = b"250 ok") -> None:
        self.commands: list[bytes] = []
        self.messages: list[bytes] = []
        self._answer = recipient_answer

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def say(line: bytes) -> None:
            writer.write(line + b"\r\n")
            await writer.drain()

        try:
            await say(b"220 mail")
            while line := await reader.readline():
                self.commands.append(line.strip())
                word = line[:4].upper()
                if word == b"EHLO":
                    await say(b"250-mail\r\n250 AUTH PLAIN")
                elif word == b"AUTH":
                    await say(b"235 ok")
                elif word == b"RCPT":
                    await say(self._answer)
                elif word == b"DATA":
                    await say(b"354 go")
                    self.messages.append((await reader.readuntil(b"\r\n.\r\n"))[:-5])
                    await say(b"250 taken")
                elif word == b"QUIT":
                    await say(b"221 bye")
                    break
                else:
                    await say(b"250 ok")
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()


def through_the_relay(
    monkeypatch: pytest.MonkeyPatch, settings: Settings, server: MailServer,
    tls: ssl.SSLContext, use: Callable[[Settings], Awaitable[None]],
    allowed: str | None = "smtp.example.com",
) -> None:  # fmt: skip
    """Run ``use`` with settings whose only way out is a real relay to ``server``."""

    async def go() -> None:
        far = await asyncio.start_server(server.serve, "127.0.0.1", 0, ssl=tls)

        async def address(host: str) -> str:
            return "203.0.113.9"

        async def to_far(host: str, port: int, **options: Any) -> Any:
            assert (host, port) == ("203.0.113.9", 465)
            return await OPEN("127.0.0.1", far.sockets[0].getsockname()[1])

        monkeypatch.setattr(relay, "public_address", address)
        monkeypatch.setattr(relay.asyncio, "open_connection", to_far)
        near = await asyncio.start_server(relay.Relay(frozenset(), allowed).serve, "127.0.0.1", 0)
        port = near.sockets[0].getsockname()[1]
        try:
            await use(dataclasses.replace(
                settings, environment="production", provider_relay=f"http://127.0.0.1:{port}", **MAIL
            ))  # fmt: skip
        finally:
            near.close()
            far.close()

    asyncio.run(go())


def a_message() -> EmailMessage:
    message = EmailMessage()
    message["From"], message["To"] = "alerts@example.com", "person@example.com"
    message["Subject"] = "A bot stopped by itself"
    message.set_content("“Trend” stopped.\n")
    return message


@pytest.mark.req("V3-05.12")
def test_a_message_reaches_the_mail_server_through_the_relay(tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    server = MailServer()
    tls, trusting = certificate(tmp_path, "smtp.example.com")

    async def use(outside: Settings) -> None:
        await mailer.smtp_sender(outside, context=trusting)("person@example.com", a_message())

    through_the_relay(monkeypatch, settings, server, tls, use)
    [raw] = server.messages
    got = message_from_bytes(raw, policy=policy.default)
    assert isinstance(got, EmailMessage)
    assert got["Subject"] == "A bot stopped by itself" and "“Trend” stopped." in got.get_content()
    assert any(c.startswith(b"AUTH") for c in server.commands)
    assert b"rcpt TO:<person@example.com>" in server.commands


@pytest.mark.req("V3-05.12")
def test_a_server_with_another_certificate_learns_no_password(tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    server = MailServer()
    tls, _ = certificate(tmp_path, "smtp.example.com")
    _, trusting_another = certificate(tmp_path, "other.example.com")

    async def use(outside: Settings) -> None:
        with pytest.raises(mailer.Unreachable) as told:
            await mailer.smtp_sender(outside, context=trusting_another)("p@example.com", a_message())  # fmt: skip
        assert isinstance(told.value.__cause__, ssl.SSLCertVerificationError)

    through_the_relay(monkeypatch, settings, server, tls, use)
    assert server.commands == []


def test_a_refused_address_is_final_and_a_full_mailbox_is_not(tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    import smtplib

    tls, trusting = certificate(tmp_path, "smtp.example.com")
    for answer, expected in (
        (b"550 no such person@example.com", mailer.Refused),
        (b"452 try later", smtplib.SMTPRecipientsRefused),
    ):

        async def use(outside: Settings, expected: type[Exception] = expected) -> None:
            with pytest.raises(expected) as told:
                await mailer.smtp_sender(outside, context=trusting)("person@example.com", a_message())  # fmt: skip
            if expected is mailer.Refused:
                assert "person@" not in str(told.value)

        through_the_relay(monkeypatch, settings, MailServer(answer), tls, use)


@pytest.mark.req("V3-05.12")
def test_the_relay_passes_one_mail_server_on_one_port(monkeypatch: pytest.MonkeyPatch) -> None:
    wanted = relay.Relay(frozenset({"login.example.com"}), "smtp.example.com")._wanted
    assert wanted(b"CONNECT smtp.example.com:465 HTTP/1.1\r\n\r\n") == ("smtp.example.com", 465)
    assert wanted(b"CONNECT login.example.com:443 HTTP/1.1\r\n\r\n") == ("login.example.com", 443)
    for other in ("smtp.example.com:443", "smtp.example.com:25", "smtp.example.com:587",
                  "login.example.com:465", "mail.example.com:465"):  # fmt: skip
        assert wanted(f"CONNECT {other} HTTP/1.1\r\n\r\n".encode()) is None, other
    assert relay.Relay(frozenset())._wanted(b"CONNECT :465 HTTP/1.1\r\n\r\n") is None
    monkeypatch.setenv("AADHI_SMTP_HOST", "")
    assert relay.mail_host_from_env() is None


@pytest.mark.req("V3-05.12")
def test_outside_development_mail_has_no_way_out_but_the_relay(settings: Settings) -> None:
    server = dataclasses.replace(settings, environment="production", **MAIL)
    assert server.can_send_email is False
    with pytest.raises(RuntimeError):
        mailer.smtp_sender(server)


def test_the_placeholder_is_no_password(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    file = tmp_path / "smtp_password"
    file.write_text("not-set\n")
    for name, value in {
        "AADHI_SMTP_HOST": "smtp.example.com", "AADHI_SMTP_USERNAME": "alerts@example.com",
        "AADHI_SMTP_PASSWORD_FILE": str(file),
    }.items():  # fmt: skip
        monkeypatch.setenv(name, value)
    assert Settings.from_env().can_send_email is False
    file.write_text("a real one\n")
    assert Settings.from_env().can_send_email is True
