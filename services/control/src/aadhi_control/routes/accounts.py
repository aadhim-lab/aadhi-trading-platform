"""Accounts: paper accounts on the simulated venue and import-only accounts.

There is no live account kind. A paper account is always simulated; an imported account
holds history read from files and cannot trade at all.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Annotated, Any

from aadhi_contracts import models
from aadhi_sdk import idempotency
from aadhi_sdk.errors import ApiError
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import ID_PATTERN, new_id
from aadhi_sdk.money import Money, currency_exponent
from aadhi_sdk.safety import assert_simulated_mode
from aadhi_sdk.service import trace_id
from fastapi import APIRouter, Query, Request, Response

from aadhi_control import audit, policy
from aadhi_control.context import Caller, ControlDep, CurrentCaller, now_utc, require_any_role
from aadhi_control.routes.workspace import decode_cursor, encode_cursor

router = APIRouter()

MAX_ACCOUNTS_PER_TENANT = 50
MAX_STARTING_CASH = Decimal("1000000000000")
_BROKER = re.compile(r"^[a-z][a-z0-9_]{1,31}$")


def _account(row: dict[str, Any]) -> models.Account:
    return models.Account(
        account_id=row["account_id"],
        tenant_id=row["tenant_id"],
        name=row["name"],
        kind=row["kind"],
        broker=row["broker"],
        base_currency=row["base_currency"],
        mode=row["mode"],
        simulated=row["simulated"],
        status=row["status"],
        created_at=row["created_at"],
    )


def _sees_all(caller: Caller) -> bool:
    return caller.principal.has_any_role(policy.ACCOUNT_OVERSEERS)


# An overseer sees every account of the workspace; anyone else only those assigned to them.
_LIST_SQL = """
    SELECT a.* FROM accounts a
    WHERE a.account_id > %(after)s
      AND (%(all)s OR EXISTS (SELECT 1 FROM membership_accounts ma
                              WHERE ma.account_id = a.account_id AND ma.user_id = %(user)s))
    ORDER BY a.account_id LIMIT %(limit)s
"""
_GET_SQL = """
    SELECT a.* FROM accounts a
    WHERE a.account_id = %(id)s
      AND (%(all)s OR EXISTS (SELECT 1 FROM membership_accounts ma
                              WHERE ma.account_id = a.account_id AND ma.user_id = %(user)s))
