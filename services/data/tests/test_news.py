"""Headlines as links, from a source whose terms allow it. Evidence for V3-01.01 (news in
market intelligence) and V3-14.05 (no unauthorised scraping). The source here is a
stand-in: no test uses the network."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_data.instruments import load_seed
from aadhi_data.main import create_app
from aadhi_data.news import GDELT_URL, GdeltNews, GdeltSettings, query_for
from aadhi_data.registry import provisional_instrument
from aadhi_sdk.ids import new_id
from fastapi.testclient import TestClient

pytestmark = [pytest.mark.req("V3-01.01", "V3-14.05")]

URL = "/v1/markets/news"


def shown(body: dict[str, Any]) -> dict[str, Any]:
    """The answer without its empty fields."""
    return {name: value for name, value in body.items() if value is not None}


def article(n: int, **changes: Any) -> dict[str, Any]:
    return {
        "url": f"https://www.example-paper.in/markets/story-{n}",
        "url_mobile": "",
        "title": f"Reliance Industries story {n}",
        "seendate": f"20261223T0{n % 6}0000Z",
        "socialimage": "https://images.example-paper.in/x.jpg",
        "domain": "example-paper.in",
        "language": "English",
        "sourcecountry": "India",
    } | changes


class Source:
    """A stand-in for the article search: records each request and answers from a script."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.answer: Any = {"articles": [article(1), article(2), article(3)]}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.answer
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        body = answer if isinstance(answer, str) else json.dumps(answer)
        return httpx.Response(200, content=body.encode())


@pytest.fixture
def world(clock: Any, verifier: Any) -> dict[str, Any]:
    master = load_seed()
    source = Source()
    news = GdeltNews(
        client=httpx.AsyncClient(transport=httpx.MockTransport(source.handler)), clock=clock
    )
    app = create_app(token_verifier=verifier, master=master, clock=clock, news_source=news)

    def ids(symbol: str, venue: str = "NSE") -> str:
        found = master.by_symbol(venue, symbol)
        assert found is not None
        return found.instrument_id

    return {"client": TestClient(app), "source": source, "id": ids, "clock": clock}


def news(
    world: dict[str, Any],
    who: dict[str, str],
    symbol: str = "RELIANCE",
    venue: str = "NSE",
    more: str = "",
) -> dict[str, Any]:
    response = world["client"].get(
        f"{URL}?instrument_id={world['id'](symbol, venue)}{more}", headers=who
    )
    assert response.status_code == 200, response.text
    return shown(response.json())


