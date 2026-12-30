"""What holds a person up, and the one thing to do about it (ADR 0093).

``gather`` reads the records of one account with the person's own token. ``steps`` turns them
into an ordered list by fixed rules: what needs a person first, then what only needs waiting,
then what could be done next. No model is asked. Nothing is changed, resumed or placed: a step
names a button, and the press is the person's own request to the service that owns the act,
with every check that service makes.

A part of the platform that does not answer is never read as "all is well": the list then says
that it is not complete, and no step is concluded from what was not read.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from zoneinfo import ZoneInfo

from aadhi_contracts import models
from aadhi_sdk.auth import Principal
from aadhi_sdk.errors import ApiError

from aadhi_assistant.evidence import Reader

__all__ = ["Seen", "gather", "next_steps", "steps"]

Record = dict[str, Any]
R = models.Role
_LIMIT_SETTERS: Final = frozenset({R.TENANT_ADMIN, R.RISK_OFFICER})
"""Who sets limits, approves permissions and lifts a stop. Risk enforces this; here it only
decides whether a person is told to do it or to ask somebody."""
_TRADERS: Final = frozenset(
    {R.RETAIL_TRADER, R.PORTFOLIO_MANAGER, R.TRADER_OPERATOR, R.TENANT_ADMIN}
)
_ACCOUNT_CREATORS: Final = frozenset({R.RETAIL_TRADER, R.PORTFOLIO_MANAGER, R.TENANT_ADMIN})
"""Who may make an account. The control service enforces it."""
_STOPPED_BY_ITSELF: Final = frozenset({"HALTED", "ERROR"})
_INDIA: Final = ZoneInfo("Asia/Kolkata")
_RECENT: Final = timedelta(days=1)
"""How long a refused order or a guided start that broke off is still worth a word."""
_FRESH: Final = timedelta(days=7)
"""How long a tested guided start waits for its yes. Older tests say little about today."""


@dataclass(slots=True)
class Seen:
    """The records of one account. What did not answer is in ``unread`` and is not used."""

    now: datetime
    roles: frozenset[models.Role]
    account: Record | None = None
    policy: Record | None = None
    status: Record | None = None
    pauses: Record | None = None
    portfolio: Record | None = None
    halts: list[Record] = field(default_factory=list)
    orders: list[Record] = field(default_factory=list)
    bots: list[Record] = field(default_factory=list)
    elsewhere: list[Record] = field(default_factory=list)
    """Bots of every account, read only to see whether a tested guided start was used."""
    mandates: list[Record] = field(default_factory=list)
    plans: list[Record] = field(default_factory=list)
    unread: set[str] = field(default_factory=set)

    def read(self, *names: str) -> bool:
        return not self.unread.intersection(names)

    @property
    def sets_limits(self) -> bool:
        return bool(self.roles & _LIMIT_SETTERS)

    @property
    def starts_alone(self) -> bool:
        """A person who trades for themselves. Anybody else needs a second person's approval."""
        return R.RETAIL_TRADER in self.roles

    @property
    def trades(self) -> bool:
        return bool(self.roles & _TRADERS)

    @property
    def makes_accounts(self) -> bool:
        return bool(self.roles & _ACCOUNT_CREATORS)


