"""``proposeRebalance`` of ``packages/contracts/openapi/oms.yaml``. The tenant comes from the
verified token."""

from __future__ import annotations

from typing import Annotated

from aadhi_contracts import models
from aadhi_sdk.auth import CurrentPrincipal
from fastapi import APIRouter, Depends, Request

from aadhi_oms.rebalance.core import Rebalancer

router = APIRouter()


def _rebalancer(request: Request) -> Rebalancer:
    rebalancer: Rebalancer = request.app.state.rebalancer
    return rebalancer


@router.post("/v1/rebalances/proposal", response_model=models.RebalanceProposal)
async def propose_rebalance(
    body: models.RebalanceRequest,
    request: Request,
    principal: CurrentPrincipal,
    rebalancer: Annotated[Rebalancer, Depends(_rebalancer)],
) -> models.RebalanceProposal:
    """The orders that would bring the account to its weights. Nothing is kept or sent."""
    return await rebalancer.propose(
        principal, body, authorization=request.headers.get("authorization", "")
    )
