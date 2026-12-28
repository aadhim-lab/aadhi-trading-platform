"""The order endpoints of ``packages/contracts/openapi/oms.yaml``. The tenant always comes
from the verified token."""

from __future__ import annotations

import base64
import logging
from decimal import Decimal
from typing import Annotated

from aadhi_adapter_paper.venue import estimate_contract_fees, estimate_fees
from aadhi_contracts import models
from aadhi_sdk import sharing
from aadhi_sdk.auth import CurrentPrincipal
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import ID_PATTERN
from fastapi import APIRouter, Depends, Query, Request, Response

from aadhi_oms.orders import worker
from aadhi_oms.orders.core import OVERSEERS, Oms
from aadhi_oms.orders.followups import tell_risk_first
from aadhi_oms.orders.ports import Refused, Unavailable

__all__ = ["router"]

router = APIRouter()
log = logging.getLogger("aadhi.oms")
SIMULATED = {"X-Aadhi-Simulated": "true"}


def _oms(request: Request) -> Oms:
    oms: Oms = request.app.state.oms
    return oms


OmsDep = Annotated[Oms, Depends(_oms)]


def _answer(order: models.Order, status: int = 200) -> Response:
    return Response(order.model_dump_json(), status_code=status, media_type="application/json", headers=SIMULATED)  # fmt: skip


def _cursor(value: str | None) -> str | None:
    if not value:
        return None
    try:
        text = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ApiError.validation("The cursor is not valid.") from exc
    if not ID_PATTERN.match(text):
        raise ApiError.validation("The cursor is not valid.")
    return text


@router.post("/v1/orders/preview", response_model=models.OrderPreview)
async def preview_order(body: models.OrderRequest, principal: CurrentPrincipal, oms: OmsDep) -> models.OrderPreview:  # fmt: skip
    """What the order would cost and whether risk would take it. Nothing is kept or sent."""
    oms.may_trade(principal, body.account_id)
    if oms.risk is None:
        raise ApiError.dependency_unavailable("The risk service")
    intent = oms._intent(principal.tenant_id, body, source="MANUAL", replaces=None)
    await tell_risk_first(oms, intent)
    try:
        seen = await oms.risk.preview(intent)
    except (Unavailable, Refused) as exc:
        raise ApiError.dependency_unavailable("The risk service") from exc
    if seen.estimated_notional is None:
        if seen.quote_stale:
            raise ApiError.stale_data("There is no current price for this instrument, so no estimate can be given.")  # fmt: skip
        raise ApiError.risk_rejected(
            [code.value for code in seen.reason_codes],
            "The risk service cannot assess this order, so no estimate can be given.",
        )
    notional = seen.estimated_notional
    # One read of the instrument serves both the costs and the sharing notice. If it cannot
    # be read here, risk has already refused the order above or says so in its checks.
    instrument = await oms.known_instrument(principal.tenant_id, body.instrument_id)
    sources = await oms.sources_of(principal.tenant_id, body.instrument_id, instrument)
    costs = estimate_fees(Decimal(notional.amount), notional.currency)
    if instrument is not None and instrument.asset_class.value in ("FUTURE", "OPTION"):
        # A future or option is charged by its own schedule, which is in one currency.
        try:
            costs = estimate_contract_fees(
                instrument.asset_class.value, body.side.value, Decimal(notional.amount),
                notional.currency,
            )  # fmt: skip
        except ValueError as exc:
            raise ApiError.unsupported(
                "This contract is not quoted in the currency of the simulated venue's charges, "
                "so it cannot be traded here."
            ) from exc
    return models.OrderPreview.model_validate(
        {
            "estimated_notional": notional,
            "estimated_costs": costs,
            "margin": seen.margin,
            "contract": seen.contract,
            "risk_checks": seen.checks,
            "would_be_accepted": seen.would_be_accepted,
            "reason_codes": seen.reason_codes,
            "quote_stale": seen.quote_stale,
            "mode": "PAPER",
            "simulated": True,
            "sharing_notice": sharing.record_notice([{"price_sources": sources}])
            if sources
            else None,
        }
    )


