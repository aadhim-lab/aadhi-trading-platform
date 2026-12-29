"""The load of the closed beta on one server, measured from the outside (AT-10.01).

It signs in ``--people`` people of one new workspace, keeps the trading screen of a quarter
of them open (the same reads as the web app, as often, and the live connection), places
simulated orders and stops accounts, all at the same time and through the public address, so
that the edge and its encryption are measured too. Then it checks that nothing was lost.

It needs a new workspace whose first person has not joined yet, and it leaves that workspace
behind: records cannot be deleted. So it runs on empty volumes, never beside real data
(docs/adr/0043-load-of-the-closed-beta.md).

    AADHI_LOAD_URL          the API, for example https://api.example.com
    AADHI_LOAD_EMAIL        the first person's address
    AADHI_LOAD_INVITATION   the invitation create-workspace printed
    AADHI_LOAD_CA           a certificate authority to trust as well, when it is a local one

It prints one JSON object with what it measured on standard output and its progress on
standard error, never a secret. It ends with 0 when every target was met, otherwise 1. It
stops by itself when more than 1% of the requests fail, when less than 10% of the machine's
memory is available, or when its time is over.

It needs only what the image of the control service holds.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextlib
import json
import math
import os
import random
import secrets
import ssl
import sys
import time
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
import websockets
from aadhi_contracts import operations
from aadhi_control import security
from aadhi_sdk.money import Rounding, quantize_to_step

OPERATIONS = {operation.operation_id: operation for operation in operations.OPERATIONS}

READ_P95_MS = 300  # V3-17.05
RISK_P95_MS = 50  # V3-17.06
ROUTER_P95_MS = 150  # V3-17.07
HALT_P99_MS = 1000  # V3-17.09
FAILED_PCT = 0.1  # V3-17.03: 99.9% of requests succeed
STOP_FAILED_PCT = 1.0
STOP_MEMORY_PCT = 10.0

OPEN_SCREENS = 0.25
"""The part of the people whose app is open in front of them. An app in the background asks
for nothing."""
HALTED_ACCOUNTS = 10
"""One is stopped every second, in turn. A small workspace has fewer, so that half its
accounts can still trade."""
MOST_LOSING_TRADES = 20  # the highest pause a risk policy may set
MOST_UNFILLED_ORDERS = 60  # of an account in one instrument within an hour, for everybody
SCREEN_TURN_SECONDS = 60


class Stopped(Exception):
    """The run ended itself, for the reason given."""


class Never(Stopped):
    """Something that had to follow did not come."""


def halted_accounts(people: int) -> int:
    return min(HALTED_ACCOUNTS, people // 4)


def refused_by_a_limit(people: int, seconds: float, orders: float) -> str | None:
    """Why risk would rightly refuse orders of this load, or ``None``. Buying and selling in
    turn loses the spread each time, and an order cancelled by a stop is never filled. Both are
    counted per account, so a long run needs enough accounts: past them it would measure the
    limits and not the server."""
    halted = halted_accounts(people)
    if math.ceil(seconds * orders / (people // 2 - halted) / 2) >= MOST_LOSING_TRADES:
        return f"an account would come to {MOST_LOSING_TRADES} losing trades in a row"
    if math.ceil(seconds / halted) >= MOST_UNFILLED_ORDERS:
        return f"an account would come to {MOST_UNFILLED_ORDERS} unfilled orders in an hour"
    return None


def say(text: str) -> None:
    sys.stderr.write(f"{datetime.now(UTC):%H:%M:%S} {text}\n")
    sys.stderr.flush()


def percentile(taken: Sequence[float], part: float) -> float:
    """The nearest-rank percentile: a time that was really measured, never a mix of two."""
    return sorted(taken)[math.ceil(len(taken) * part) - 1]


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


def available_memory_pct() -> float:
    """Of the whole machine, also inside a container without a limit of its own."""
    lines = (line.split() for line in Path("/proc/meminfo").read_text().splitlines())
    kib = {parts[0].rstrip(":"): int(parts[1]) for parts in lines}
    return 100 * kib["MemAvailable"] / kib["MemTotal"]


@dataclass(eq=False)
class Book:
    """A practice account. Two colleagues share one: a workspace has at most fifty."""

    account: str
    side: str = "BUY"
    busy: asyncio.Lock = field(default_factory=asyncio.Lock)


@dataclass
class Person:
    email: str
    token: str = ""
    refresh_token: str = ""
    totp_secret: str = ""
    last_step: int = 0
    book: Book = field(default_factory=lambda: Book(""))
    refreshing: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def account(self) -> str:
        return self.book.account


@dataclass
class Load:
    url: str
    http: httpx.AsyncClient
    tls: ssl.SSLContext | None
    deadline: float
    password: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    measuring: bool = False
    taken: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    failed: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    orders: list[tuple[Person, dict[str, Any]]] = field(default_factory=list)
    halted_ms: list[float] = field(default_factory=list)
    risk_ms: list[float] = field(default_factory=list)
    router_ms: list[float] = field(default_factory=list)
    lost: list[str] = field(default_factory=list)
    hints: int = 0
    dropped: int = 0
    least_memory: float = 100.0

    # -- requests --------------------------------------------------------------------

    async def ask(
        self, operation_id: str, who: Person | None, *, body: Any = None,
        params: dict[str, str] | None = None, headers: dict[str, str] | None = None, **path: str,
    ) -> httpx.Response:  # fmt: skip
        operation = OPERATIONS[operation_id]
        sent = dict(headers or {})
        if who is not None:
            sent["Authorization"] = f"Bearer {who.token}"
        if operation.idempotency_key:
            sent["Idempotency-Key"] = f"load-{secrets.token_hex(12)}"
        return await self.http.request(
            operation.method, operation.path.format(**path), params=params, json=body, headers=sent
        )

    async def call(self, operation_id: str, who: Person | None, **kwargs: Any) -> Any:
        """Ask, count and time it. A failed request is counted, and ends what it was part of."""
        started = time.perf_counter()
        try:
            response = await self.ask(operation_id, who, **kwargs)
            why = "" if response.is_success else str(response.status_code)
        except httpx.HTTPError as exc:
            response, why = None, type(exc).__name__
        if self.measuring:
            self.taken[operation_id].append(time.perf_counter() - started)
            if why:
                self.failed[f"{operation_id} {why}"] += 1
        if why or response is None:
            raise Stopped(f"{operation_id} was answered with {why}")
        return response.json() if response.content else None

    async def until(self, what: str, ready: Callable[[], Awaitable[Any]], seconds: float = 60) -> Any:  # fmt: skip
        """Events travel between the services, so what was just made is not everywhere at once."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if found := await ready():
                return found
            await asyncio.sleep(0.5)
        raise Never(f"{what} did not happen within {seconds:g} seconds")

    # -- people ----------------------------------------------------------------------

    async def code(self, person: Person) -> str:
        """The authenticator's next code. Each is accepted once, so a second one is waited for."""
        period = security.TOTP_PERIOD_SECONDS
        while (step := int(time.time() // period)) <= person.last_step:
            await asyncio.sleep(1)
        person.last_step = step
        raw = person.totp_secret
        return security.totp_code(base64.b32decode(raw + "=" * (-len(raw) % 8)), step)

    async def join(self, email: str, invitation: str) -> Person:
        person = Person(email)
        joining = {"invitation_token": invitation, "display_name": "Load test"}
        await self.call("acceptInvitation", None, body={**joining, "password": self.password})
        first = await self.call("signIn", None, body={"email": email, "password": self.password})
        mfa = {"mfa_token": first["mfa_token"]}
        person.totp_secret = (await self.call("startTotpEnrolment", None, body=mfa))["secret"]
        done = await self.call(
            "confirmTotpEnrolment", None, body={**mfa, "code": await self.code(person)}
        )
        self.keep(person, done["tokens"])
        return person

    @staticmethod
    def keep(person: Person, tokens: dict[str, Any]) -> None:
        person.token, person.refresh_token = tokens["access_token"], tokens["refresh_token"]

    async def refresh(self, person: Person) -> None:
        async with person.refreshing:
            self.keep(person, await self.call("refreshSession", None, body={"refresh_token": person.refresh_token}))  # fmt: skip

    async def sign_in(self, person: Person) -> None:
        """Again, because a change of what somebody may see ends their sessions."""
        body = {"email": person.email, "password": self.password}
        first = await self.call("signIn", None, body=body)
        body = {"mfa_token": first["mfa_token"], "code": await self.code(person)}
        self.keep(person, await self.call("verifyMfa", None, body=body))

    async def step_up(self, person: Person) -> None:
        await self.call("stepUp", person, body={"code": await self.code(person)})

    async def invite(self, admin: Person, role: str) -> Person:
        email = f"load-{secrets.token_hex(6)}@example.com"
        made = await self.call("createInvitation", admin, body={"email": email, "roles": [role]})
        return await self.join(email, made["invitation_token"])

    async def colleagues(self, admin: Person, officer: Person) -> tuple[Person, Person]:
        """Two people and their practice account, with simulated cash and limits."""
        person = await self.invite(admin, "PORTFOLIO_MANAGER")
        rupees = {"currency": "INR"}
        made = await self.call(
            "createAccount", person,
            body={"name": f"Load {secrets.token_hex(4)}", "kind": "PAPER", "base_currency": "INR",
                  "starting_cash": {"amount": "500000.00", **rupees}},
        )  # fmt: skip
        other = await self.invite(admin, "PORTFOLIO_MANAGER")
        person.book = other.book = Book(made["account_id"])
        shared = {"account_ids": [person.account]}
        found = await self.call("listMembers", admin, params={"limit": "200"})
        [user_id] = [
            m["user"]["user_id"] for m in found["items"] if m["user"]["email"] == other.email
        ]
        await self.call("replaceMemberAccounts", admin, user_id=user_id, body=shared)
        await self.refresh(person)  # the account is in the next token
        limits = {
            "max_order_notional": {"amount": "100000", **rupees},
            "max_position_notional": {"amount": "200000", **rupees},
            "max_gross_exposure": {"amount": "500000", **rupees},
            "max_concentration_pct": "100", "max_leverage": "1", "max_orders_per_minute": 600,
            "max_daily_loss": {"amount": "20000", **rupees}, "max_drawdown_pct": "20",
            "max_losing_streak": MOST_LOSING_TRADES,
        }  # fmt: skip
        await self.call(
            "updateRiskPolicy", officer, account_id=person.account, body=limits,
            headers={"If-Match": '"0"'},
        )  # fmt: skip

        async def funded() -> bool:
            seen = await self.ask("getPortfolio", person, account_id=person.account)
            cash = seen.json()["cash"] if seen.is_success else []
            return any(Decimal(c["amount"]) > 0 for c in cash)

        await self.until("the starting cash of an account", funded)
        return person, other

    # -- what they do ----------------------------------------------------------------

    async def screen(self, person: Person, instrument: str, seconds: float) -> None:
        """The trading screen of the web app: what it reads, and how often (queries.ts)."""
        account = person.account
        some = {"account_id": account, "limit": "100"}
        live: list[tuple[str, float, dict[str, Any]]] = [
            ("getPortfolio", 10, {"account_id": account}),
            ("listOrders", 10, {"params": some}),
            ("listBots", 10, {"params": some}),
            ("listHalts", 10, {"params": {"limit": "100"}}),
            ("listRiskEvents", 10, {"params": {**some, "limit": "20"}}),
            ("listPositions", 10, {"account_id": account, "params": {"limit": "100"}}),
            ("getQuotes", 5, {"params": {"instrument_ids": instrument}}),
        ]
        end = time.monotonic() + seconds

        async def follow(name: str, every: float, asked: dict[str, Any]) -> None:
            await asyncio.sleep(random.uniform(0, every))  # noqa: S311  people do not start together
            while time.monotonic() < end:
                with contextlib.suppress(Stopped):  # counted; the app asks again later too
                    await self.call(name, person, **asked)
                await asyncio.sleep(every)

        listening = asyncio.create_task(self.listen(person))
        try:
            await asyncio.gather(*(follow(*one) for one in live))
        finally:
            listening.cancel()
            await asyncio.gather(listening, return_exceptions=True)

    async def listen(self, person: Person) -> None:
        """The live connection, open for as long as the screen is."""
        try:
            ticket = (await self.call("createStreamTicket", person))["ticket"]
            address = f"{self.url.replace('http', 'ws', 1)}/v1/stream?ticket={ticket}"
            async with websockets.connect(address, ssl=self.tls) as socket:
                async for _ in socket:
                    self.hints += 1
            self.dropped += 1
        except (Stopped, OSError, websockets.WebSocketException):
            self.dropped += 1

    async def order(self, person: Person, instrument: dict[str, Any], **fields: Any) -> dict[str, Any]:  # fmt: skip
        placed: dict[str, Any] = await self.call(
            "submitOrder", person,
            body={"account_id": person.account, "instrument_id": instrument["instrument_id"],
                  "side": "BUY", "type": "MARKET", "quantity": instrument["min_quantity"],
                  "time_in_force": "DAY", "client_order_id": f"load-{secrets.token_hex(8)}", **fields},
        )  # fmt: skip
        self.orders.append((person, placed))
        return placed

    async def trade(self, person: Person, instrument: dict[str, Any]) -> None:
        book = person.book
        async with book.busy:  # one after the other in an account, bought and sold in turn
            with contextlib.suppress(Stopped):
                placed = await self.order(person, instrument, side=book.side)
                if placed["state"] != "FILLED":
                    self.failed[f"order {placed['state']} {placed.get('reason_codes')}"] += 1
                book.side = "SELL" if book.side == "BUY" else "BUY"

    async def halt(self, person: Person, officer: Person, instrument: dict[str, Any]) -> None:
        """Stop an account that has an order waiting at the venue, and lift the stop again."""
        try:
            quotes = await self.call("getQuotes", person, params={"instrument_ids": instrument["instrument_id"]})  # fmt: skip
            far_below = quantize_to_step(
                Decimal(quotes["items"][0]["bid"]) * Decimal("0.97"),
                Decimal(instrument["tick_size"]), Rounding.FLOOR,
            )  # fmt: skip
            order = await self.order(person, instrument, type="LIMIT", limit_price=str(far_below))
            if order["state"] != "WORKING":
                self.failed[f"resting order {order['state']} {order.get('reason_codes')}"] += 1
                return
            await asyncio.sleep(random.random())  # noqa: S311  at any moment of the worker's round
            stop = {"scope": "ACCOUNT", "scope_id": person.account, "reason": "Load test"}
            halt = await self.call("createHalt", officer, body=stop)

            async def ended() -> Any:
                seen = await self.call("getOrder", person, order_id=order["order_id"])
                return seen if seen["state"] == "CANCELED" else None

            seen = await self.until("the cancel after a stop", ended, 30)
            self.halted_ms.append(1000 * (moment(seen["updated_at"]) - moment(halt["created_at"])).total_seconds())  # fmt: skip
            lift = {"approval_note": "Load test", "reconciliation_confirmed": True}

            async def lifted() -> bool:
                return (await self.ask("resumeHalt", officer, halt_id=halt["halt_id"], body=lift)).is_success  # fmt: skip

            await self.until("lifting a stop", lifted, 30)
        except Never as exc:
            self.lost.append(str(exc))
        except Stopped:  # a failed request, already counted
            pass

    # -- the run ---------------------------------------------------------------------

    async def watch(self) -> None:
        """Ends the run at once when it does harm or takes too long."""
        while True:
            self.least_memory = min(self.least_memory, free := available_memory_pct())
            asked, failed = sum(map(len, self.taken.values())), sum(self.failed.values())
            if free < STOP_MEMORY_PCT:
                raise Stopped(f"only {free:.0f}% of the memory was available")
            if asked >= 200 and 100 * failed / asked > STOP_FAILED_PCT:
                raise Stopped(f"{failed} of {asked} requests failed: {dict(self.failed)}")
            if time.monotonic() > self.deadline:
                raise Stopped("the time was over")
            await asyncio.sleep(1)

    async def people(self, number: int, admin: Person) -> tuple[Person, list[Person]]:
        await self.step_up(admin)
        officer = await self.invite(admin, "RISK_OFFICER")
        at_once = asyncio.Semaphore(4)

        async def two() -> tuple[Person, Person]:
            async with at_once:
                return await self.colleagues(admin, officer)

        pairs = await asyncio.gather(*(two() for _ in range(number // 2)))
        await asyncio.gather(*(self.sign_in(second) for _, second in pairs))
        return officer, [first for first, _ in pairs] + [second for _, second in pairs]

    async def run(self, invitation: str, email: str, *, people: int, seconds: float, orders: float) -> None:  # fmt: skip
        say(f"{people} people join, each with a practice account")
        admin = await self.join(email, invitation)
        officer, everybody = await self.people(people, admin)
        found = await self.call("listInstruments", everybody[0], params={"q": "BTCINR", "venue": "SIM"})  # fmt: skip
        instrument = found["items"][0]  # its market never closes
        halted = everybody[: halted_accounts(people)]
        traders = [p for p in everybody if p.book not in [h.book for h in halted]]
        screens = max(1, round(people * OPEN_SCREENS))
        say(
            f"measuring for {seconds:g} seconds: {screens} open screens, {orders:g} orders a second"
        )
        self.measuring = True
        started = time.monotonic()
        jobs: set[asyncio.Task[None]] = set()

        def begin(job: Any) -> None:
            task = asyncio.create_task(job)
            jobs.add(task)

        async def watching_screens() -> None:
            for turn in range(math.ceil(seconds / SCREEN_TURN_SECONDS)):
                left = min(SCREEN_TURN_SECONDS, seconds - turn * SCREEN_TURN_SECONDS)
                now = [everybody[(turn * screens + n) % people] for n in range(screens)]
                say(f"{sum(map(len, self.taken.values()))} requests, {sum(self.failed.values())} failed")  # fmt: skip
                await asyncio.gather(*(self.refresh(p) for p in now), return_exceptions=True)
                await asyncio.gather(*(self.screen(p, instrument["instrument_id"], left) for p in now))  # fmt: skip

        async def trading() -> None:
            for number in range(int(seconds * orders)):
                await asyncio.sleep(max(0.0, started + number / orders - time.monotonic()))
                begin(self.trade(traders[number % len(traders)], instrument))

        async def stopping(person: Person, offset: float) -> None:
            await asyncio.sleep(offset)
            while time.monotonic() < started + seconds:
                again = time.monotonic() + len(halted)
                await self.halt(person, officer, instrument)
                await asyncio.sleep(max(0.0, again - time.monotonic()))

        async def staying_signed_in() -> None:
            """Tokens are short-lived; the app asks for the next one in time."""
            while time.monotonic() < started + seconds:
                await asyncio.sleep(120)
                for person in [officer, *everybody]:
                    with contextlib.suppress(Stopped):
                        await self.refresh(person)

        signed_in = asyncio.create_task(staying_signed_in())
        try:
            await asyncio.gather(
                watching_screens(), trading(), *(stopping(p, n) for n, p in enumerate(halted))
            )
            await asyncio.gather(*jobs)
        finally:
            for task in [signed_in, *jobs]:
                task.cancel()
        self.measuring = False
        await self.nothing_lost(everybody)

    # -- afterwards ------------------------------------------------------------------

    async def nothing_lost(self, everybody: list[Person]) -> None:
        """Each order once, its whole record there, and the books in line with the trades."""
        say(f"checking {len(self.orders)} orders, their records and the books")
        placed: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for person, order in self.orders:
            placed[person.account].append(order)
        at_once = asyncio.Semaphore(8)

        async def record(person: Person, order: dict[str, Any]) -> None:
            async with at_once:
                timeline = await self.call("getDecisionTimeline", person, decision_id=order["intent"]["decision_id"])  # fmt: skip
            events = timeline["events"]
            states = {e["payload"].get("state"): e for e in events if e["event_type"] == "ORDER_STATE"}  # fmt: skip
            admitted = next((e for e in events if e["event_type"] == "CANDIDATE_ADMITTED"), None)
            if admitted is None or not {"APPROVED", "SUBMITTING"} <= states.keys():
                self.lost.append(f"record of {order['order_id']}: {[*states]}")
                return
            # From the stored start of the record to the stored approval: the whole question to
            # risk and back, a little more than the decision itself.
            self.risk_ms.append(1000 * (moment(states["APPROVED"]["event_time"]) - moment(admitted["knowledge_time"])).total_seconds())  # fmt: skip
            self.router_ms.append(1000 * (moment(states["SUBMITTING"]["event_time"]) - moment(admitted["event_time"])).total_seconds())  # fmt: skip

        async def account(person: Person) -> None:
            mine = placed[person.account]
            seen, cursor = [], None
            while True:
                asked = {"account_id": person.account, "limit": "100"}
                page = await self.call("listOrders", person, params={**asked, **({"cursor": cursor} if cursor else {})})  # fmt: skip
                seen += page["items"]
                if not (cursor := page.get("next_cursor")):
                    break
            if sorted(o["order_id"] for o in seen) != sorted(o["order_id"] for o in mine):
                self.lost.append(f"{len(mine)} orders placed, {len(seen)} listed")
            held = sum((Decimal(o["filled_quantity"]) * (1 if o["intent"]["side"] == "BUY" else -1) for o in seen), Decimal(0))  # fmt: skip

            async def booked() -> bool:
                page = await self.call("listPositions", person, account_id=person.account)
                return sum((Decimal(p["quantity"]) for p in page["items"]), Decimal(0)) == held

            try:
                await self.until("booking every trade", booked, 60)
            except Stopped as exc:
                self.lost.append(str(exc))

        for person in everybody:
            await self.refresh(person)
        await asyncio.gather(*(account(p) for p in everybody[: len(everybody) // 2]))
        await asyncio.gather(*(record(p, o) for p, o in self.orders))

    def result(self) -> dict[str, Any]:
        """What was measured, and whether each target was met."""
        reads = {
            name: taken for name, taken in self.taken.items() if OPERATIONS[name].method == "GET"
        }
        asked, failed = sum(map(len, self.taken.values())), sum(self.failed.values())
        slowest = {name: round(1000 * percentile(t, 0.95), 1) for name, t in sorted(reads.items())}

        def target(measured: float | None, limit: float, count: int) -> dict[str, Any]:
            met = measured is not None and measured <= limit
            return {"measured": measured, "target": limit, "count": count, "met": met}

        def part(taken: list[float], p: float) -> float | None:
            return round(percentile(taken, p), 1) if taken else None

        return {
            "read_p95_ms_slowest_kind": target(max(slowest.values(), default=None), READ_P95_MS, sum(map(len, reads.values()))),
            "risk_decision_p95_ms": target(part(self.risk_ms, 0.95), RISK_P95_MS, len(self.risk_ms)),
            "order_to_router_p95_ms": target(part(self.router_ms, 0.95), ROUTER_P95_MS, len(self.router_ms)),
            "halt_to_cancelled_p99_ms": target(part(self.halted_ms, 0.99), HALT_P99_MS, len(self.halted_ms)),
            "failed_pct": target(round(100 * failed / asked, 3) if asked else None, FAILED_PCT, asked),
            "lost_or_doubled": target(len(self.lost), 0, len(self.orders)),
            "live_connections_dropped": target(self.dropped, 0, self.hints),
        } | {
            "read_p95_ms": slowest, "failures": dict(self.failed), "lost": self.lost[:20],
        }  # fmt: skip


async def main(args: argparse.Namespace) -> int:
    url = os.environ["AADHI_LOAD_URL"].rstrip("/")
    tls = ssl.create_default_context() if urlsplit(url).scheme == "https" else None
    if tls and (authority := os.environ.get("AADHI_LOAD_CA")):
        tls.load_verify_locations(authority)
    began = datetime.now(UTC)
    stopped = None
    async with httpx.AsyncClient(
        base_url=url, verify=tls or True, timeout=30, trust_env=False,
        limits=httpx.Limits(max_connections=200, keepalive_expiry=60),
    ) as http:  # fmt: skip
        load = Load(url, http, tls, time.monotonic() + args.at_most)
        running = asyncio.create_task(
            load.run(
                os.environ["AADHI_LOAD_INVITATION"], os.environ["AADHI_LOAD_EMAIL"],
                people=args.people, seconds=args.seconds, orders=args.orders,
            )
        )  # fmt: skip
        watching = asyncio.create_task(load.watch())
        done, waiting = await asyncio.wait({running, watching}, return_when=asyncio.FIRST_COMPLETED)
        for task in waiting:
            task.cancel()
        await asyncio.gather(*waiting, return_exceptions=True)
        for task in done:
            if isinstance(why := task.exception(), Stopped):
                stopped = str(why)
            elif why is not None:
                raise why
    measured = load.result()
    met = stopped is None and all(m["met"] for m in measured.values() if isinstance(m, dict) and "met" in m)  # fmt: skip
    report = {
        "simulated": True,
        "met": met,
        "stopped": stopped,
        "began": began.isoformat(),
        "took_seconds": round((datetime.now(UTC) - began) / timedelta(seconds=1)),
        "load": {
            "people": args.people, "open_screens": max(1, round(args.people * OPEN_SCREENS)),
            "seconds": args.seconds, "orders_per_second": args.orders,
        },
        "machine": {
            "commit": os.environ.get("AADHI_COMMIT", "unknown"), "processors": os.cpu_count(),
            "least_memory_available_pct": round(load.least_memory, 1),
            "note": "The program ran on the same machine and took part of it.",
        },
        **measured,
    }  # fmt: skip
    sys.stdout.write(json.dumps(report) + "\n")
    return 0 if met else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--people", type=int, default=100)
    parser.add_argument("--seconds", type=float, default=480, help="how long the load lasts")
    parser.add_argument("--orders", type=float, default=2, help="orders a second")
    parser.add_argument("--at-most", type=float, default=840, help="seconds for everything")
    options = parser.parse_args()
    if options.people % 2 or not 4 <= options.people <= 100:
        parser.error("--people is an even number from 4 to 100")
    if refused := refused_by_a_limit(options.people, options.seconds, options.orders):
        parser.error(f"too long or too many orders for so few people: {refused}")
    sys.exit(asyncio.run(main(options)))
