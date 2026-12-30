"""Anybody may have a record checked (ADR 0091), and nobody can hold up signing with it."""

from __future__ import annotations

import asyncio
import json
import os
from concurrent.futures.process import BrokenProcessPool
from typing import Any

import httpx
import pytest
from aadhi_passport import checker

pytestmark = [pytest.mark.req("V3-27.06"), pytest.mark.at("AT-19")]
VERIFY = "/v1/passport/verify"


def test_somebody_without_an_account_gets_the_same_answer(world: Any) -> None:
    manifest = world.manifest(world.approved()[0])
    signed_in = world.client.post(VERIFY, json=manifest, headers=world.headers("trader")).json()
    assert signed_in["status"] == "VALID"
    assert world.client.post(VERIFY, json=manifest).json() == signed_in
    # A token that has ended or was made up is no reason to refuse a check.
    old = world.client.post(VERIFY, json=manifest, headers={"Authorization": "Bearer ended"})
    assert old.json() == signed_in


def test_a_name_that_stands_twice_is_an_altered_record(memory_world: Any) -> None:
    text = json.dumps(memory_world.manifest(memory_world.approved()[0]))
    assert memory_world.client.post(VERIFY, content=text).json()["status"] == "VALID"
    # The last of the two is the genuine one, so a plain reading of the file would pass.
    twice = text.replace('"side": ', '"side": "SELL", "side": ', 1)
    assert twice != text and json.loads(twice) == json.loads(text)
    answer = memory_world.client.post(VERIFY, content=twice).json()
    assert (answer["valid"], answer["status"]) == (False, "TAMPERED")


@pytest.mark.parametrize("token", [None, "trader"])
@pytest.mark.parametrize(
    "text", [b"", b"{not json", b"\xff\xfe\x00", b"[" * 400_000, b'{"a":' * 80_000]
)
def test_what_is_not_json_is_refused_in_words(memory_world: Any, token: Any, text: bytes) -> None:
    headers = memory_world.headers(token) if token else {}
    answer = memory_world.client.post(VERIFY, content=text, headers=headers)
    assert answer.status_code == 422 and answer.json()["detail"] == "The request body is not JSON."


@pytest.mark.parametrize("depth", [500, 900, 5_000, 40_000])
def test_a_record_nested_very_deeply_is_answered(memory_world: Any, depth: int) -> None:
    manifest = memory_world.manifest(memory_world.approved()[0])
    manifest["events"][0]["payload"]["side"] = "DEEP"
    text = json.dumps(manifest).replace('"DEEP"', "[" * depth + "]" * depth)
    answer = memory_world.client.post(VERIFY, content=text)
    assert answer.status_code == 422 or answer.json()["status"] == "TAMPERED"


def test_a_stranger_may_send_less_than_somebody_with_an_account(memory_world: Any) -> None:
    client = memory_world.client
    for headers, limit in (
        ({}, checker.MAX_STRANGER_BYTES),
        (memory_world.headers("trader"), checker.MAX_ACCOUNT_BYTES),
    ):
        text = b'{"a": "' + b"x" * (limit - 9) + b'"}'
        assert len(text) == limit
        assert client.post(VERIFY, content=text, headers=headers).json()["status"] == "TAMPERED"
        refused = client.post(VERIFY, content=text + b" ", headers=headers)
        assert refused.status_code == 422 and "too large" in refused.json()["detail"]


def test_strangers_wait_for_each_other_and_hold_up_nobody_else(
    memory_world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the checks of strangers do not end, others wait up to the limit and the rest are
    told to come back. Somebody with an account is answered, and so are the keys."""
    app = memory_world.client.app
    real = checker.STRANGERS.run

    async def scene() -> None:
        hold = asyncio.Event()

        async def slow(text: bytes, keys: Any) -> Any:
            await hold.wait()
            return await real(text, keys)

        monkeypatch.setattr(checker.STRANGERS, "run", slow)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://passport"
        ) as http:
            waiting = [
                asyncio.create_task(http.post(VERIFY, content=b"{}"))
                for _ in range(checker.MAX_STRANGERS + 3)
            ]
            await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED, timeout=10)
            mine = await asyncio.wait_for(
                http.post(VERIFY, content=b"{}", headers=memory_world.headers("trader")), 30
            )
            assert mine.status_code == 200
            assert (await asyncio.wait_for(http.get("/v1/passport/keys"), 5)).status_code == 200
            hold.set()
            answers = await asyncio.gather(*waiting)
            refused = [a for a in answers if a.status_code == 429]
            assert len(refused) == 3 and all(a.headers["retry-after"] == "5" for a in refused)
            assert [a.status_code for a in answers].count(200) == checker.MAX_STRANGERS
            assert (await http.post(VERIFY, content=b"{}")).status_code == 200

    asyncio.run(scene())


def test_checks_run_outside_the_service_without_its_settings(
    memory_world: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The process that reads a stranger's file is not the one that signs. It has none of the
    service's settings and has not even loaded the signer. When it ends, the caller is told so
    and the next check works."""
    monkeypatch.setenv("AADHI_PASSPORT_KEY_FILE", "/run/secrets/passport_keys")
    monkeypatch.setattr(checker, "STRANGERS", checker.Lane(most=8, limit=1000))
    client = memory_world.client
    assert client.post(VERIFY, content=b"{}").json()["status"] == "TAMPERED"
    pool = checker.STRANGERS._pool
    assert pool is not None
    assert pool.submit(os.getpid).result() != os.getpid()
    assert pool.submit(os.getenv, "AADHI_PASSPORT_KEY_FILE").result() is None
    loaded = "[m for m in ('aadhi_passport.signer', 'aadhi_passport.service') if m in __import__('sys').modules]"
    assert pool.submit(eval, loaded).result() == []

    with pytest.raises(BrokenProcessPool):
        pool.submit(os._exit, 1).result()
    assert client.post(VERIFY, content=b"{}").status_code == 503
    assert client.post(VERIFY, content=b"{}").json()["status"] == "TAMPERED"
