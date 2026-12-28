"""Risk policies: the limits of one account, kept as versions that are never changed.

A change makes a new version and needs the version it replaces (``If-Match``), so two
people editing at once cannot silently overwrite each other. Only a person holding the
workspace administrator or risk officer role changes limits: no service token, strategy,
plan or model output can, which is what keeps AI from raising a limit (rule 3).
"""

from __future__ import annotations

from typing import Annotated, Any

from aadhi_contracts import models
from aadhi_sdk import idempotency
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.db import Connection
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id
from fastapi import APIRouter, Header, Request, Response
from psycopg.types.json import Jsonb

from aadhi_risk import audit
from aadhi_risk import limits as limit_rules
from aadhi_risk.context import LIMIT_SETTERS, RiskDep, require_id, require_user, sees_account

router = APIRouter()


def policy_model(row: dict[str, Any]) -> models.RiskPolicy:
    """The version as a client reads it. The two pauses stand beside the limits (ADR 0052)."""
    limits: dict[str, Any] = row["limits"]
    pauses = models.RiskPauseLimits.model_fields
    return models.RiskPolicy.model_validate(
        {
            "policy_id": row["policy_id"],
            "account_id": row["account_id"],
            "version": row["version"],
            "limits": {k: v for k, v in limits.items() if k not in pauses and k != "budgets"},
            "pauses": {k: v for k, v in limits.items() if k in pauses},
            "budgets": limits.get("budgets"),
            "effective_from": row["effective_from"],
            "created_by": row["created_by"],
        }
    )


async def latest_policy(conn: Connection, account_id: str) -> dict[str, Any] | None:
    return await (
        await conn.execute(
            "SELECT * FROM risk_policies WHERE account_id = %s ORDER BY version DESC LIMIT 1",
            [account_id],
        )
    ).fetchone()


def _etag(version: int) -> str:
    return f'"{version}"'


@router.get("/v1/risk/policies/{account_id}", response_model=models.RiskPolicy)
async def get_risk_policy(account_id: str, principal: CurrentPrincipal, risk: RiskDep) -> Response:
    require_id(account_id, "account", "Account")
    if not sees_account(principal, account_id):
        raise ApiError.not_found("Account")
    async with risk.db.tenant(principal.tenant_id) as conn:
        row = await latest_policy(conn, account_id)
    if row is None:
        raise ApiError.not_found("Risk policy")
    policy = policy_model(row)
    return Response(
        policy.model_dump_json(),
        media_type="application/json",
        headers={"ETag": _etag(policy.version)},
    )


@router.put("/v1/risk/policies/{account_id}", response_model=models.RiskPolicy)
async def update_risk_policy(
    account_id: str,
    body: models.RiskLimits,
    request: Request,
    principal: CurrentPrincipal,
    risk: RiskDep,
    if_match: Annotated[str, Header(max_length=128)],
) -> Response:
    """Set the limits. The first version is written against ``If-Match: "0"``."""
    require_id(account_id, "account", "Account")
    require_user(principal)
    if not principal.has_any_role(LIMIT_SETTERS):
        raise ApiError.forbidden("Only a workspace administrator or risk officer sets limits.")
    limit_rules.validate(body)
    key = idempotency.key_of(request)
    tenant = principal.tenant_id
    async with risk.db.tenant(tenant) as conn:
        replay = await idempotency.begin(
            conn,
            tenant,
            key,
            "updateRiskPolicy",
            {"account_id": account_id, "limits": body.to_wire()},
        )
        if replay is not None:
            return replay.response()
        # The account's row is the lock every decision takes: a change of limits and a
        # decision never interleave.
        await conn.execute(
            "INSERT INTO account_books (tenant_id, account_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            [tenant, account_id],
        )
        await conn.execute(
            "SELECT 1 FROM account_books WHERE account_id = %s FOR UPDATE", [account_id]
        )
        current = await latest_policy(conn, account_id)
        version = int(current["version"]) if current else 0
        if if_match.strip().removeprefix("W/").strip('"') != str(version):
            raise ApiError.precondition_failed()
        if current is not None:
            currency = current["limits"]["max_order_notional"]["currency"]
            if body.max_order_notional.currency != currency:
                raise ApiError.validation(f"The limits of this account are in {currency}.")
            if body.budgets is None and current["limits"].get("budgets") is not None:
                # An app that does not know budgets sends none. Losing them would loosen the
                # limits without anyone having asked for it; an empty object clears them.
                kept = models.RiskBudgets.model_validate(current["limits"]["budgets"])
                body = body.model_copy(update={"budgets": kept})
        row = await (
            await conn.execute(
                """
                INSERT INTO risk_policies (tenant_id, account_id, version, policy_id, limits,
                                           effective_from, created_by)
                VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *
                """,
                [
                    tenant,
                    account_id,
                    version + 1,
                    new_id("risk_policy"),
                    Jsonb(body.model_dump(mode="json", exclude_none=True)),
                    risk.clock(),
                    principal.subject,
                ],
            )
        ).fetchone()
        if row is None:
            raise RuntimeError("the policy was not stored")
        policy = policy_model(row)
        await audit.note(
            conn, risk, principal, action="risk.policy.changed", resource_type="risk_policy",
            resource_id=account_id,
            before={"version": version, "limits": current["limits"]} if current else None,
            after={"version": version + 1, "policy_id": row["policy_id"], "limits": row["limits"]},
        )  # fmt: skip
        response = await idempotency.complete(conn, tenant, key, 200, policy)
    response.headers["ETag"] = _etag(policy.version)
    return response
