"""AT-14.07: who may approve a strategy version. All services run together."""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_contracts import models

from .._platform import Platform, Workspace

R = models.Role


@pytest.mark.scenario("AT-14.07")
@pytest.mark.req("V3-06.07")
async def test_nobody_approves_the_strategy_they_wrote(
    platform: Platform, organisation: Workspace
) -> None:
    """The author holds the reviewing role as well, and may approve what others wrote. Their
    own version stays unapproved, whatever they send, until a second person decides."""
    p, ws = platform, organisation
    author = await p.member(ws.admin, R.RESEARCHER, R.RISK_OFFICER)
    found = (await p.call("listStrategyTemplates", author))["items"]
    template = next(t for t in found if t["kind"] == "TREND_FOLLOWING")
    spec, kind = template["spec"], template["kind"]

    async def version_of(who: Any) -> dict[str, Any]:
        made = await p.call(
            "createStrategy", who, json={"name": "Trend", "kind": kind, "spec": spec}
        )
        version: dict[str, Any] = await p.call(
            "createStrategyVersion", who, strategy_id=made["strategy_id"], json={"spec": spec}
        )
        return version

    async def decide(who: Any, version: dict[str, Any], decision: str = "APPROVE") -> Any:
        body = {"spec_hash": version["spec_hash"], "decision": decision}
        return await p.ask(
            "decideStrategyVersion", who, json=body,
            strategy_version_id=version["strategy_version_id"],
        )  # fmt: skip

    async def review(version: dict[str, Any]) -> dict[str, Any] | None:
        detail = await p.call(
            "getStrategyVersion", ws.officer, strategy_version_id=version["strategy_version_id"]
        )
        kept: dict[str, Any] | None = detail["version"].get("review")
        return kept

    theirs, own = await version_of(ws.manager), await version_of(author)
    assert (await decide(author, theirs)).status_code == 200
    for _ in range(2):
        refused = await decide(author, own)
        assert refused.status_code == 403 and "second person" in refused.json()["detail"]
    assert await review(own) is None

    assert (await decide(ws.officer, own)).status_code == 200
    kept = await review(own)
    assert kept is not None and kept["status"] == "APPROVED" and kept["independent"] is True
    assert kept["decided_by"] == ws.officer.user_id != author.user_id
