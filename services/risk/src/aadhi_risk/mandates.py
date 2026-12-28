"""Mandates: bounded, revocable permission for strategies to act on an account.

A mandate is proposed, then approved, and from then on its terms never change: more scope
is a new mandate and a new approval. In an organisation the approver is a different person
from the proposer. Revoking is always possible and takes effect on the next decision.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, Any

from aadhi_contracts import models
from aadhi_sdk import canonical, idempotency
from aadhi_sdk.auth import CurrentPrincipal, Principal
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from aadhi_sdk.safety import assert_execution_venue_allowed, assert_simulated_mode
from fastapi import APIRouter, Query, Request, Response
from psycopg.types.json import Jsonb

from aadhi_risk import audit, engine, shares
from aadhi_risk.context import (
    LIMIT_SETTERS,
    OVERSEERS,
    RiskDep,
    decode_cursor,
    encode_cursor,
    require_id,
    require_user,
    sees_account,
)
from aadhi_risk.limits import CEILINGS, MAX_AMOUNT

router = APIRouter()

MAX_LIST = 500


def mandate_model(row: dict[str, Any], now: datetime) -> models.Mandate:
    status = row["status"]
    if status in ("PROPOSED", "APPROVED") and row["expires_at"] <= now:
        status = "EXPIRED"
    return models.Mandate.model_validate(
        {
            "mandate_id": row["mandate_id"],
            "account_id": row["account_id"],
            "version": row["version"],
            "status": status,
            "terms": row["terms"],
            "terms_hash": row["terms_hash"],
            "proposed_by": row["proposed_by"],
            "approved_by": row["approved_by"],
            "created_at": row["created_at"],
            "approved_at": row["approved_at"],
            "revoked_at": row["revoked_at"],
        }
    )


async def book_contract(
    conn: Connection, row: Mapping[str, Any], signed: Decimal, price: Decimal, now: datetime
) -> Decimal:
    """Move a fill of an order in a future or option into what its mandate holds, and return
    what that realised. It is worked out from what the mandate itself paid: a person may hold
    the same contract in the same account at another price. ``row`` is the reservation."""
    held = await (
        await conn.execute(
            "SELECT quantity, average_cost FROM mandate_contracts "
            "WHERE mandate_id = %s AND instrument_id = %s FOR UPDATE",
            [row["mandate_id"], row["instrument_id"]],
        )
    ).fetchone()
    before: Decimal = held["quantity"] if held else Decimal(0)
    cost: Decimal = held["average_cost"] if held else Decimal(0)
    after, cost, per_unit = shares.move(before, cost, signed, price)
    await conn.execute(
        """
        INSERT INTO mandate_contracts (tenant_id, account_id, mandate_id, instrument_id,
                                       asset_class, expiry, currency, multiplier, quantity,
                                       average_cost, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (tenant_id, mandate_id, instrument_id) DO UPDATE
        SET quantity = EXCLUDED.quantity, average_cost = EXCLUDED.average_cost,
            updated_at = EXCLUDED.updated_at
        """,
        [row["tenant_id"], row["account_id"], row["mandate_id"], row["instrument_id"],
         row["asset_class"], row["expiry"], row["currency"], row["multiplier"], after, cost, now],
    )  # fmt: skip
    return per_unit * Decimal(row["multiplier"])


async def with_contracts(
    conn: Connection, facts: engine.MandateFacts, instrument_id: str, now: datetime,
    without: str = "",
) -> engine.MandateFacts:  # fmt: skip
    """The same facts with what the mandate has in futures and options, and in the contract
    ``instrument_id`` itself, not counting the reservation ``without``."""
    row = await (
        await conn.execute(
            """
            SELECT
              coalesce((SELECT sum(quantity * average_cost * multiplier) FROM mandate_contracts
                WHERE mandate_id = %(m)s AND asset_class = 'OPTION' AND quantity > 0), 0)
              + coalesce((SELECT sum(remaining_notional) FROM reservations
                WHERE mandate_id = %(m)s AND asset_class = 'OPTION' AND side = 'BUY'
                  AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')), 0) AS premiums,
              (SELECT count(*) FROM mandate_contracts
                WHERE mandate_id = %(m)s AND quantity <> 0 AND expiry <= %(now)s) AS unsettled,
              coalesce((SELECT quantity FROM mandate_contracts
                WHERE mandate_id = %(m)s AND instrument_id = %(i)s), 0) AS held,
              coalesce((SELECT sum(remaining_quantity) FROM reservations
                WHERE mandate_id = %(m)s AND instrument_id = %(i)s AND side = 'SELL'
                  AND reservation_id <> %(w)s
                  AND status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')), 0) AS closing
            """,
            {"m": facts.mandate_id, "now": now, "i": instrument_id, "w": without},
        )
    ).fetchone()
    assert row is not None
    own = engine.MandateContracts(
        row["premiums"], int(row["unsettled"]), row["held"], row["closing"]
    )
    return replace(facts, contracts=own)


def mandate_facts(row: dict[str, Any]) -> engine.MandateFacts:
    """What the engine checks an automated order against."""
    terms = models.MandateCreate.model_validate(row["terms"])
    return engine.MandateFacts(
        mandate_id=row["mandate_id"],
        account_id=row["account_id"],
        status=row["status"],
        expires_at=row["expires_at"],
        mode=terms.mode.value,
        strategy_version_ids=frozenset(terms.strategy_version_ids),
        instrument_ids=frozenset(terms.instrument_ids),
        venue_ids=frozenset(terms.venue_ids or ()),
        currency=row["currency"],
        max_capital=row["max_capital"],
        max_loss=row["max_loss"],
        max_leverage=terms.max_leverage,
        time_windows=tuple(terms.time_windows or ()),
        realized_pnl=row["realized_pnl"],
    )


def _validate(body: models.MandateCreate, now: datetime, max_days: int) -> None:
    assert_simulated_mode(body.mode)
    for venue in body.venue_ids or ():
        assert_execution_venue_allowed(venue)
    for name in ("strategy_version_ids", "instrument_ids"):
        ids: list[str] = getattr(body, name)
        if len(ids) > MAX_LIST or len(set(ids)) != len(ids):
            raise ApiError.validation(f"{name} must be at most {MAX_LIST} different IDs.")
    if body.max_capital.currency != body.max_loss.currency:
        raise ApiError.validation("Capital and loss must be in the same currency.")
    if body.max_capital.amount <= 0 or body.max_capital.amount > MAX_AMOUNT:
        raise ApiError.validation("The capital must be above zero and within the platform maximum.")
    if body.max_loss.amount <= 0 or body.max_loss.amount > body.max_capital.amount:
        raise ApiError.validation("The loss limit must be above zero and at most the capital.")
    if body.max_leverage is not None and not 0 < body.max_leverage <= CEILINGS["max_leverage"]:
        raise ApiError.validation(f"Leverage must be above zero and at most {CEILINGS['max_leverage']}.")  # fmt: skip
    if not now < body.expires_at <= now + timedelta(days=max_days):
        raise ApiError.validation(f"A mandate ends in the future, at most {max_days} days from now.")  # fmt: skip
    for window in body.time_windows or ():
        try:
            engine.parse_time_window(window)
        except ValueError as exc:
            raise ApiError.validation(f"Time window {window!r}: {exc}.") from exc


def _audited(row: dict[str, Any]) -> dict[str, Any]:
    """A mandate as the audit trail keeps it: its state, its terms and who acted on it."""
    return {
        "status": row["status"],
        "account_id": row["account_id"],
        "terms": row["terms"],
        "terms_hash": row["terms_hash"],
        "proposed_by": row["proposed_by"],
        "approved_by": row.get("approved_by"),
        "revoked_by": row.get("revoked_by"),
    }


async def _load(conn: Connection, mandate_id: str, *, lock: bool = False) -> dict[str, Any]:
    query = "SELECT * FROM mandates WHERE mandate_id = %s"
    locking = "SELECT * FROM mandates WHERE mandate_id = %s FOR UPDATE"
    row = await (await conn.execute(locking if lock else query, [mandate_id])).fetchone()
    if row is None:
        raise ApiError.not_found("Mandate")
    return row


def _may_see(principal: Principal, row: dict[str, Any]) -> None:
    if principal.actor_type != "SERVICE" and not sees_account(principal, row["account_id"]):
        raise ApiError.not_found("Mandate")


@router.get("/v1/mandates", response_model=models.MandatePage)
async def list_mandates(
    principal: CurrentPrincipal,
    risk: RiskDep,
    account_id: Annotated[str | None, Query(max_length=64)] = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> models.MandatePage:
    if account_id is not None:
        require_id(account_id, "account", "Account")
    sees_all = principal.has_any_role(OVERSEERS) or principal.actor_type == "SERVICE"
    params = {
        "account": account_id,
        "all": sees_all,
        "mine": sorted(principal.account_ids),
        "before": decode_cursor(cursor),
        "limit": limit + 1,
    }
    async with risk.db.tenant(principal.tenant_id) as conn:
        rows = await (
            await conn.execute(
                """
                SELECT * FROM mandates
                WHERE (%(account)s::text IS NULL OR account_id = %(account)s)
                  AND (%(all)s OR account_id = ANY(%(mine)s))
                  AND (%(before)s::text IS NULL OR mandate_id < %(before)s)
                ORDER BY mandate_id DESC LIMIT %(limit)s
                """,
                params,
            )
        ).fetchall()
    page = rows[:limit]
    now = risk.clock()
    return models.MandatePage(
        items=[mandate_model(row, now) for row in page],
        next_cursor=encode_cursor(page[-1]["mandate_id"]) if len(rows) > limit else None,
    )


@router.post("/v1/mandates", status_code=201, response_model=models.Mandate)
async def create_mandate(
    body: models.MandateCreate, request: Request, principal: CurrentPrincipal, risk: RiskDep
) -> Response:
    require_user(principal)
    if not (
        principal.can_access_account(body.account_id)
        or principal.has_any_role({models.Role.TENANT_ADMIN})
    ):
        raise ApiError.forbidden("You cannot propose a mandate for this account.")
    now = risk.clock()
    _validate(body, now, risk.settings.max_mandate_days)
    key = idempotency.key_of(request)
    tenant = principal.tenant_id
    terms = body.model_dump(mode="json", exclude_none=True)
    async with risk.db.tenant(tenant) as conn:
        replay = await idempotency.begin(conn, tenant, key, "createMandate", body)
        if replay is not None:
            return replay.response()
        row = await (
            await conn.execute(
                """
                INSERT INTO mandates (tenant_id, mandate_id, account_id, status, terms, terms_hash,
                                      currency, max_capital, max_loss, expires_at, proposed_by,
                                      created_at)
                VALUES (%s, %s, %s, 'PROPOSED', %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *
                """,
                [
                    tenant,
                    new_id("mandate"),
                    body.account_id,
                    Jsonb(terms),
                    canonical.sha256_hex(terms),
                    body.max_capital.currency,
                    body.max_capital.amount,
                    body.max_loss.amount,
                    body.expires_at,
                    principal.subject,
                    now,
                ],
            )
        ).fetchone()
        if row is None:
            raise RuntimeError("the mandate was not stored")
        await audit.note(
            conn, risk, principal, action="risk.mandate.proposed", resource_type="mandate",
            resource_id=row["mandate_id"], before=None, after=_audited(row),
        )  # fmt: skip
        return await idempotency.complete(conn, tenant, key, 201, mandate_model(row, now))


@router.post("/v1/mandates/{mandate_id}/approve", response_model=models.Mandate)
async def approve_mandate(
    mandate_id: str, request: Request, principal: CurrentPrincipal, risk: RiskDep
) -> Response:
    require_id(mandate_id, "mandate", "Mandate")
    require_user(principal)
    key = idempotency.key_of(request)
    tenant, now = principal.tenant_id, risk.clock()
    personal = models.Role.RETAIL_TRADER in principal.roles
    async with risk.db.tenant(tenant) as conn:
        replay = await idempotency.begin(conn, tenant, key, "approveMandate", mandate_id)
        if replay is not None:
            return replay.response()
        row = await _load(conn, mandate_id, lock=True)
        _may_see(principal, row)
        if personal:
            if not principal.can_access_account(row["account_id"]):
                raise ApiError.forbidden()
        else:
            # An organisation: a second person with the authority to set limits.
            if not principal.has_any_role(LIMIT_SETTERS):
                raise ApiError.forbidden("Only a workspace administrator or risk officer approves a mandate.")  # fmt: skip
            if row["proposed_by"] == principal.subject:
                raise ApiError.forbidden("A mandate is approved by someone other than its proposer.")  # fmt: skip
        if row["status"] != "PROPOSED" or row["expires_at"] <= now:
            raise ApiError.conflict("Only a proposed mandate that has not expired can be approved.")
        approved = await (
            await conn.execute(
                """
                UPDATE mandates SET status = 'APPROVED', approved_by = %s, approved_at = %s
                WHERE mandate_id = %s RETURNING *
                """,
                [principal.subject, now, mandate_id],
            )
        ).fetchone()
        if approved is None:
            raise RuntimeError("the mandate was not updated")
        await audit.note(
            conn, risk, principal, action="risk.mandate.approved", resource_type="mandate",
            resource_id=mandate_id, before=_audited(row), after=_audited(approved),
        )  # fmt: skip
        return await idempotency.complete(conn, tenant, key, 200, mandate_model(approved, now))


@router.post("/v1/mandates/{mandate_id}/revoke", response_model=models.Mandate)
async def revoke_mandate(
    mandate_id: str, principal: CurrentPrincipal, risk: RiskDep
) -> models.Mandate:
    """Always available, to anyone who can see the mandate, and safe to repeat."""
    require_id(mandate_id, "mandate", "Mandate")
    now = risk.clock()
    async with risk.db.tenant(principal.tenant_id) as conn:
        row = await _load(conn, mandate_id, lock=True)
        _may_see(principal, row)
        if row["status"] != "REVOKED":
            revoked = await (
                await conn.execute(
                    """
                    UPDATE mandates SET status = 'REVOKED', revoked_by = %s, revoked_at = %s
                    WHERE mandate_id = %s RETURNING *
                    """,
                    [principal.subject, now, mandate_id],
                )
            ).fetchone()
            if revoked is None:
                raise RuntimeError("the mandate was not updated")
            await audit.note(
                conn, risk, principal, action="risk.mandate.revoked", resource_type="mandate",
                resource_id=mandate_id, before=_audited(row), after=_audited(revoked),
            )  # fmt: skip
            row = revoked
    return mandate_model(row, now)
