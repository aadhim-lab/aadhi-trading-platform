"""Where an account stands against its loss limits, for a person to read.

The figures are the ones a decision uses: the same opening mark and peak
(``reservations.account_marks``) and the same arithmetic (``engine.day_loss``,
``engine.drawdown_pct``). Reading the status changes nothing. What cannot be known is
answered as unknown with the reason, never as zero.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, time
from decimal import Decimal
from typing import Any, Final

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter

from aadhi_risk import engine
from aadhi_risk.context import RISK_DAY_ZONE, RiskDep, require_id, sees_account
from aadhi_risk.limits import Limits, effective
from aadhi_risk.policies import latest_policy
from aadhi_risk.ports import AccountValue, Unavailable
from aadhi_risk.reservations import account_marks, losing_streak

__all__ = ["NEAR", "router", "standing"]

router = APIRouter()
log = logging.getLogger("aadhi.risk.status")
NEAR: Final = Decimal("0.8")
"""The share of a loss limit from which the status reads NEAR_LIMIT."""
_ZERO = Decimal(0)


def standing(account: engine.AccountFacts, limits: Limits, paused: bool = False) -> str:
    """OK, NEAR_LIMIT or REACHED. REACHED is exactly when the engine refuses new exposure."""
    lost, fallen = engine.day_loss(account), engine.drawdown_pct(account)
    if paused or lost >= limits.max_daily_loss or fallen >= limits.max_drawdown_pct:
        return "REACHED"
    if lost >= limits.max_daily_loss * NEAR or fallen >= limits.max_drawdown_pct * NEAR:
        return "NEAR_LIMIT"
    return "OK"


def _day_start(now: datetime) -> datetime:
    local = now.astimezone(RISK_DAY_ZONE)
    return datetime.combine(local.date(), time.min, tzinfo=RISK_DAY_ZONE).astimezone(UTC)


@router.get("/v1/risk/status/{account_id}", response_model=models.RiskStatus)
async def get_risk_status(
    account_id: str, principal: CurrentPrincipal, risk: RiskDep
) -> models.RiskStatus:
    require_id(account_id, "account", "Account")
    if not sees_account(principal, account_id):
        raise ApiError.not_found("Account")
    tenant, now = principal.tenant_id, risk.clock()
    async with risk.db.tenant(tenant) as conn:
        policy = await latest_policy(conn, account_id)
        book = await (
            await conn.execute("SELECT * FROM account_books WHERE account_id = %s", [account_id])
        ).fetchone()
        streak = await losing_streak(conn, account_id)
    if policy is None:
        raise ApiError.not_found("Risk policy")
    limits = effective(models.RiskLimits.model_validate(policy["limits"]))
    paused = streak.pauses(limits.max_losing_streak, now)

    value: AccountValue | None = None
    if risk.portfolio is not None:
        try:
            value = await risk.portfolio.account_value(tenant, account_id)
        except Unavailable:
            log.warning("account value unavailable for the risk status")

    def money(amount: Decimal) -> dict[str, Any]:
        return {"amount": amount, "currency": limits.currency}

    answer: dict[str, Any] = {
        "account_id": account_id,
        "state": "UNKNOWN",
        "unknown_reason": None,
        "policy_version": policy["version"],
        "day_start": _day_start(now),
        "time_zone": RISK_DAY_ZONE.key,
        "day_start_equity": None,
        "equity": None,
        "day_pnl": None,
        "daily_loss": None,
        "max_daily_loss": money(limits.max_daily_loss),
        "drawdown_pct": None,
        "max_drawdown_pct": limits.max_drawdown_pct,
        "as_of": now,
        "simulated": True,
    }
    if value is None:
        answer["unknown_reason"] = "ACCOUNT_VALUE_UNAVAILABLE"
    elif value.currency != limits.currency:
        answer["unknown_reason"] = "CURRENCY_NOT_SUPPORTED"
    else:
        marks = book or {"risk_day": None, "day_start_equity": None, "last_equity": None, "peak_equity": None}  # fmt: skip
        _, day_start, peak = account_marks(marks, value, now)
        account = engine.AccountFacts(
            currency=value.currency, equity=value.equity, day_start_equity=day_start, peak_equity=peak
        )  # fmt: skip
        lost = engine.day_loss(account)
        answer |= {
            "state": standing(account, limits, paused),
            "day_start_equity": money(day_start),
            "equity": money(value.equity),
            "day_pnl": money(-lost),
            "daily_loss": money(max(lost, _ZERO)),
            "drawdown_pct": engine.drawdown_pct(account),
        }
    return models.RiskStatus.model_validate(answer)


@router.get("/v1/risk/pauses/{account_id}", response_model=models.RiskPauses)
async def get_risk_pauses(
    account_id: str, principal: CurrentPrincipal, risk: RiskDep
) -> models.RiskPauses:
    """Needs no account value, so it still answers while the status is unknown."""
    require_id(account_id, "account", "Account")
    if not sees_account(principal, account_id):
        raise ApiError.not_found("Account")
    now = risk.clock()
    async with risk.db.tenant(principal.tenant_id) as conn:
        policy = await latest_policy(conn, account_id)
        streak = await losing_streak(conn, account_id)
    if policy is None:
        raise ApiError.not_found("Risk policy")
    limits = effective(models.RiskLimits.model_validate(policy["limits"]))
    most = limits.max_losing_streak
    return models.RiskPauses.model_validate(
        {
            "account_id": account_id,
            "losing_streak": streak.losses,
            "max_losing_streak": most,
            "max_volatility_ratio": limits.max_volatility_ratio,
            "paused_until": streak.paused_until(most) if streak.pauses(most, now) else None,
            "as_of": now,
            "simulated": True,
        }
    )