async def _tell_risk(oms: Oms, tenant_id: str) -> None:
    try:
        await worker.deliver(oms, tenant_id)
    except Exception:  # the worker delivers it on its next pass
        log.exception("could not deliver follow-ups for %s right away", tenant_id)


@router.post("/v1/orders", status_code=202, response_model=models.Order)
async def submit_order(body: models.OrderRequest, principal: CurrentPrincipal, oms: OmsDep) -> Response:  # fmt: skip
    oms.may_trade(principal, body.account_id)
    row, created = await oms.create(principal.tenant_id, body)
    if created:
        row = await oms.process(principal.tenant_id, row["order_id"], manual=body.decision_id is None)  # fmt: skip
        if row["state"] == "UNKNOWN":  # risk locks the reservation now, not at the next pass
            await _tell_risk(oms, principal.tenant_id)
    async with oms.db.tenant(principal.tenant_id) as conn:
        return _answer(await oms.view(conn, row), 202)


@router.get("/v1/orders", response_model=models.OrderPage)
async def list_orders(
    principal: CurrentPrincipal,
    oms: OmsDep,
    account_id: Annotated[str | None, Query(pattern=ID_PATTERN.pattern)] = None,
    state: models.OrderState | None = None,
    bot_id: Annotated[str | None, Query(pattern=ID_PATTERN.pattern)] = None,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
) -> models.OrderPage:
    everything = principal.has_any_role(OVERSEERS)
    if account_id and not oms.may_read(principal, account_id):
        raise ApiError.forbidden("You do not have access to this account.")
    async with oms.db.tenant(principal.tenant_id) as conn:
        rows = await (
            await conn.execute(
                """
                SELECT * FROM orders
                WHERE (%(account)s::text IS NULL OR account_id = %(account)s)
                  AND (%(all)s OR account_id = ANY(%(mine)s))
                  AND (%(state)s::text IS NULL OR state = %(state)s)
                  AND (%(bot)s::text IS NULL OR intent->>'bot_id' = %(bot)s)
                  AND (%(before)s::text IS NULL OR order_id < %(before)s)
                ORDER BY order_id DESC LIMIT %(limit)s
                """,
                {
                    "account": account_id,
                    "all": everything,
                    "mine": sorted(principal.account_ids),
                    "state": state.value if state else None,
                    "bot": bot_id,
                    "before": _cursor(cursor),
                    "limit": limit + 1,
                },
            )
        ).fetchall()
        page = rows[:limit]
        items = [await oms.view(conn, row) for row in page]
    more = len(rows) > limit and page
    next_cursor = base64.urlsafe_b64encode(page[-1]["order_id"].encode()).decode().rstrip("=") if more else None  # fmt: skip
    return models.OrderPage(items=items, next_cursor=next_cursor)


async def _visible(oms: Oms, principal: CurrentPrincipal, order_id: str) -> models.Order:
    order = await oms.get(principal.tenant_id, order_id)
    if order is None or not oms.may_read(principal, order.account_id):
        raise ApiError.not_found("Order")
    return order


@router.get("/v1/orders/{order_id}", response_model=models.Order)
async def get_order(order_id: str, principal: CurrentPrincipal, oms: OmsDep) -> Response:
    return _answer(await _visible(oms, principal, order_id))


@router.post("/v1/orders/{order_id}/cancel", status_code=202, response_model=models.Order)
async def cancel_order(order_id: str, principal: CurrentPrincipal, oms: OmsDep) -> Response:
    order = await _visible(oms, principal, order_id)
    oms.may_trade(principal, order.account_id)
    await oms.cancel(principal.tenant_id, order_id)
    return _answer(await _visible(oms, principal, order_id), 202)


@router.post("/v1/orders/{order_id}/replace", status_code=202, response_model=models.Order)
async def replace_order(order_id: str, body: models.OrderReplace, principal: CurrentPrincipal, oms: OmsDep) -> Response:  # fmt: skip
    row = await oms.replace(principal, order_id, body)
    if row["state"] == "UNKNOWN":
        await _tell_risk(oms, principal.tenant_id)
    return _answer(await _visible(oms, principal, row["order_id"]), 202)
