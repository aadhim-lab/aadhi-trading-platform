"""AT-01, the rules every operation keeps, tried on every operation the services serve
(Version 3.0 section 13.1). ``busy`` has just used each of them once, successfully."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aadhi_contracts import models

pytestmark = [pytest.mark.at("AT-01"), pytest.mark.req("V3-13.01")]

MOMENT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d")


CONTRACT = Path(__file__).parents[3] / "packages/contracts/dist/openapi.json"


def lists_with_pages() -> set[str]:
    """The operations that take a cursor, as the contract has them."""
    paths = json.loads(CONTRACT.read_text(encoding="utf-8"))["paths"]
    return {
        operation["operationId"]
        for path in paths.values()
        for operation in path.values()
        if isinstance(operation, dict)
        and any("cursor" in json.dumps(p).lower() for p in operation.get("parameters", []))
    }


def values(document: Any, at: str = "") -> Iterator[tuple[str, Any]]:
    """Every single value of an answer with the name it stands under."""
    if isinstance(document, dict):
        for key, value in document.items():
            yield from values(value, str(key))
    elif isinstance(document, list):
        for value in document:
            yield from values(value, at)
    else:
        yield at, document


def lasting(entries: list[Any]) -> list[Any]:
    """The entries without the moment they were worked out for this answer."""
    return [{k: v for k, v in entry.items() if k != "as_of"} for entry in entries]


def structured(answer: Any, name: str) -> models.Problem:
    assert answer.headers["content-type"].startswith("application/problem+json"), name
    problem = models.Problem.model_validate(answer.json())
    assert problem.status == answer.status_code and problem.trace_id, name
    return problem


async def answered(platform: Any, busy: Any) -> list[tuple[Any, Any, Any]]:
    """Every reading request again, by whoever in the organisation may make it."""
    found = []
    services = [await platform.service(name, busy.tenant_id) for name in platform.service_secrets]
    for sent in busy.sent:
        if sent.operation.method != "GET":
            continue
        for who in [busy.manager, busy.officer, busy.admin, *services]:
            answer = await platform.send(sent, who)
            if answer.is_success:
                found.append((sent, who, answer))
                break
    return found


@pytest.mark.scenario("AT-01.17")
async def test_every_answer_gives_exact_figures_and_times_in_utc(platform: Any, busy: Any) -> None:
    """No answer holds a floating-point number, and every time in one is in UTC and says so.
    Every address names the version of the API."""
    seen, moments = set(), 0
    for sent, _, answer in await answered(platform, busy):
        if "json" not in answer.headers.get("content-type", ""):
            continue
        name = sent.operation.operation_id
        assert sent.path.startswith(("/v1/", "/internal/v1/")), f"{name} says no version"
        seen.add(name)
        for at, value in values(json.loads(answer.text)):
            assert not isinstance(value, float), f"{name}: {at} is a floating-point number"
            if isinstance(value, str) and MOMENT.match(value):
                assert datetime.fromisoformat(value).utcoffset() == timedelta(0), f"{name}: {at} is {value}"  # fmt: skip
                moments += 1
    assert len(seen) > 60 and moments > 200


@pytest.mark.scenario("AT-01.17")
async def test_every_list_can_be_read_a_page_at_a_time(platform: Any, busy: Any) -> None:
    """Every list that has pages gives the same entries in the same order one by one as all at
    once, and a cursor somebody made up is refused."""
    pages, paged, accepted = lists_with_pages(), set(), set()
    for sent, who, _ in await answered(platform, busy):
        name = sent.operation.operation_id
        if name not in pages:
            continue
        params = {k: v for k, v in (sent.params or {}).items() if k not in {"limit", "cursor"}}

        async def page(more: dict[str, str]) -> Any:
            again = type(sent)(sent.operation, sent.path, {**params, **more}, None, None, None, sent.headers)  # noqa: B023  # fmt: skip
            return await platform.send(again, who)  # noqa: B023

        with platform.market_standing_still():  # the same prices on every page
            everything = (await page({})).json()
            one_by_one: list[Any] = []
            cursor = None
            while True:
                part = await page({"limit": "1", **({"cursor": cursor} if cursor else {})})
                assert part.is_success, f"{name}: {part.text}"
                assert len(part.json()["items"]) <= 1, name
                one_by_one += part.json()["items"]
                cursor = part.json().get("next_cursor")
                if cursor is None or len(one_by_one) >= 12:
                    break
            assert lasting(one_by_one) == lasting(everything["items"][: len(one_by_one)]), name
            if cursor is None and not everything.get("next_cursor"):
                assert len(one_by_one) == len(everything["items"]), name
        made_up = await page({"cursor": "not-a-cursor"})
        if made_up.is_success:
            accepted.add(name)
        else:
            assert made_up.status_code in {400, 422}, f"{name}: {made_up.status_code}"
            structured(made_up, name)
        paged.add(name)
    assert not accepted, f"these take any text for a cursor: {accepted}"
    assert paged == pages & platform.implemented(), "every list with pages was tried"


@pytest.mark.scenario("AT-01.17")
async def test_every_change_needs_its_own_key(platform: Any, busy: Any) -> None:
    """A change without an idempotency key, or with one that is too short to be anybody's own,
    is refused with a structured error before anything happens."""
    before = platform.everything_of(busy.tenant_id)
    tried = set()
    for sent in busy.sent:
        operation = sent.operation
        if not operation.idempotency_key or operation.operation_id in tried:
            continue
        for who in (busy.manager, busy.officer, busy.admin):
            for key in (None, "x"):
                files = {"file": ("a.csv", sent.file)} if sent.file else None
                answer = await platform.http[operation.owner].request(
                    operation.method, sent.path, params=sent.params, json=sent.json, data=sent.data,
                    files=files, headers={**who.headers, **({"Idempotency-Key": key} if key else {})},
                )  # fmt: skip
                assert not answer.is_success, operation.operation_id
                structured(answer, operation.operation_id)
        tried.add(operation.operation_id)
    assert len(tried) > 40
    assert platform.everything_of(busy.tenant_id) == before