"""


@router.get("/v1/accounts", response_model=models.AccountPage)
async def list_accounts(
    caller: CurrentCaller,
    control: ControlDep,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> models.AccountPage:
    params = {
        "all": _sees_all(caller),
        "user": caller.user_id,
        "after": decode_cursor(cursor) or "",
        "limit": limit + 1,
    }
    async with control.db.tenant(caller.tenant_id) as conn:
        rows = await (await conn.execute(_LIST_SQL, params)).fetchall()
    page = rows[:limit]
    return models.AccountPage(
        items=[_account(row) for row in page],
        next_cursor=encode_cursor(page[-1]["account_id"]) if len(rows) > limit else None,
    )


@router.get("/v1/accounts/{account_id}", response_model=models.Account)
async def get_account(
    account_id: str, caller: CurrentCaller, control: ControlDep
) -> models.Account:
    if not ID_PATTERN.match(account_id):
        raise ApiError.not_found("Account")
    async with control.db.tenant(caller.tenant_id) as conn:
        row = await (
            await conn.execute(
                _GET_SQL,
                {"id": account_id, "all": _sees_all(caller), "user": caller.user_id},
            )
        ).fetchone()
    if row is None:
        # Another workspace's account, or one not assigned to the caller: not revealed.
        raise ApiError.not_found("Account")
    return _account(row)


def _starting_cash(body: models.AccountCreate) -> Money | None:
    if body.starting_cash is None:
        return None
    if body.kind is not models.AccountKind.PAPER:
        raise ApiError.validation("Only a paper account has a starting balance.")
    cash = Money.of(body.starting_cash.amount, body.starting_cash.currency)
    if cash.currency != body.base_currency:
        raise ApiError.validation("The starting balance must be in the account's currency.")
    exponent = currency_exponent(cash.currency)
    if cash.amount <= 0 or cash.amount > MAX_STARTING_CASH:
        raise ApiError.validation("The starting balance is out of range.")
    if cash.amount != cash.amount.quantize(Decimal(1).scaleb(-exponent)):
        raise ApiError.validation(f"{cash.currency} has at most {exponent} decimal places.")
    return cash


@router.post("/v1/accounts", status_code=201, response_model=models.Account)
async def create_account(
    body: models.AccountCreate, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:
    require_any_role(caller, policy.ACCOUNT_CREATORS)
    name = body.name.strip()
    if not name:
        raise ApiError.validation("Give the account a name.")
    paper = body.kind is models.AccountKind.PAPER
    mode = models.ExecutionMode.PAPER if paper else models.ExecutionMode.RESEARCH
    assert_simulated_mode(mode)
    if paper and body.broker is not None:
        raise ApiError.validation("A paper account has no broker.")
    if body.broker is not None and not _BROKER.match(body.broker):
        raise ApiError.validation("The broker name is not valid.")
    cash = _starting_cash(body)
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(conn, caller.tenant_id, key, "createAccount", body)
        if replay is not None:
            return replay.response()
        # One new account at a time. FOR NO KEY UPDATE, not FOR UPDATE: every insert for this
        # workspace looks at this row through its foreign key, and one that already holds the
        # audit trail would wait for us while we wait for the audit trail.
        await conn.execute("SELECT 1 FROM tenants FOR NO KEY UPDATE")
        existing = await (
            await conn.execute(
                "SELECT count(*) AS n, bool_or(lower(name) = lower(%s)) AS taken FROM accounts",
                [name],
            )
        ).fetchone()
        if existing and existing["taken"]:
            raise ApiError.conflict("An account with this name already exists.")
        if existing and int(existing["n"]) >= MAX_ACCOUNTS_PER_TENANT:
            raise ApiError.conflict("This workspace has reached its number of accounts.")
        account_id = new_id("account")
        row = await (
            await conn.execute(
                """
                INSERT INTO accounts (account_id, tenant_id, name, kind, broker, base_currency,
                                      mode, simulated, starting_cash_amount, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
                """,
                [
                    account_id,
                    caller.tenant_id,
                    name,
                    body.kind.value,
                    body.broker,
                    body.base_currency,
                    mode.value,
                    paper,
                    cash.amount if cash else None,
                    caller.user_id,
                ],
            )
        ).fetchone()
        if row is None:
            raise RuntimeError("account was not stored")
        if caller.principal.has_any_role(policy.TRADING_ROLES):
            # The person who opens an account may act on it; an administrator who only
            # administers may not, until someone else assigns it.
            await conn.execute(
                "INSERT INTO membership_accounts (tenant_id, user_id, account_id) VALUES (%s, %s, %s)",
                [caller.tenant_id, caller.user_id, account_id],
            )
        account = _account(row)
        await audit.append(
            conn,
            tenant_id=caller.tenant_id,
            actor_id=caller.user_id,
            action="account.created",
            resource_type="account",
            resource_id=account_id,
            after={
                "name": name,
                "kind": body.kind.value,
                "base_currency": body.base_currency,
                "starting_cash": cash.to_wire() if cash else None,
            },
        )
        opened = models.AccountOpened(
            account_id=account_id,
            tenant_id=caller.tenant_id,
            kind=body.kind,
            base_currency=body.base_currency,
            mode=mode,
            simulated=paper,
            starting_cash=models.Money.model_validate(cash.to_wire()) if cash else None,
            opened_at=now_utc(),
        )
        await audit.queue_event(
            conn,
            caller.tenant_id,
            new_event(
                "account.opened/v1",
                opened,
                producer="control",
                correlation_id=trace_id() or account_id,
                sequence=0,
                tenant_id=caller.tenant_id,
            ),
        )
        return await idempotency.complete(conn, caller.tenant_id, key, 201, account)
