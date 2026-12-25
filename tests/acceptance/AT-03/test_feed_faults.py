"""AT-03, market data: a broken feed is marked, never hidden, and stops new orders.

The data service runs with the platform and its simulated feed is made to misbehave. The
tests look at what people are served, at what the service publishes for others, and at what
risk then decides.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import pytest
from aadhi_data.synthetic.faults import Fault

pytestmark = [pytest.mark.at("AT-03"), pytest.mark.req("V3-07.02", "V3-07.04", "V3-06.05")]


class Tape:
    """One instrument as a person sees it, and what the service has published about it."""

    def __init__(self, platform: Any, who: Any, instrument: str) -> None:
        self.p, self.who, self.instrument = platform, who, instrument

    async def ask(self, **later: float) -> dict[str, Any]:
        self.p.advance(**later)
        page = await self.p.call("getQuotes", self.who, params={"instrument_ids": self.instrument})
        [quote] = page["items"]
        return quote  # type: ignore[no-any-return]

    def _published(self, topic: str) -> list[dict[str, Any]]:
        events = self.p.apps["data"].state.event_sink.events(topic)
        return [e.to_wire()["payload"] for e in events if e.partition_key == self.instrument]

    @property
    def quotes(self) -> list[dict[str, Any]]:
        return self._published("market.quote/v1")

    @property
    def issues(self) -> list[dict[str, Any]]:
        return self._published("market.quality/v1")


@pytest.fixture
async def tape(platform: Any) -> Tape:
    who = await platform.workspace("INDIVIDUAL")
    found = await platform.call("listInstruments", who, params={"q": "BTCINR", "venue": "SIM"})
    return Tape(platform, who, found["items"][0]["instrument_id"])


def moment(text: str) -> datetime:
    return datetime.fromisoformat(text)


@pytest.mark.scenario("AT-03.01")
@pytest.mark.req("V3-07.07")
async def test_a_gap_is_reported_with_its_limits_and_not_filled(tape: Tape) -> None:
    """Two minutes without data: the quality record names the last quote before and the
    first after, and no quote is published for the time in between."""
    before = await tape.ask()
    after = await tape.ask(minutes=2)
    assert after["stale"] is False and after["sequence"] > before["sequence"]
    [gap] = tape.issues
    assert gap["kind"] == "GAP"
    for edge in (before, after):
        assert moment(edge["as_of"]).isoformat() in gap["detail"]
    times = [moment(q["as_of"]) for q in tape.quotes]
    assert times == [moment(before["as_of"]), moment(after["as_of"])]


@pytest.mark.scenario("AT-03.02")
async def test_duplicates_are_dropped_and_a_late_tick_rewrites_nothing(tape: Tape) -> None:
    """A tick that comes twice is published once. A tick that comes late is refused, leaves
    a record of itself, and what was already published stays as it was."""
    await tape.ask()
    latest = await tape.ask(seconds=1)
    published = tape.quotes
    assert len(published) == 2 and tape.issues == []

    tape.p.feed.then(Fault.REPEAT)
    assert await tape.ask(seconds=1) == latest
    assert tape.quotes == published and tape.issues == [], "a duplicate is not even an issue"

    tape.p.feed.then(Fault.REWIND)
    assert await tape.ask(seconds=1) == latest, "the older tick does not replace the newer"
    assert tape.quotes == published
    [late] = tape.issues
    assert late["kind"] == "OUT_OF_ORDER"
    assert str(published[0]["sequence"]) in late["detail"], "the record names the late tick"
    assert str(latest["sequence"]) in late["detail"]

    onward = await tape.ask(seconds=1)
    sequences = [q["sequence"] for q in tape.quotes]
    assert sequences == sorted(set(sequences)) and sequences[-1] == onward["sequence"]


@pytest.mark.scenario("AT-03.03")
async def test_after_a_disconnect_the_feed_resumes_and_marks_what_it_missed(tape: Tape) -> None:
    """The feed is down for a minute. Meanwhile the last quote is served marked stale; on
    return the missed minute is on record and nothing is published twice."""
    last = await tape.ask()
    tape.p.feed.then(*[Fault.DOWN] * 6)
    for _ in range(6):
        held = await tape.ask(seconds=10)
        assert held == last | {"stale": True}, "the last good quote, and it says so"
    back = await tape.ask(seconds=1)
    assert back["stale"] is False and moment(back["as_of"]) - moment(last["as_of"]) > timedelta(
        minutes=1
    )
    assert [i["kind"] for i in tape.issues] == ["STALE", "GAP"]
    missed = tape.issues[-1]["detail"]
    assert moment(last["as_of"]).isoformat() in missed
    assert moment(back["as_of"]).isoformat() in missed

    tape.p.feed.then(Fault.REPEAT)
    await tape.ask(seconds=1)
    sequences = [q["sequence"] for q in tape.quotes]
    assert sequences == [last["sequence"], back["sequence"]], "no duplicate after the return"


@pytest.mark.req("V3-05.09", "V3-11.09")
@pytest.mark.scenario("AT-03.06")
async def test_stale_data_stops_new_orders_on_that_instrument_only(
    platform: Any, organisation: Any
) -> None:
    """One instrument's prices stop. Risk, asking the data service itself, refuses its
    orders with STALE_DATA, still approves another instrument, and approves the first
    again once its prices are back."""
    ws = organisation
    found = await platform.call("listInstruments", ws.manager, params={"q": "ETHINR", "venue": "SIM"})  # fmt: skip
    other = found["items"][0]["instrument_id"]
    assert other != ws.instrument
    assert (await ws.reserve())["outcome"] == "APPROVED"

    priced = await ws.intent()
    platform.feed.silent.add(ws.instrument)
    platform.advance(seconds=30)
    refused = await ws.reserve(limit_price=priced["limit_price"])
    assert refused["outcome"] == "REJECTED" and "STALE_DATA" in refused["reason_codes"]
    assert refused["reservation"] is None

    affected, ws.instrument = ws.instrument, other
    # The account holds an approval on the stale instrument too, so use a clean account.
    fresh = await ws.another_account()
    healthy = await ws.reserve(account_id=fresh)
    assert healthy["outcome"] == "APPROVED", healthy["checks"]

    ws.instrument = affected
    platform.feed.silent.clear()
    back = await ws.reserve()
    assert back["outcome"] == "APPROVED", back