def _time(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


def _said(text: str) -> str:
    """A moment as a person in India reads it, such as "30 December, 20:45 India time"."""
    local = datetime.fromisoformat(text).astimezone(_INDIA)
    return f"{local.day} {local:%B, %H:%M} India time"


def _step(
    code: str, kind: str, title: str, text: str, action: str | None = None, subject: str | None = None,
) -> Record:  # fmt: skip
    return {
        "code": code, "kind": kind, "title": title[:200], "text": text[:600], "action": action,
        "subject_id": subject, "simulated": True,
    }  # fmt: skip


async def gather(
    reader: Reader, principal: Principal, account_id: str | None, now: datetime
) -> Seen:
    seen = Seen(now=now, roles=frozenset(principal.roles))
    if account_id is None:
        known, page = await reader.look("listAccounts")
        if not known:
            seen.unread.add("account")
            return seen
        usable = [a for a in (page or {}).get("items", []) if a["status"] != "CLOSED"]
        papers = [a for a in usable if a["kind"] == "PAPER"]
        seen.account = next(iter(papers or usable), None)
        if seen.account is None:
            return seen
        account_id = str(seen.account["account_id"])
    else:
        known, seen.account = await reader.look("getAccount", account_id=account_id)
        if not known:
            seen.unread.add("account")
            return seen
        if seen.account is None:
            raise ApiError.not_found("Account")
    own = {"account_id": account_id}
    looks = {
        "policy": reader.look("getRiskPolicy", account_id=account_id),
        "status": reader.look("getRiskStatus", account_id=account_id),
        "pauses": reader.look("getRiskPauses", account_id=account_id),
        "portfolio": reader.look("getPortfolio", account_id=account_id),
        "halts": reader.look("listHalts", params={"status": "ACTIVE", "limit": "100"}),
        "orders": reader.look("listOrders", params={**own, "limit": "50"}),
        "bots": reader.look("listBots", params={**own, "limit": "100"}),
        "mandates": reader.look("listMandates", params={**own, "limit": "100"}),
        "plans": reader.look("listGuidedStarts"),
    }
    for name, (known, record) in zip(looks, await asyncio.gather(*looks.values()), strict=True):
        if not known:
            seen.unread.add(name)
        elif name in ("halts", "orders", "bots", "mandates", "plans"):
            setattr(seen, name, list((record or {}).get("items", [])))
        else:
            setattr(seen, name, record)
    if _tested(seen):
        # The person may have used it on another of their accounts.
        known, page = await reader.look("listBots", params={"limit": "100"})
        if known:
            seen.elsewhere = list((page or {}).get("items", []))
        else:
            seen.unread.add("elsewhere")
    return seen


def _tested(seen: Seen) -> Record | None:
    """The newest guided start, if its tests are done, are fresh and nothing runs by itself."""
    if not seen.plans or any(p.get("autopilot_status") == "ON" for p in seen.plans):
        return None
    plan = seen.plans[0]
    finished = _time(plan.get("finished_at")) or _time(plan["created_at"]) or seen.now
    waiting = plan["status"] == "DONE" and not plan.get("autopilot_status")
    fresh = seen.now - finished <= _FRESH
    return plan if waiting and fresh and plan.get("strategy_version_ids") else None


def _halts(seen: Seen) -> Iterable[Record]:
    """Stops that cover this whole account. One of a single bot shows on that bot."""
    assert seen.account is not None
    mine = seen.account["account_id"]
    for halt in seen.halts:
        if halt["status"] != "ACTIVE":
            continue
        if halt["scope"] == "PLATFORM":
            yield _step(
                "PLATFORM_STOPPED", "WAIT", "Trading is stopped on the whole platform",
                "No new order is accepted from anybody until the operator lifts the stop. There is nothing for you to do.",
            )  # fmt: skip
        elif halt["scope"] == "TENANT" or (halt["scope"] == "ACCOUNT" and halt["scope_id"] == mine):
            what = "this account" if halt["scope"] == "ACCOUNT" else "your whole workspace"
            todo = (
                "When the reason is settled, resume it on the Risk screen."
                if seen.sets_limits
                else "A workspace administrator or risk officer can resume it on the Risk screen."
            )
            yield _step(
                "TRADING_STOPPED", "ACT", f"Trading is stopped for {what}",
                f"New orders are refused, also those of bots, and it never resumes by itself. {todo}",
                "OPEN_RISK",
            )  # fmt: skip


def _limits(seen: Seen) -> Iterable[Record]:
    if seen.read("policy") and seen.policy is None:
        if seen.sets_limits:
            yield _step(
                "NO_LIMITS", "ACT", "No risk limits are set, so no order can be placed yet",
                "You do not have to work them out: careful limits are ready for this account. Look at them and "
                "take them over, or change them."
                + (" A guided start sets them with your one confirmation." if seen.starts_alone else ""),
                "SET_LIMITS",
            )  # fmt: skip
        else:
            yield _step(
                "NO_LIMITS", "ACT", "No risk limits are set, so no order can be placed yet",
                "Ask a workspace administrator or risk officer to set the limits of this account. Careful limits "
                "are ready for them on the Risk screen.",
                "OPEN_RISK",
            )  # fmt: skip
    if seen.pauses and seen.pauses.get("paused_until"):
        yield _step(
            "PAUSED_AFTER_LOSSES", "WAIT", "Buying is paused after several losing trades in a row",
            f"This ends by itself on {_said(seen.pauses['paused_until'])}. Selling still works. There is nothing to do.",
        )  # fmt: skip
    elif seen.status and seen.status["state"] == "REACHED":
        yield _step(
            "LOSS_LIMIT_REACHED", "WAIT", "A loss limit is reached, so orders that add risk are refused",
            "This protects the account. Selling still works. A limit on one day's loss starts afresh at midnight in "
            "India. A limit on the fall from the peak stays until the value recovers or the limit is changed.",
            "OPEN_RISK",
        )  # fmt: skip


def _orders(seen: Seen) -> Iterable[Record]:
    unknown = [o for o in seen.orders if o["state"] == "UNKNOWN"]
    if unknown:
        many = f"{len(unknown)} orders" if len(unknown) > 1 else "1 order"
        yield _step(
            "ORDER_OUTCOME_UNKNOWN", "WAIT", f"The outcome of {many} is not known",
            "The platform is finding out by itself. Do not send it again: it could then be placed twice.",
            "OPEN_ORDERS",
        )  # fmt: skip
    # Newest first. Once a later order of the person got through, they are not stuck on this one.
    manual = next((o for o in seen.orders if o["intent"].get("source") == "MANUAL"), None)
    if manual is None or manual["state"] != "RISK_REJECTED":
        return
    at = _time(manual["created_at"])
    if at is not None and seen.now - at <= _RECENT:
        yield _step(
            "ORDER_REFUSED", "ACT", "Your last order was refused by the risk check",
            "Nothing was bought or sold. Open the order: it says which check it did not pass and what to change.",
            "OPEN_ORDER", manual["order_id"],
        )  # fmt: skip


def _books(seen: Seen) -> Iterable[Record]:
    if seen.portfolio and seen.portfolio.get("reconciliation_status") == "EXCEPTION":
        yield _step(
            "BOOKS_DIFFER", "ACT", "The books of this account do not agree and need a review",
            "Orders that add risk are refused until the difference is settled. The portfolio shows what differs.",
            "OPEN_PORTFOLIO",
        )  # fmt: skip


def _never_started(bot: Mapping[str, Any]) -> bool:
    return bool(
        bot["state"] == "STOPPED"
        and not bot.get("state_reason")
        and not bot.get("last_decision_at")
    )


def _bots(seen: Seen) -> Iterable[Record]:
    # A stop of the whole account halts every bot in it. Then the stop is what to settle first.
    covered = any(True for _ in _halts(seen))
    mandates = {m["mandate_id"]: m for m in seen.mandates}
    for bot in seen.bots:
        name, opened = bot["name"], ("OPEN_BOT", bot["bot_id"])
        guided = bool(bot.get("guided_start_id"))
        status = mandates.get(bot["mandate_id"], {}).get("status")
        if bot["state"] in _STOPPED_BY_ITSELF:
            if covered and bot["state"] == "HALTED":
                continue
            why = (bot.get("state_reason") or "It gave no reason.").strip()
            yield _step(
                "BOT_STOPPED", "ACT", f"{name} stopped by itself",
                f"{why[:380]} Open the bot to resume it once this is settled, or to stop it for good.", *opened,
            )  # fmt: skip
        elif bot["state"] == "RUNNING" and status == "REVOKED":
            yield _step(
                "PERMISSION_WITHDRAWN", "ACT", f"{name} may not place any order",
                "Its permission was withdrawn, so it cannot even sell what it holds. Stop it, and sell what it holds "
                "on the Trade screen if you do not want to keep it.", *opened,
            )  # fmt: skip
        elif bot["state"] == "RUNNING" and status == "EXPIRED" and not guided:
            yield _step(
                "PERMISSION_ENDED", "ACT", f"{name} buys nothing more",
                "The last day of its permission has passed. It still sells what it holds by its own rules. To go on, "
                "make a new bot from the same strategy.", *opened,
            )  # fmt: skip
        elif not guided and _never_started(bot):
            if status == "PROPOSED":
                yield _step(
                    "PERMISSION_WAITING", "ACT" if seen.sets_limits else "WAIT", f"{name} waits for its permission",
                    "Read the permission and approve it on the Risk screen. Then the bot can be started."
                    if seen.sets_limits
                    else "A workspace administrator or risk officer has to approve it on the Risk screen.",
                    "OPEN_RISK",
                )  # fmt: skip
            else:
                yield _step(
                    "BOT_NOT_STARTED", "ACT", f"{name} was made but never started",
                    "A new bot waits until you start it. Open it and choose Start.", *opened,
                )  # fmt: skip


def _guided(seen: Seen) -> Iterable[Record]:
    """Where the newest guided start stands, or the offer to make one."""
    if not (seen.trades and seen.read("plans", "bots")):
        return
    plan = seen.plans[0] if seen.plans else None
    on = next((p for p in seen.plans if p.get("autopilot_status") == "ON"), None)
    if on is not None:
        yield from _running(seen, on)
        return
    if plan is not None:
        opened = ("OPEN_GUIDED_START", plan["guided_start_id"])
        finished = _time(plan.get("finished_at")) or _time(plan["created_at"]) or seen.now
        if plan["status"] == "TESTING":
            yield _step(
                "GUIDED_START_TESTING", "WAIT", "Your guided start is testing strategies",
                "This takes a minute or two and goes on when you leave the page.", *opened,
            )  # fmt: skip
            return
        if _tested(seen) is not None:
            if not seen.read("elsewhere"):
                return
            # A bot that was stopped counts as well: the person used the plan and ended it.
            used = {bot["strategy_version_id"] for bot in (*seen.bots, *seen.elsewhere)}
            if not used.intersection(plan["strategy_version_ids"]):
                yield _ready(seen, opened)
                return
        if plan["status"] == "FAILED" and seen.now - finished <= _RECENT:
            yield _step(
                "GUIDED_START_BROKE_OFF", "ACT", "Your guided start did not finish",
                "The tests broke off, which is not your fault. Nothing was started. Make it again with the same two answers.",
                "GUIDED_START",
            )  # fmt: skip
            return
        ends = _time(plan.get("autopilot_ends_at"))
        if plan.get("autopilot_status") == "OFF" and ends is not None and ends <= seen.now:
            yield _step(
                "AUTOPILOT_ENDED", "ACT", "The days of your autopilot are over",
                "Its bots buy nothing more and still sell what they hold by their own rules. To go on, make a new "
                "guided start.", "GUIDED_START",
            )  # fmt: skip
            return
    if not any(bot["state"] != "STOPPED" for bot in seen.bots):
        if not seen.starts_alone:
            then = "tests strategies for you. A second person approves one before a bot can run."
        elif seen.sets_limits:
            then = "tests strategies, sets limits if there are none, and runs by itself after your one confirmation."
        else:
            then = "tests strategies and runs by itself after your one confirmation, inside the limits of the account."
        yield _step(
            "GUIDED_START_OFFER", "OFFER", "Let the platform do the work",
            f"Answer two questions: how much simulated money, and how much of it you can accept to lose. The platform {then}",
            "GUIDED_START",
        )  # fmt: skip


def _ready(seen: Seen, opened: tuple[str, str]) -> Record:
    if not seen.starts_alone:
        return _step(
            "GUIDED_START_READY", "ACT", "Your guided start is tested",
            "Read the result. If you want to use a strategy, a second person has to approve it before a bot can run.",
            *opened,
        )  # fmt: skip
    if seen.read("policy") and seen.policy is None and not seen.sets_limits:
        return _step(
            "GUIDED_START_READY", "ACT", "Your guided start is tested",
            "Read the result. You can confirm it once the limits of this account are set.", *opened,
        )  # fmt: skip
    return _step(
        "GUIDED_START_READY", "ACT", "Your guided start is waiting for your yes",
        "The strategies are tested. Read the result, confirm once, and the platform does the rest.",
        *opened,
    )  # fmt: skip


def _running(seen: Seen, plan: Record) -> Iterable[Record]:
    opened = ("OPEN_GUIDED_START", plan["guided_start_id"])
    mine = [b for b in seen.bots if b.get("guided_start_id") == plan["guided_start_id"]]
    made = {b["strategy_version_id"] for b in mine}
    ends = _time(plan.get("autopilot_ends_at"))
    if ends is not None and ends <= seen.now:
        yield _step(
            "AUTOPILOT_ENDED", "ACT", "The days of your autopilot are over",
            "Its bots buy nothing more and still sell what they hold by their own rules. To go on, make a new guided "
            "start.", "GUIDED_START",
        )  # fmt: skip
    elif mine and (set(plan.get("strategy_version_ids") or []) - made or any(map(_never_started, mine))):  # fmt: skip
        # With none of them here the bots may be on another account of the same person.
        yield _step(
            "AUTOPILOT_UNFINISHED", "ACT", "The setup of your autopilot is not finished",
            "Not every strategy has a running bot yet. Open it and choose Finish the setup: what is done is kept.",
            *opened,
        )  # fmt: skip
    elif mine and plan.get("autopilot_may_buy") is False:
        yield _step(
            "AUTOPILOT_IN_CASH", "WAIT", "Your autopilot holds its money back, and that is normal",
            "No strategy passes its test on today's prices, so nothing is bought. It tests again every day by itself. "
            "There is nothing to do.", *opened,
        )  # fmt: skip


_ORDER: Final = {"ACT": 0, "WAIT": 1, "OFFER": 2}


def steps(seen: Seen) -> list[Record]:
    """The steps for these records. The order within a kind is the order of the rules."""
    if not seen.read("account"):
        return []
    if seen.account is None:
        if not seen.makes_accounts:
            return [_step(
                "NO_ACCOUNT", "WAIT", "You have no account yet",
                "Your role cannot make one. Ask a workspace administrator to give you one.",
            )]  # fmt: skip
        if not (seen.starts_alone and seen.sets_limits):
            last = "Limits" if seen.starts_alone else "A strategy"
            who = "are set by a workspace administrator or risk officer" if seen.starts_alone else "needs a second person's approval"  # fmt: skip
            return [_step(
                "NO_ACCOUNT", "OFFER", "Let the platform test strategies for you",
                "Say how much simulated money to use and how much of it you can accept to lose. The platform makes "
                f"the account and tests strategies. {last} {who} before a bot can run.",
                "GUIDED_START",
            )]  # fmt: skip
        return [_step(
            "NO_ACCOUNT", "OFFER", "Let the platform set everything up",
            "Say how much simulated money to use and how much of it you can accept to lose. The platform makes the "
            "account, tests strategies and sets the limits. You confirm once.",
            "GUIDED_START",
        )]  # fmt: skip
    if seen.account["kind"] != "PAPER":
        # Imported history: nothing trades there, so nothing can be stuck but the books.
        return list(_books(seen))
    found = [
        step for rule in (_halts, _limits, _bots, _books, _guided, _orders) for step in rule(seen)
    ]
    return sorted(found, key=lambda step: _ORDER[step["kind"]])


async def next_steps(
    reader: Reader, principal: Principal, account_id: str | None, now: datetime
) -> Record:
    seen = await gather(reader, principal, account_id, now)
    return {
        "account_id": seen.account["account_id"] if seen.account else account_id,
        "items": steps(seen),
        "complete": not seen.unread,
        "checked_at": now.astimezone(UTC).isoformat().replace("+00:00", "Z"),
        "simulated": True,
    }
