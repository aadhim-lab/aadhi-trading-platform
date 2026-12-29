"""Sends the emails of ``email_alerts`` (ADR 0087). Nothing here runs in a request.

One loop makes emails out of what waits, makes the daily summaries that are due, and hands
emails to the mail provider. An email is claimed before it is sent and marked after, so a crash
between the two sends it again and never loses it; both copies have the same Message-ID.

The control service has no route to the internet. The connection goes through the small relay
beside it, which passes the one mail server on its list. TLS runs from here to the provider, so
the relay sees neither the password nor the text.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import smtplib
import socket
import ssl
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from decimal import Decimal
from email.message import EmailMessage
from email.utils import format_datetime, formataddr
from typing import Any, Final
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from aadhi_contracts import models
from aadhi_sdk.db import Connection
from aadhi_sdk.ids import new_id

from aadhi_control import policy
from aadhi_control.context import Control, now_utc
from aadhi_control.email_alerts import CODE_TRIES, KINDS, next_summary
from aadhi_control.settings import Settings

__all__ = ["Mailer", "Refused", "Unreachable", "portfolio_reader", "smtp_sender"]

log = logging.getLogger("aadhi.control.mailer")

SMTP_PORT: Final = 465
RETRY_AFTER: Final = tuple(timedelta(minutes=m) for m in (1, 5, 30, 120))
"""How long to wait after each failed try. After the last one the email is given up."""
CLAIM_FOR: Final = timedelta(minutes=5)
"""How long an email belongs to the process that is sending it. Longer than a send can take."""
TOO_OLD: Final = timedelta(hours=12)
"""Older than this an alert or a summary is not news. It is still in the app."""
GATHER_FOR: Final = timedelta(minutes=1)
PER_WORKSPACE_A_DAY: Final = 100
"""Above this, alerts wait. It protects the mailbox that every workspace shares."""
SUMMARY_PATIENCE: Final = timedelta(minutes=30)
"""How long a summary waits for a ledger that does not answer."""
SUMMARY_TOO_LATE: Final = timedelta(hours=6)

PROVIDER_PAUSE: Final = timedelta(minutes=1)
"""How long nothing is tried after the provider could not be used at all. The other emails keep
their tries, and a code is the first thing sent afterwards."""

Send = Callable[[str, EmailMessage], Awaitable[None]]
"""Hands one message for one address to the provider. Raises ``Refused`` when trying again is
useless, ``Unreachable`` when no other email would leave now either, and anything else when only
this one failed."""
ReadPortfolio = Callable[[str, str], Awaitable[models.Portfolio | None]]


class Refused(Exception):
    """The provider does not take mail for this address."""


class Unreachable(Exception):
    """The provider cannot be reached or does not let this mailbox in. The cause says why."""


# The provider ---------------------------------------------------------------------------------


class _ThroughRelay(smtplib.SMTP_SSL):
    relay: tuple[str, int] | None = None

    def _get_socket(self, host: str, port: int, timeout: float) -> ssl.SSLSocket:
        raw = socket.create_connection(self.relay or (host, port), timeout)
        try:
            if self.relay:
                raw.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\n\r\n".encode("ascii"))
                answer = b""
                while not answer.endswith(b"\r\n\r\n") and len(answer) < 4096:
                    # One byte at a time: what follows the answer already belongs to TLS.
                    byte = raw.recv(1)
                    if not byte:
                        break
                    answer += byte
                if answer.split(b" ", 2)[1:2] != [b"200"]:
                    raise OSError("the relay did not open a way to the mail server")
            return self.context.wrap_socket(raw, server_hostname=host)
        except BaseException:
            raw.close()
            raise


def smtp_sender(settings: Settings, *, port: int = SMTP_PORT, context: ssl.SSLContext | None = None) -> Send:  # fmt: skip
    host, username, password = settings.smtp_host, settings.smtp_username, settings.smtp_password
    if not (host and username and password):
        raise RuntimeError("the mailbox is not configured")
    relay = urlsplit(settings.provider_relay) if settings.provider_relay else None
    if relay is None and not settings.development:
        raise RuntimeError("the control service has no way out but the relay")

    def deliver(address: str, message: EmailMessage) -> None:
        client = _ThroughRelay(timeout=20, context=context or ssl.create_default_context())
        client.relay = (relay.hostname or "", relay.port or 80) if relay else None
        try:
            try:
                client.connect(host, port)
                client.login(username, password)
            except OSError as error:  # what smtplib raises is one too
                raise Unreachable from error
            try:
                client.send_message(message, from_addr=settings.smtp_from, to_addrs=[address])
            except smtplib.SMTPRecipientsRefused as error:
                code = next(iter(error.recipients.values()))[0]
                if 500 <= code < 600:
                    raise Refused(f"refused with {code}") from error
                raise
            except (TimeoutError, smtplib.SMTPServerDisconnected) as error:
                raise Unreachable from error
            with contextlib.suppress(OSError, smtplib.SMTPException):
                client.quit()
        finally:
            client.close()

    async def send(address: str, message: EmailMessage) -> None:
        await asyncio.to_thread(deliver, address, message)

    return send


def portfolio_reader(control: Control, client: httpx.AsyncClient) -> ReadPortfolio:
    """Asks the ledger what an account is worth, as this service and not as a person. The token
    carries no permission for own-use prices, so no figure can come from them (ADR 0044)."""

    async def read(tenant_id: str, account_id: str) -> models.Portfolio | None:
        try:
            answer = await client.get(
                f"/v1/accounts/{account_id}/portfolio",
                headers={"Authorization": f"Bearer {control.own_token(tenant_id)}"},
            )
            if answer.status_code != 200:
                return None
            return models.Portfolio.model_validate(answer.json())
        except (httpx.HTTPError, ValueError):
            return None

    return read


# The loop -------------------------------------------------------------------------------------


class Mailer:
    def __init__(
        self,
        control: Control,
        send: Send,
        read_portfolio: ReadPortfolio,
        *,
        clock: Callable[[], datetime] = now_utc,
    ) -> None:
        self._control = control
        self._send = send
        self._portfolio = read_portfolio
        self._clock = clock
        self._pause_until: datetime | None = None
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def _run(self) -> None:
        summaries_at = self._clock()
        while True:
            # Each step on its own: a summary that fails must not hold back an alert.
            steps = [self.gather, self.deliver]
            if self._clock() >= summaries_at:
                steps.insert(0, self.summarise)
                summaries_at = self._clock() + timedelta(minutes=1)
            for step in steps:
                try:
                    await step()
                except Exception:
                    log.exception("a pass of the mailer failed")
            await asyncio.sleep(5)

    async def _find(self, query: str, *values: Any) -> list[dict[str, Any]]:
        """What is due, in every workspace. Reads only; see migration 0012."""
        async with self._control.db.no_tenant() as conn:
            await conn.execute("SELECT set_config('app.mailer', 'on', true)")
            return await (await conn.execute(query, values)).fetchall()

    # Alerts ----------------------------------------------------------------------------------

    async def gather(self) -> int:
        """Make one email of all that waits for a person. The more they had today, the longer
        the next one gathers, so a bad day makes a few emails and not a hundred."""
        now, made = self._clock(), 0
        for waiting in await self._find(
            "SELECT tenant_id, user_id FROM email_items WHERE gathered_at IS NULL "
            "GROUP BY tenant_id, user_id HAVING min(created_at) <= %s "
            "ORDER BY min(created_at) LIMIT 200",
            now - GATHER_FOR,
        ):
            async with self._control.db.tenant(waiting["tenant_id"]) as conn:
                made += await self._gather_one(conn, waiting["tenant_id"], waiting["user_id"], now)
        return made

    async def _gather_one(
        self, conn: Connection, tenant_id: str, user_id: str, now: datetime
    ) -> bool:
        person = await _recipient(conn, user_id, lock=True)
        if person is None:
            await conn.execute(
                "DELETE FROM email_items WHERE user_id = %s AND gathered_at IS NULL", [user_id]
            )
            return False
        had = await (
            await conn.execute(
                "SELECT count(*) AS workspace, count(*) FILTER (WHERE user_id = %(user)s) AS own, "
                "max(created_at) FILTER (WHERE user_id = %(user)s) AS last "
                "FROM emails WHERE kind = 'ALERTS' AND created_at > %(since)s",
                {"user": user_id, "since": now - timedelta(days=1)},
            )
        ).fetchone()
        if had is None or had["workspace"] >= PER_WORKSPACE_A_DAY:
            return False
        gap = timedelta(minutes=1 if had["own"] < 3 else 10 if had["own"] < 10 else 60)
        if had["last"] is not None and had["last"] + gap > now:
            return False
        items = await (
            await conn.execute(
                "UPDATE email_items SET gathered_at = %s WHERE user_id = %s "
                "AND gathered_at IS NULL RETURNING *",
                [now, user_id],
            )
        ).fetchall()
        fresh = [i for i in items if i["created_at"] > now - TOO_OLD]
        told = [i["item"] for i in await _still_told(conn, person, fresh)]
        if told:
            email_id = await self._store(conn, tenant_id, user_id, "ALERTS", now)
            await conn.execute(
                "UPDATE email_items SET email_id = %s WHERE item = ANY(%s)", [email_id, told]
            )
        await conn.execute(
            "DELETE FROM email_items WHERE user_id = %s AND gathered_at IS NOT NULL "
            "AND email_id IS NULL",
            [user_id],
        )
        return bool(told)

    # Daily summary ---------------------------------------------------------------------------

    async def summarise(self) -> int:
        now, made = self._clock(), 0
        for due in await self._find(
            "SELECT tenant_id, user_id, summary_due_at FROM email_choices "
            "WHERE summary_due_at <= %s ORDER BY summary_due_at LIMIT 200",
            now,
        ):
            made += await self._summarise_one(
                due["tenant_id"], due["user_id"], due["summary_due_at"], now
            )
        return made

    async def _summarise_one(
        self, tenant_id: str, user_id: str, due: datetime, now: datetime
    ) -> bool:
        async with self._control.db.tenant(tenant_id) as conn:
            person = await _recipient(conn, user_id)
            accounts = await _paper_accounts(conn, person) if person else []
        late = now - due
        portfolios: dict[str, models.Portfolio | None] = {}
        if person and late < SUMMARY_TOO_LATE:
            for account in accounts:
                portfolios[account["account_id"]] = await self._portfolio(
                    tenant_id, account["account_id"]
                )
            if None in portfolios.values() and late < SUMMARY_PATIENCE:
                return False
        async with self._control.db.tenant(tenant_id) as conn:
            person = await _recipient(conn, user_id, lock=True)
            if person is not None and person["summary_due_at"] != due:
                return False  # another process made it, or the person changed their choice
            await conn.execute(
                "UPDATE email_choices SET summary_due_at = %s WHERE user_id = %s",
                [next_summary(person["time_zone"], now) if person else None, user_id],
            )
            if person is None or late >= SUMMARY_TOO_LATE:
                return False
            zone = ZoneInfo(person["time_zone"])
            today = due.astimezone(zone).date()
            start = datetime.combine(today - timedelta(days=1), datetime.min.time(), tzinfo=zone)
            end = datetime.combine(today, datetime.min.time(), tzinfo=zone)
            parts = [
                f"Your summary of {start:%A}, {_day(start)}. All trading here is simulated and no "
                "real money is involved."
            ]
            for account in accounts:
                parts.append(
                    await self._about_account(
                        conn, tenant_id, user_id, account, portfolios[account["account_id"]],
                        start, end, zone, now,
                    )
                )  # fmt: skip
            if not accounts:
                parts.append("You have no simulated account yet.")
            prices = await _count(
                conn, "SELECT count(*) AS n FROM price_notices WHERE user_id = %s "
                "AND last_at >= %s AND last_at < %s", user_id, start, end,
            )  # fmt: skip
            parts.append(f"Your price alerts that were reached: {prices}")
            await self._store(
                conn, tenant_id, user_id, "SUMMARY", now, f"Your summary of {_day(start)}",
                self._letter("\n\n".join(parts), "/"), [a["account_id"] for a in accounts],
            )  # fmt: skip
        return True

    async def _about_account(
        self, conn: Connection, tenant_id: str, user_id: str, account: dict[str, Any],
        portfolio: models.Portfolio | None, start: datetime, end: datetime, zone: ZoneInfo,
        now: datetime,
    ) -> str:  # fmt: skip
        account_id = account["account_id"]
        lines = [f"Account “{account['name']}”"]
        if portfolio is None:
            lines.append("  Its value could not be read this morning.")
        elif portfolio.sharing_notice:
            lines.append(
                "  Its value is only in the app: it comes from exchange prices that may not be "
                "sent by email."
            )
        elif not portfolio.valuation_complete:
            lines.append("  Its value is only in the app: some positions have no price now.")
        else:
            worth = portfolio.equity
            before = await (
                await conn.execute(
                    "SELECT * FROM summary_values WHERE user_id = %s AND account_id = %s",
                    [user_id, account_id],
                )
            ).fetchone()
            lines.append(f"  Value now: {_amount(worth.amount)} {worth.currency}")
            if before is not None and before["currency"] == worth.currency:
                change = worth.amount - before["amount"]
                lines.append(
                    f"  Since your summary of {_moment(before['taken_at'], zone)}: "
                    f"{'+' if change > 0 else ''}{_amount(change)} {worth.currency}"
                )
            await conn.execute(
                """
                INSERT INTO summary_values
                  (tenant_id, user_id, account_id, amount, currency, taken_at)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (tenant_id, user_id, account_id) DO UPDATE
                  SET amount = excluded.amount, currency = excluded.currency,
                      taken_at = excluded.taken_at
                """,
                [tenant_id, user_id, account_id, worth.amount, worth.currency, now],
            )
        if portfolio is not None and portfolio.open_positions is not None:
            lines.append(f"  Open positions now: {portfolio.open_positions}")
        fills = await _count(
            conn, "SELECT coalesce(sum(fills), 0) AS n FROM account_fills WHERE account_id = %s "
            "AND quarter >= %s AND quarter < %s", account_id, start, end,
        )  # fmt: skip
        stopped = await _count(
            conn, "SELECT count(*) AS n FROM account_notices WHERE account_id = %s "
            "AND kind = 'BOT_STOPPED' AND resolved_at IS NULL", account_id,
        )  # fmt: skip
        limits = await _count(
            conn, "SELECT count(*) AS n FROM account_notices WHERE account_id = %s "
            "AND kind <> 'BOT_STOPPED' AND first_at >= %s AND first_at < %s",
            account_id, start, end,
        )  # fmt: skip
        lines += [
            f"  Simulated trades that day: {fills}",
            f"  Loss limits reached that day: {limits}",
            f"  Bots that stopped by themselves and wait for you: {stopped}",
        ]
        return "\n".join(lines)

    # Sending ---------------------------------------------------------------------------------

    async def _store(
        self, conn: Connection, tenant_id: str, user_id: str, kind: str, now: datetime,
        subject: str | None = None, body: str | None = None, account_ids: Sequence[str] = (),
    ) -> str:  # fmt: skip
        email_id = new_id("email")
        await conn.execute(
            "INSERT INTO emails (email_id, tenant_id, user_id, kind, subject, body, account_ids, "
            "created_at, next_try_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            [email_id, tenant_id, user_id, kind, subject, body, list(account_ids), now, now],
        )
        return email_id

    def _letter(self, text: str, page: str) -> str:
        web = self._control.settings.web_url or self._control.brand().domain
        return (
            f"{text}\n\nOpen the app: {web}{page}\n\n--\n"
            f"Simulated trading. Not investment advice.\n"
            f"You get this because you switched it on. Switch it off: {web}/settings\n"
        )

    async def _content(
        self, conn: Connection, email: dict[str, Any], person: dict[str, Any], now: datetime
    ) -> tuple[str, str] | None:
        """Subject and text, by what holds as the email leaves and not when it was made. None:
        there is nothing left to tell."""
        if email["kind"] == "CODE":
            works = (
                email["code_hash"] == person["code_hash"]
                and person["code_tries"] < CODE_TRIES
                and person["code_expires_at"] > now
            )
            return (email["subject"], email["body"]) if works else None
        if person["confirmed_email"] != person["email"]:
            return None
        if email["kind"] == "SUMMARY":
            seen = await _sees(conn, person)
            wanted = person["daily_summary"] and all(seen(a) for a in email["account_ids"])
            return (email["subject"], email["body"]) if wanted else None
        items = await (
            await conn.execute(
                "SELECT * FROM email_items WHERE email_id = %s ORDER BY item", [email["email_id"]]
            )
        ).fetchall()
        told = await _still_told(conn, person, items)
        if not told:
            return None
        zone = ZoneInfo(person["time_zone"])
        lines = [
            f"{i['title']}\n{i['detail']}\n{_moment(i['happened_at'], zone)}" for i in told[:50]
        ]
        if len(told) > 50:
            lines.append(f"And {len(told) - 50} more, which you find in the app.")
        subject = told[0]["title"] if len(told) == 1 else f"{len(told)} alerts"
        return subject, self._letter("\n\n".join(lines), "/alerts")

    async def deliver(self) -> int:
        """Send what is due, codes first and then the oldest, one at a time. When the provider
        cannot be used the pass ends, so that nothing waits behind a row of timeouts."""
        now, sent = self._clock(), 0
        if self._pause_until is not None and now < self._pause_until:
            return 0
        self._pause_until = None
        for due in await self._find(
            "SELECT tenant_id, email_id FROM emails WHERE sent_at IS NULL "
            "AND given_up_at IS NULL AND next_try_at <= %s "
            "ORDER BY kind = 'CODE' DESC, created_at LIMIT 50",
            now,
        ):
            sent += await self._deliver_one(due["tenant_id"], due["email_id"])
            if self._pause_until is not None:
                break
        return sent

    async def _deliver_one(self, tenant_id: str, email_id: str) -> bool:
        now = self._clock()  # not the start of the pass, which can be long ago
        async with self._control.db.tenant(tenant_id) as conn:
            await conn.execute(
                "DELETE FROM emails WHERE created_at < %s", [now - timedelta(days=30)]
            )
            await conn.execute(
                "DELETE FROM email_items WHERE created_at < %s", [now - timedelta(days=30)]
            )
            row = await (
                await conn.execute(
                    "UPDATE emails SET tries = tries + 1, next_try_at = %s WHERE email_id = %s "
                    "AND sent_at IS NULL AND given_up_at IS NULL AND next_try_at <= %s RETURNING *",
                    [now + CLAIM_FOR, email_id, now],
                )
            ).fetchone()
            if row is None:
                return False
            person = await _person(conn, row["user_id"])
            content = None
            if person is not None and row["created_at"] >= now - TOO_OLD:
                content = await self._content(conn, row, person, now)
            if person is None or content is None:
                await _finish(conn, email_id, "given_up_at", now)
                return False
        problem: str | None = None
        final = False
        try:
            await self._send(person["email"], self._message(row, person["email"], *content))
        except Refused as error:
            problem, final = str(error), True
        except Unreachable as error:
            problem = type(error.__cause__ or error).__name__
            self._pause_until = self._clock() + PROVIDER_PAUSE
        except Exception as error:
            # The type only: what a mail server answers can hold the person's address.
            problem = type(error).__name__
        now = self._clock()
        async with self._control.db.tenant(tenant_id) as conn:
            if problem is None:
                await _finish(conn, email_id, "sent_at", now)
                return True
            if final or row["tries"] > len(RETRY_AFTER):
                log.error("an email was given up", extra={"fields": {"email_id": email_id, "problem": problem}})  # fmt: skip
                await _finish(conn, email_id, "given_up_at", now)
            else:
                log.warning("an email was not sent; it is tried again", extra={"fields": {"email_id": email_id, "problem": problem}})  # fmt: skip
                await conn.execute(
                    "UPDATE emails SET next_try_at = %s WHERE email_id = %s",
                    [now + RETRY_AFTER[row["tries"] - 1], email_id],
                )
        return False

    def _message(self, row: dict[str, Any], address: str, subject: str, body: str) -> EmailMessage:
        name = self._control.brand().product_name
        sender = self._control.settings.smtp_from or ""
        message = EmailMessage()
        message["From"] = formataddr((name, sender))
        message["To"] = address
        message["Subject"] = f"{subject} · {name}"
        message["Date"] = format_datetime(row["created_at"])
        message["Message-ID"] = f"<{row['email_id']}@{sender.rpartition('@')[2]}>"
        message["Auto-Submitted"] = "auto-generated"
        message.set_content(body)
        return message


async def _finish(conn: Connection, email_id: str, column: str, now: datetime) -> None:
    await conn.execute(
        f"UPDATE emails SET {column} = %s, body = NULL WHERE email_id = %s",  # noqa: S608
        [now, email_id],
    )
    await conn.execute(
        "UPDATE email_items SET title = '', detail = '' WHERE email_id = %s", [email_id]
    )


async def _person(conn: Connection, user_id: str, *, lock: bool = False) -> dict[str, Any] | None:
    return await (
        await conn.execute(
            "SELECT c.*, u.email, m.roles FROM email_choices c "  # noqa: S608 - fixed text
            "JOIN memberships m USING (tenant_id, user_id) JOIN users u USING (user_id) "
            "WHERE c.user_id = %s AND m.status = 'ACTIVE' AND u.status = 'ACTIVE'"
            + (" FOR UPDATE OF c" if lock else ""),
            [user_id],
        )
    ).fetchone()


async def _recipient(
    conn: Connection, user_id: str, *, lock: bool = False
) -> dict[str, Any] | None:
    """The person, if they are still a member and their address is confirmed."""
    person = await _person(conn, user_id, lock=lock)
    return person if person and person["confirmed_email"] == person["email"] else None


def _oversees(person: dict[str, Any]) -> bool:
    return not policy.ACCOUNT_OVERSEERS.isdisjoint(models.Role(r) for r in person["roles"])


async def _sees(conn: Connection, person: dict[str, Any]) -> Callable[[str], bool]:
    """Which accounts the person may see at this moment, by the same rule as the app."""
    if _oversees(person):
        return lambda _: True
    rows = await (
        await conn.execute(
            "SELECT account_id FROM membership_accounts WHERE user_id = %s", [person["user_id"]]
        )
    ).fetchall()
    return {row["account_id"] for row in rows}.__contains__


async def _still_told(
    conn: Connection, person: dict[str, Any], items: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The items whose kind is still on and whose account the person may still see."""
    seen = await _sees(conn, person)
    return [
        i for i in items
        if person[KINDS[i["kind"]]] and (i["account_id"] is None or seen(i["account_id"]))
    ]  # fmt: skip


async def _paper_accounts(conn: Connection, person: dict[str, Any]) -> list[dict[str, Any]]:
    """The simulated accounts the person may see, by the same rule as the list of accounts."""
    return await (
        await conn.execute(
            "SELECT a.account_id, a.name FROM accounts a WHERE a.kind = 'PAPER' "
            "AND a.status = 'ACTIVE' AND (%s OR EXISTS (SELECT 1 FROM membership_accounts ma "
            "WHERE ma.account_id = a.account_id AND ma.user_id = %s)) "
            "ORDER BY a.created_at LIMIT 20",
            [_oversees(person), person["user_id"]],
        )
    ).fetchall()


async def _count(conn: Connection, query: str, *values: Any) -> int:
    row = await (await conn.execute(query, values)).fetchone()
    return int(row["n"]) if row else 0


def _day(at: datetime) -> str:
    return f"{at.day} {at:%B %Y}"


def _moment(at: datetime, zone: ZoneInfo) -> str:
    local = at.astimezone(zone)
    return f"{_day(local)}, {local:%H:%M} ({zone.key})"


def _amount(value: Decimal) -> str:
    return f"{value:,.2f}"
