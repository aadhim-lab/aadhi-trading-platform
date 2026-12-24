"""A person's own switch for product analytics, and the counts their apps send."""

from __future__ import annotations

from aadhi_contracts import models
from aadhi_sdk import idempotency
from aadhi_sdk.errors import ApiError
from fastapi import APIRouter, Request, Response

from aadhi_control import product_analytics
from aadhi_control.context import ControlDep, CurrentCaller

router = APIRouter()


@router.get("/v1/me/product-analytics", response_model=models.ProductAnalytics)
async def get_product_analytics(
    caller: CurrentCaller, control: ControlDep
) -> models.ProductAnalytics:
    async with control.db.tenant(caller.tenant_id) as conn:
        return await product_analytics.state(conn, caller.user_id)


@router.put("/v1/me/product-analytics", response_model=models.ProductAnalytics)
async def set_product_analytics(
    body: models.ProductAnalyticsChoice, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:  # fmt: skip
    if body.notice_version != product_analytics.NOTICE_VERSION:
        raise ApiError.conflict("The notice has changed. Show the current one and ask again.")
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn, caller.tenant_id, key, "setProductAnalytics",
            {"user_id": caller.user_id, **body.to_wire()},
        )  # fmt: skip
        if replay is not None:
            return replay.response()
        chosen = await product_analytics.answer(
            conn, caller.tenant_id, caller.user_id, body.allowed
        )
        return await idempotency.complete(conn, caller.tenant_id, key, 200, chosen)


@router.post("/v1/product-events", response_model=models.ProductEventsResult)
async def record_product_events(
    body: models.ProductEvents, request: Request, caller: CurrentCaller, control: ControlDep
) -> Response:
    key = idempotency.key_of(request)
    async with control.db.tenant(caller.tenant_id) as conn:
        replay = await idempotency.begin(
            conn, caller.tenant_id, key, "recordProductEvents",
            {"user_id": caller.user_id, **body.to_wire()},
        )  # fmt: skip
        if replay is not None:
            return replay.response()
        counted = await product_analytics.record(
            conn, caller.tenant_id, caller.user_id, body.client, body.screens
        )
        result = models.ProductEventsResult(counted=counted)
        return await idempotency.complete(conn, caller.tenant_id, key, 200, result)