def test_headlines_are_links_with_their_publisher_and_the_citation(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    body = news(world, trader)
    assert body["available"] is True and body.get("reason") is None
    assert body["as_of"] == world["clock"]().isoformat().replace("+00:00", "Z")
    assert body["source"]["name"] == "GDELT" and "gdeltproject.org" in body["source"]["attribution"]
    assert [i["title"] for i in body["items"]] == [  # newest first
        "Reliance Industries story 3", "Reliance Industries story 2", "Reliance Industries story 1",
    ]  # fmt: skip
    first = body["items"][0]
    assert first == {
        "title": "Reliance Industries story 3",
        "url": "https://www.example-paper.in/markets/story-3",
        "publisher": "example-paper.in",
        "language": "English",
        "country": "India",
        "seen_at": "2026-12-23T03:00:00Z",
    }  # a headline, a link, who published it and when: no article text and no image
    (request,) = world["source"].requests
    assert request.method == "GET" and str(request.url).startswith(GDELT_URL + "?")
    assert dict(request.url.params) == {
        "query": '"Reliance Industries" sourcecountry:india', "mode": "artlist",
        "format": "json", "sort": "datedesc", "timespan": "7d", "maxrecords": "50",
    }  # fmt: skip
    sent = {name.lower() for name in request.headers}
    assert not sent & {"authorization", "cookie"} and not request.content
    assert len(news(world, trader, more="&limit=2")["items"]) == 2
    client = world["client"]
    reliance = world["id"]("RELIANCE")
    assert client.get(f"{URL}?instrument_id={reliance}").status_code == 401
    assert client.get(f"{URL}?instrument_id={reliance}&limit=51", headers=trader).status_code == 422
    assert (
        client.get(f"{URL}?instrument_id={new_id('instrument')}", headers=trader).status_code == 404
    )
    hidden = world["id"]("BTCINR", "COINDCX")
    assert client.get(f"{URL}?instrument_id={hidden}", headers=trader).status_code == 404


def test_one_answer_serves_many_readers_and_the_source_is_left_alone(
    world: dict[str, Any], trader: dict[str, str], stranger: dict[str, str]
) -> None:
    clock, source = world["clock"], world["source"]
    for who in (trader, stranger, trader):
        news(world, who, more="&limit=1")
    assert len(source.requests) == 1
    clock.advance(minutes=14)
    news(world, trader)
    assert len(source.requests) == 1
    clock.advance(minutes=2)
    assert news(world, trader)["as_of"] == clock().isoformat().replace("+00:00", "Z")
    assert len(source.requests) == 2
    # Another instrument straight away would be a second request inside the source's
    # five-second rule, so it is not sent.
    assert news(world, trader, "TCS") == {
        "available": False,
        "reason": "SOURCE_UNAVAILABLE",
        "items": [],
    }
    assert len(source.requests) == 2
    clock.advance(seconds=7)
    assert news(world, trader, "TCS")["available"] is True
    assert (
        dict(source.requests[-1].url.params)["query"]
        == '"Tata Consultancy Services" sourcecountry:india'
    )


@pytest.mark.parametrize(
    "broken",
    [
        httpx.ConnectTimeout("slow"),
        httpx.Response(500, content=b"oops"),
        httpx.Response(302, headers={"Location": "https://elsewhere.example/"}),
        "Please limit requests to one every 5 seconds or contact us for larger queries.",
        '["not", "an", "object"]',
        '{"articles": "none"}',
        "{" * 50_000,
    ],
)
def test_a_failing_source_shows_the_last_answer_with_its_age_then_nothing(
    world: dict[str, Any], trader: dict[str, str], broken: Any
) -> None:
    clock, source = world["clock"], world["source"]
    good = news(world, trader)
    source.answer = broken
    clock.advance(minutes=20)
    late = news(world, trader)
    assert late["available"] is True and late["items"] == good["items"]
    assert late["as_of"] == good["as_of"]  # it says how old it is
    sent = len(source.requests)
    clock.advance(seconds=10)
    news(world, trader)
    assert len(source.requests) == sent  # after a failure the source is given time
    clock.advance(hours=7)
    gone = news(world, trader)
    assert gone == {"available": False, "reason": "SOURCE_UNAVAILABLE", "items": []}
    assert "oops" not in json.dumps(gone) and "limit requests" not in json.dumps(gone)
    source.answer = {"articles": [article(4)]}
    clock.advance(minutes=20)
    assert [i["title"] for i in news(world, trader)["items"]] == ["Reliance Industries story 4"]


def test_third_party_text_is_cleaned_and_bad_rows_are_dropped(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    world["source"].answer = {
        "articles": [
            article(1, title="  Tidy\u202e \u0000headline\n\twith   <b>markup</b>\u200b  "),
            article(2, title="x" * 400),
            article(
                3, title="Reliance Industries story 1 "
            ),  # the same headline again? no: different
            article(1),  # the same link twice
            article(4, title=""),
            article(4, title=None),
            article(5, url="javascript:alert(1)"),
            article(5, url="https://user:secret@example-paper.in/a"),
            article(5, url="https://example-paper.in:8443/a"),
            article(5, url="ftp://example-paper.in/a"),
            article(5, url="https://localhost/a"),
            article(5, url="https://10.0.0.1/admin"),
            article(5, url="https://example-paper.in/a b"),
            article(5, url="https://example-paper.in/" + "a" * 2000),
            article(5, seendate="yesterday"),
            article(5, seendate="20301223T000000Z"),  # the future
            article(5, seendate="20200101T000000Z"),  # far too old for a seven-day search
            "not an article",
            {"title": "no link"},
            article(0, language=None, sourcecountry=7, url="http://plain.example-paper.in/z"),
        ]
    }
    items = news(world, trader)["items"]
    titles = [i["title"] for i in items]
    assert "Tidy headline with <b>markup</b>" in titles  # kept as text, for the screen to escape
    assert "x" * 300 in titles and all(len(t) <= 300 for t in titles)
    assert len(items) == 4
    assert {i["url"] for i in items} == {
        "https://www.example-paper.in/markets/story-1",
        "https://www.example-paper.in/markets/story-2",
        "https://www.example-paper.in/markets/story-3",
        "http://plain.example-paper.in/z",
    }
    plain = next(i for i in items if i["url"].startswith("http://plain"))
    assert (plain["publisher"], plain.get("language"), plain.get("country")) == (
        "plain.example-paper.in", None, None,
    )  # fmt: skip
    assert "socialimage" not in json.dumps(items) and "images." not in json.dumps(items)


def test_no_news_is_invented_for_simulated_or_unnamed_instruments(
    world: dict[str, Any], trader: dict[str, str]
) -> None:
    nothing = {"available": False, "reason": "NO_NEWS_FOR_INSTRUMENT", "items": []}
    assert news(world, trader, "SIMBANK", "SIM") == nothing
    assert news(world, trader, "BTCINR", "SIM") == nothing
    assert world["source"].requests == []
    master = load_seed()

    def query(symbol: str, venue: str) -> str | None:
        found = master.by_symbol(venue, symbol)
        assert found is not None
        return query_for(found)

    assert query("SIMBANK", "SIM") is None
    assert query("HDFCBANK", "NSE") == '"HDFC Bank" sourcecountry:india'
    assert query("BTCINR", "COINDCX") == "bitcoin"
    assert query("XRPINR", "COINDCX") == "(xrp OR ripple)"
    assert query_for(provisional_instrument("NSE", "DMART", "INE192R01011")) is None
    for found in master.all():  # a name can never add a search operator of its own
        built = query_for(found)
        if built and found.venue in {"NSE", "BSE"}:
            assert built.count('"') == 2 and built.endswith(" sourcecountry:india")
            assert ":" not in built.split('"')[1] and "(" not in built


def test_news_is_off_unless_switched_on(
    monkeypatch: pytest.MonkeyPatch, verifier: Any, trader: dict[str, str]
) -> None:
    master = load_seed()
    reliance = master.by_symbol("NSE", "RELIANCE")
    assert reliance is not None
    monkeypatch.delenv("AADHI_DATA_NEWS_ENABLED", raising=False)
    client = TestClient(create_app(token_verifier=verifier, master=master))
    off = client.get(f"{URL}?instrument_id={reliance.instrument_id}", headers=trader)
    assert off.status_code == 200
    assert shown(off.json()) == {"available": False, "reason": "OFF", "items": []}


def test_the_source_is_asked_politely(clock: Any) -> None:
    settings = GdeltSettings()
    assert settings.spacing >= timedelta(seconds=5) and settings.timespan == "7d"
    assert GDELT_URL == "https://api.gdeltproject.org/api/v2/doc/doc"
    assert models.NewsSource.model_validate(
        {"name": "GDELT", "url": "https://www.gdeltproject.org/", "attribution": "x"}
    )
