"""A bot that stopped by itself is on the bell until a person deals with it (ADR 0051)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk.events import new_event
from aadhi_sdk.ids import new_id

from .conftest import Person, World
from .test_account_notices import notices, open_account, see
from .test_alerts import deliver

pytestmark = pytest.mark.req("V3-09.25", "V3-01.05")


class Told:
    """The state events one bot publishes."""

    def __init__(self, world: World, person: Person) -> None:
        self.world, self.person = world, person
        self.account, self.bot = open_account(world, person), new_id("bot")

    def event(self, state: str, sequence: int, reason: str | None = None) -> models.EventEnvelope:
        bot = models.Bot.model_validate(
            {
                "bot_id": self.bot, "name": "Guided: Trend", "account_id": self.account,
                "kind": "TREND_FOLLOWING", "strategy_version_id": new_id("strategy_version"),
                "mandate_id": new_id("mandate"), "instrument_ids": [new_id("instrument")],
                "schedule": {"kind": "CONTINUOUS"}, "state": state, "state_reason": reason,
                "created_at": datetime.now(UTC), "mode": "PAPER", "simulated": True,
            }
        )  # fmt: skip
        return new_event("bot.state/v1", bot, producer="oms", correlation_id=self.bot,
                         sequence=sequence, tenant_id=self.person.tenant_id)  # fmt: skip

    def tell(self, state: str, sequence: int, reason: str | None = None) -> dict[str, Any]:
        sent = deliver(self.world, "oms", self.person.tenant_id, self.event(state, sequence, reason))  # fmt: skip
        assert sent.status_code == 200, sent.text
        return dict(sent.json())


@pytest.mark.parametrize("state", ["HALTED", "ERROR"])
def test_a_bot_that_stopped_by_itself_is_shown_until_a_person_acts(world: World, state: str) -> None:  # fmt: skip
    person = world.new_workspace("INDIVIDUAL")
    told = Told(world, person)
    assert told.tell("RUNNING", 1)["ignored"] == 1
    assert told.tell(state, 2, "The strategy was suspended.")["raised"] == 1
    assert told.tell(state, 2, "The strategy was suspended.")["ignored"] == 1, "sent twice"
    page = notices(world, person)
    [notice] = page["items"]
    assert (notice["kind"], notice["status"], notice["simulated"]) == ("BOT_STOPPED", "OPEN", True)
    assert "Guided: Trend" in notice["detail"] and "The strategy was suspended." in notice["detail"]
    assert page["unacknowledged_count"] == 1
    assert see(world, person, notice["notice_id"]).status_code == 200
    assert told.tell("RUNNING", 3)["resolved"] == 1
    assert told.tell(state, 2)["ignored"] == 1, "an old event opens nothing again"
    # Stopping once more is news once more.
    assert told.tell(state, 4, "Risk refused 5 orders of the bot in a row.")["raised"] == 1
    page = notices(world, person)
    assert len(page["items"]) == 1 and page["unacknowledged_count"] == 1
    assert page["items"][0]["acknowledged_at"] is None and "5 orders" in page["items"][0]["detail"]


def test_what_a_person_did_is_no_news_and_strangers_see_nothing(world: World) -> None:
    admin, stranger = world.new_workspace(), world.new_workspace()
    trader = world.invite(admin, ["TRADER_OPERATOR"])
    told = Told(world, admin)
    for sequence, state in enumerate(("STOPPED", "RUNNING", "PAUSED", "STOPPED"), start=1):
        assert told.tell(state, sequence)["ignored"] == 1
    assert notices(world, admin)["items"] == []
    told.tell("HALTED", 9, "Trading is halted.")
    assert len(notices(world, admin)["items"]) == 1
    for person in (trader, stranger):
        assert notices(world, person)["items"] == []
