"""A file announced before it is uploaded (V3-28.06): one upload, of that file, by that person."""

from __future__ import annotations

import hashlib
import io
from datetime import timedelta
from typing import Any

import pytest
from aadhi_ingress import service

from .conftest import ACCOUNT_A1, ACCOUNT_A2, ACCOUNT_B1
from .test_imports import ROWS, auth, csv

pytestmark = [pytest.mark.req("V3-28.06"), pytest.mark.at("AT-21")]
SOURCE = "ZERODHA_TRADEBOOK_CSV"
FILE = csv(*ROWS)


def announce(
    world: dict[str, Any], data: bytes = FILE, *, user: str = "alice", **other: Any
) -> Any:
    body = {
        "account_id": ACCOUNT_A1,
        "source": SOURCE,
        "file_sha256": hashlib.sha256(data).hexdigest(),
        "file_bytes": len(data),
    } | other
    return world["client"].post(
        "/v1/imports/upload-sessions", json=body, headers={"Authorization": f"Bearer {user}"}
    )


def send(
    world: dict[str, Any], token: str, data: bytes = FILE, *, user: str = "alice",
    account: str = ACCOUNT_A1, source: str = SOURCE, key: str | None = None,
) -> Any:  # fmt: skip
    return world["client"].post(
        "/v1/imports",
        data={"account_id": account, "source": source, "upload_token": token},
        files={"file": ("tradebook", io.BytesIO(data), "application/octet-stream")},
        headers=auth(user, key),
    )


def test_a_token_takes_the_announced_file_once(world: dict[str, Any]) -> None:
    session = announce(world)
    assert session.status_code == 201
    token = session.json()["upload_token"]
    first = send(world, token, key="the-first-upload-0001")
    assert first.status_code == 201 and first.json()["counts"]["rows_new"] == 3
    # The same request again gets its import, though the token is used.
    again = send(world, token, key="the-first-upload-0001")
    assert again.status_code == 201 and again.json() == first.json()
    refused = send(world, token)
    assert (refused.status_code, refused.json()["code"]) == (409, "CONFLICT")
    assert send(world, "made-up").status_code == 409


def test_a_file_that_changed_on_the_way_is_refused_and_can_be_sent_again(
    world: dict[str, Any],
) -> None:
    token = announce(world).json()["upload_token"]
    for arrived in (FILE[:-40], FILE.replace(b"2331.5", b"2331.6"), FILE + b"\n"):
        refused = send(world, token, arrived)
        assert refused.status_code == 422, refused.text
    assert send(world, token).status_code == 201


def test_a_token_is_for_one_person_account_and_kind_of_file(world: dict[str, Any]) -> None:
    token = announce(world).json()["upload_token"]
    assert send(world, token, account=ACCOUNT_A2).status_code == 403
    assert send(world, token, source="ZERODHA_TRADEBOOK_XLSX").status_code == 403
    # Another workspace does not see that it exists.
    assert send(world, token, user="bob", account=ACCOUNT_B1).status_code == 409
    assert announce(world, user="alice", account_id=ACCOUNT_B1).status_code == 403
    assert announce(world, user="nobody").status_code == 401
    assert send(world, token).status_code == 201


def test_a_file_that_is_too_large_is_refused_before_it_is_sent(world: dict[str, Any]) -> None:
    assert announce(world, file_bytes=10**9).status_code == 422
    assert announce(world, file_bytes=0).status_code == 422
    assert announce(world, file_sha256="A" * 64).status_code == 422


def test_a_token_ends(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "UPLOAD_SESSION", timedelta(0))
    ended = announce(world).json()["upload_token"]
    assert send(world, ended).status_code == 409
