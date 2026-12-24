"""AT-09.05: no secret in the repository's history, in the logs or in an error answer."""

from __future__ import annotations

import logging
import re
import runpy
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from aadhi_sdk.service import _JsonFormatter

from .._platform import PASSWORD, Caller, Workspace

pytestmark = [pytest.mark.at("AT-09"), pytest.mark.scenario("AT-09.05")]

REPO = Path(__file__).parents[3]
# By path: other folders of the repository are called "tests" too, so the name is not enough.
GUARD = runpy.run_path(str(REPO / "tests" / "guards" / "secret_patterns.py"))
CREDENTIAL = re.compile(r"password|secret|token$|^code$|private_key|api_key", re.I)
MADE_UP = re.compile(r"(^|/)tests?/|_tests?/|\.test\.tsx?$|_test\.dart$|testing\.py$")


def git(*words: str) -> str:
    done = subprocess.run(
        ["git", *words], cwd=REPO, capture_output=True, text=True, errors="replace", check=True
    )
    return done.stdout


@pytest.mark.req("V3-05.12")
def test_no_commit_ever_held_a_secret() -> None:
    """Every line and file that any commit on this branch added is free of private keys, provider keys and hard-coded credentials, whether or not a later commit removed it. Values that tests make up are left out."""
    assert git("rev-parse", "--is-shallow-repository").strip() == "false", (
        "this copy lacks the history; check out with fetch-depth: 0"
    )
    names = set(git("log", "--format=", "--name-only", "HEAD").splitlines())
    assert len(names) > 500, "the history was not read"
    kept = [
        n for n in names if GUARD["SECRET_FILE_NAMES"].search(n) and not n.endswith(".env.example")
    ]
    assert not kept, f"secret files were committed: {kept}"

    found, path, lines = set(), "", 0
    for line in git("log", "-p", "-m", "--unified=0", "HEAD").splitlines():
        if line.startswith("+++ "):
            path = line[6:]
        elif line.startswith("+") and not MADE_UP.search(path):
            lines += 1
            for pattern, what in GUARD["SECRET_PATTERNS"].items():
                hit = re.search(pattern, line)
                if hit and not GUARD["SECRET_ALLOWED_VALUES"].search(hit.group(0)):
                    found.add(f"{path}: {what}")  # never the value itself
    assert lines > 50_000, "the history was not read"
    assert not found, "possible secrets in the history:\n  " + "\n  ".join(sorted(found))


def secrets_in(value: Any, name: str = "") -> Iterator[str]:
    """The texts of a body whose field is named like a credential."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from secrets_in(inner, key)
    elif isinstance(value, list):
        for inner in value:
            yield from secrets_in(inner, name)
    elif isinstance(value, str) and CREDENTIAL.search(name) and len(value) >= 6:
        yield value


class Log(logging.Handler):
    """Every log line as a service writes it, stack traces and extra fields included."""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.setFormatter(_JsonFormatter("acceptance"))
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(f"{record.name} {self.format(record)}")


@pytest.mark.req("V3-15.01")
async def test_logs_and_error_answers_never_show_a_credential(
    platform: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a whole organisation signs up, signs in and uses every operation, and then sends broken requests that carry its credentials, no log line at any level and no error answer contains a password, authenticator secret or code, access, refresh, invitation or service token, or database password."""
    known = {PASSWORD, *platform.service_secrets.values()}
    known |= {
        str(urlsplit(platform.database.service_dsn(name)).password)
        for name in platform.apps
        if urlsplit(platform.database.service_dsn(name)).password
    }
    refused: list[tuple[str, str]] = []
    send = platform.send

    async def noting(sent: Any, who: Caller | None, headers: Any = None) -> Any:
        known.update(secrets_in(sent.json))
        if who and who.token:
            known.add(who.token)
        answer = await send(sent, who, headers)
        if answer.is_success:
            if "json" in answer.headers.get("content-type", ""):
                known.update(secrets_in(answer.json()))
        else:
            refused.append((sent.operation.operation_id, answer.text + str(dict(answer.headers))))
        return answer

    monkeypatch.setattr(platform, "send", noting)
    log, root = Log(), logging.getLogger()
    monkeypatch.setattr(root, "level", logging.DEBUG)
    root.addHandler(log)
    try:
        ws = await (await Workspace.create(platform)).exercise()
        await provoke(platform, ws)
    finally:
        root.removeHandler(log)

    assert len(known) > 20 and len(log.lines) > 100 and len(refused) > 10
    # A six-digit code can turn up inside any long number, so it is looked for as a word.
    shapes = [re.compile(rf"(?<![\w.]){re.escape(s)}(?![\w.])") for s in known]
    leaks = {
        f"log of {line.split(' ', 1)[0]}: {line.split(' ', 1)[1][:60]}"
        for line in log.lines
        for shape in shapes
        if shape.search(line)
    }
    leaks |= {f"answer of {name}" for name, text in refused for s in shapes if s.search(text)}
    assert not leaks, "\n".join(sorted(leaks))


async def provoke(platform: Any, ws: Workspace) -> None:
    """Requests that fail, each with a real credential in it."""
    who, admin = ws.manager, ws.admin
    signed = await platform.ask("signIn", None, json={"email": who.email, "password": PASSWORD})
    mfa = signed.json()["mfa_token"]
    for name, body in {
        "signIn": {"email": who.email, "password": PASSWORD, "extra": PASSWORD},
        "verifyMfa": {"mfa_token": mfa, "code": ["not", "text"]},
        "refreshSession": {"refresh_token": who.refresh_token, "extra": who.refresh_token},
        "confirmTotpEnrolment": {"mfa_token": who.token, "code": "000000"},
        "acceptInvitation": {
            "invitation_token": who.refresh_token, "display_name": "", "password": PASSWORD,
        },
        "issueServiceToken": {
            "service": "nobody", "service_secret": platform.service_secrets["oms"],
            "tenant_id": ws.tenant_id,
        },
    }.items():  # fmt: skip
        answer = await platform.ask(name, None, json=body)
        assert not answer.is_success, name
    # A credential typed where it does not belong: an ID, a filter, a price.
    for secret in (who.token, admin.refresh_token, PASSWORD):
        for answer in (
            await platform.ask("getOrder", who, order_id=secret),
            await platform.ask("listOrders", who, params={"account_id": secret}),
            await platform.ask("submitOrder", who, json=await ws.order(limit_price=secret)),
            await platform.ask("getOrder", Caller(secret + "x", ""), order_id="ord_unknown"),
        ):
            assert not answer.is_success
