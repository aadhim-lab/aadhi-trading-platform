"""Roles, separation of duties and the mode ceiling (Version 3.0 section 3.1)."""

from __future__ import annotations

import pytest
from aadhi_contracts import models
from aadhi_control import policy
from aadhi_sdk import safety
from aadhi_sdk.errors import ApiError
from hypothesis import given
from hypothesis import strategies as st

R = models.Role
pytestmark = [pytest.mark.at("AT-01")]


@pytest.mark.req("V3-03.11")
@pytest.mark.parametrize(
    "roles",
    [
        [R.RISK_OFFICER, R.TRADER_OPERATOR],
        [R.RISK_OFFICER, R.PORTFOLIO_MANAGER],
        [R.COMPLIANCE_OFFICER, R.TRADER_OPERATOR],
        [R.COMPLIANCE_OFFICER, R.PORTFOLIO_MANAGER, R.RESEARCHER],
    ],
)
def test_whoever_sets_or_reviews_limits_cannot_also_trade(roles: list[models.Role]) -> None:
    with pytest.raises(ApiError) as refused:
        policy.check_roles("ORGANIZATION", roles)
    assert refused.value.reason_codes == ["SEPARATION_OF_DUTIES"]


@pytest.mark.req("V3-03.07", "V3-03.08")
def test_platform_roles_are_never_granted_by_a_workspace() -> None:
    for role in (R.PLATFORM_SUPPORT, R.STRATEGY_PUBLISHER):
        with pytest.raises(ApiError) as refused:
            policy.check_roles("ORGANIZATION", [R.RESEARCHER, role])
        assert refused.value.status == 403


@pytest.mark.req("V3-03.01")
def test_a_personal_workspace_has_fixed_roles() -> None:
    with pytest.raises(ApiError):
        policy.check_roles("INDIVIDUAL", [R.RESEARCHER])
    with pytest.raises(ApiError):
        policy.check_roles("ORGANIZATION", [R.RETAIL_TRADER])
    assert R.RETAIL_TRADER in policy.INDIVIDUAL_OWNER_ROLES


@pytest.mark.req("V3-03.10", "V3-03.07", "V3-03.02", "V3-03.05")
@given(roles=st.sets(st.sampled_from(list(R))))
def test_no_set_of_roles_ever_reaches_a_live_mode(roles: set[models.Role]) -> None:
    ceiling = policy.mode_ceiling(roles)
    assert safety.is_simulated(ceiling)
    trades = bool(roles & policy.TRADING_ROLES)
    assert ceiling is (models.ExecutionMode.PAPER if trades else models.ExecutionMode.RESEARCH)
    by_name = {s.surface: s for s in policy.surfaces(roles)}
    assert by_name["live_trading"].enabled is False
    assert by_name["live_trading"].reason_code == "LIVE_TRADING_DISABLED"
    assert by_name["paper_trading"].enabled is trades
    # An administrator, a risk officer or a researcher alone cannot trade.
    if roles <= {R.TENANT_ADMIN, R.RISK_OFFICER, R.COMPLIANCE_OFFICER, R.RESEARCHER}:
        assert not trades
