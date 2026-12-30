"""Careful limits for a person who does not know what to enter (ADR 0093).

Shares of what the account is worth now, by fixed rules that carry a version. Asking sets
nothing: limits are still set by a person who may, with ``updateRiskPolicy``, and every rule
that binds limits typed by hand binds these.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Annotated, Final

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.money import Rounding, currency_exponent, quantize_to_step
from fastapi import APIRouter, Query

from aadhi_risk.context import RiskDep, require_id, sees_account
from aadhi_risk.limits import MAX_AMOUNT, validate
from aadhi_risk.ports import Unavailable

__all__ = ["RULES_VERSION", "router", "suggested"]

router = APIRouter()
RULES_VERSION: Final = "careful-limits@1"
ORDER_PCT: Final = Decimal(10)
POSITION_PCT: Final = Decimal(20)
DAY_LOSS_PCT: Final = Decimal(2)
FALL_PCT: Final = Decimal(10)
_HUNDRED: Final = Decimal(100)
_AMOUNT = re.compile(r"^[0-9]{1,13}(\.[0-9]{1,8})?$")
_STATEMENT: Final = (
    f"One order may be at most {ORDER_PCT} percent and one position at most {POSITION_PCT} percent of what "
    "the account is worth, or the amount you asked for if that is more. Nothing is bought with "
    f"borrowed money. After a loss of {DAY_LOSS_PCT} percent in one day, or a fall of {FALL_PCT} percent from "
    "the highest value, orders that add risk are refused. This limits losses; it cannot rule them "
    "out, because a price can jump."
)


def suggested(equity: Decimal, currency: str, amount: Decimal | None = None) -> models.RiskLimits:
    """The limits for an account worth ``equity``. ``amount`` is at most ``equity``."""
    step = Decimal(1).scaleb(-currency_exponent(currency))
    worth = min(quantize_to_step(equity, step, Rounding.DOWN), MAX_AMOUNT)
    wanted = min(quantize_to_step(amount or Decimal(0), step, Rounding.UP), worth)

    def share(pct: Decimal) -> Decimal:
        return max(quantize_to_step(worth * pct / _HUNDRED, step, Rounding.DOWN), step)

    def money(value: Decimal) -> models.Money:
        return models.Money(amount=value, currency=currency)

    order = max(share(ORDER_PCT), wanted)
    position = max(share(POSITION_PCT), order)
    limits = models.RiskLimits(
        max_order_notional=money(order),
        max_position_notional=money(position),
        max_gross_exposure=money(max(worth, position)),
        max_daily_loss=money(share(DAY_LOSS_PCT)),
        max_drawdown_pct=FALL_PCT,
        max_leverage=Decimal(1),
    )
    validate(limits)
    return limits


@router.get("/v1/risk/policies/{account_id}/suggestion", response_model=models.RiskLimitsSuggestion)
async def suggest_risk_limits(
    account_id: str,
    principal: CurrentPrincipal,
    risk: RiskDep,
    amount: Annotated[str | None, Query(max_length=24)] = None,
) -> models.RiskLimitsSuggestion:
    require_id(account_id, "account", "Account")
    if not sees_account(principal, account_id):
        raise ApiError.not_found("Account")
    if amount is not None and (not _AMOUNT.match(amount) or Decimal(amount) <= 0):
        raise ApiError.validation("The amount must be a number above zero.")
    if risk.portfolio is None:
        raise ApiError.dependency_unavailable("The value of the account")
    try:
        value = await risk.portfolio.account_value(principal.tenant_id, account_id)
    except Unavailable:
        raise ApiError.dependency_unavailable("The value of the account") from None
    if value is None:
        raise ApiError.not_found("Account")
    if value.equity <= 0:
        raise ApiError.validation("The account holds no money, so there is nothing to limit.")
    wanted = Decimal(amount) if amount is not None else None
    if wanted is not None and wanted > value.equity:
        raise ApiError.validation(
            "The amount is more than this account is worth. Use a smaller amount."
        )
    return models.RiskLimitsSuggestion(
        account_id=account_id,
        limits=suggested(value.equity, value.currency, wanted),
        equity=models.Money(amount=value.equity, currency=value.currency),
        rules_version=RULES_VERSION,
        statement=_STATEMENT,
        simulated=True,
    )
