"""AT-09, security: guessing, stolen and forged credentials, and hostile input.

Everything here goes through the running services with a real PostgreSQL. The independent
penetration test (AT-09's external part) is not replaced by these tests.
"""

from __future__ import annotations

import base64
import json
import time
from typing import Any

import pytest
from aadhi_contracts import models
from aadhi_sdk import tokens
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

pytestmark = [pytest.mark.at("AT-09")]

PASSWORD = "correct horse battery staple 42"


def part(value: dict[str, Any]) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).rstrip(b"=").decode()


def opened(token: str) -> tuple[dict[str, Any], dict[str, Any], str]:
    head, body, signature = token.split(".")
    read = [json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4))) for p in (head, body)]
    return read[0], read[1], signature


@pytest.mark.req("V3-15.01")
@pytest.mark.scenario("AT-09.04")
async def test_guessing_is_limited(platform: Any) -> None:
    """Wrong passwords, wrong authenticator codes and wrong service secrets are refused,
    and after a few attempts even the right one is, so guessing cannot be continued."""
    person = await platform.workspace("INDIVIDUAL")

    async def sign_in(password: str) -> Any:
        return await platform.ask(
            "signIn", None, json={"email": person.email, "password": password}
        )

    first = (await sign_in(PASSWORD)).json()
    wrong = [(await sign_in(f"wrong password number {n}")).status_code for n in range(8)]
    assert wrong[0] == 401 and wrong[-1] == 429 and set(wrong) == {401, 429}
    locked = await sign_in(PASSWORD)
    assert locked.status_code == 429 and "mfa_token" not in locked.text
    # An unknown person gets the same answers, so accounts cannot be discovered.
    unknown = await platform.ask("signIn", None, json={"email": "nobody@example.com", "password": PASSWORD})  # fmt: skip
    assert unknown.status_code == 401 and unknown.json()["detail"] == (
        await platform.ask("signIn", None, json={"email": "no-one@example.com", "password": "x" * 12})
    ).json()["detail"]  # fmt: skip

    codes = [
        await platform.ask(
            "verifyMfa", None, json={"mfa_token": first["mfa_token"], "code": f"{n:06d}"}
        )
        for n in range(8)
    ]
    assert codes[0].status_code == 401 and codes[-1].status_code == 429
    right = await platform.ask(
        "verifyMfa", None,
        json={"mfa_token": first["mfa_token"], "code": platform.code(person.totp_secret)},
    )  # fmt: skip
    assert right.status_code == 429, "the right code no longer helps"

    # The data service is guessed at because it asks for no token of its own here: the
    # lock-out that follows would stop the deliveries of a service that does.
    secrets = [
        await platform.ask(
            "issueServiceToken", None,
            json={"service": "data", "service_secret": f"guess-{n}-{'x' * 30}", "tenant_id": person.tenant_id},
        )
        for n in range(8)
    ]  # fmt: skip
    assert secrets[0].status_code == 401 and secrets[-1].status_code == 429


@pytest.mark.req("V3-15.01")
@pytest.mark.scenario("AT-09.04")
async def test_a_used_or_stolen_credential_does_not_work_again(platform: Any) -> None:
    """An authenticator code works once. A refresh token works once; using it again ends
    the session for the thief and the owner alike, and is on the audit trail."""
    person = await platform.workspace("INDIVIDUAL")
    first = await platform.call("signIn", None, json={"email": person.email, "password": PASSWORD})
    code = platform.code(person.totp_secret)
    body = {"mfa_token": first["mfa_token"], "code": code}
    session = await platform.call("verifyMfa", None, json=body)
    again = await platform.call("signIn", None, json={"email": person.email, "password": PASSWORD})
    assert (
        await platform.ask("verifyMfa", None, json={"mfa_token": again["mfa_token"], "code": code})
    ).status_code == 401

    stolen = session["refresh_token"]
    renewed = await platform.call("refreshSession", None, json={"refresh_token": stolen})
    assert renewed["refresh_token"] != stolen
    replayed = await platform.ask("refreshSession", None, json={"refresh_token": stolen})
    assert replayed.status_code == 401
    owner = await platform.ask("refreshSession", None, json={"refresh_token": renewed["refresh_token"]})  # fmt: skip
    assert owner.status_code == 401, "the whole session is over"
    ended = type(person)(renewed["access_token"], person.tenant_id)
    assert (await platform.ask("getMe", ended)).status_code == 401
    trail = await platform.call("listAuditEvents", person)
    assert "auth.refresh.reuse_detected" in {e["action"] for e in trail["items"]}


@pytest.mark.req("V3-15.01")
@pytest.mark.scenario("AT-09.04")
async def test_expired_and_forged_tokens_are_refused_by_every_service(
    platform: Any, busy: Any
) -> None:
    """The real token with a changed role, no signature, another key's signature, a wrong
    issuer or audience, or a past expiry is refused with 401 by every operation of every
    service. The unchanged token works."""
    real = busy.admin.token
    head, claims, signature = opened(real)
    forger = Ed25519PrivateKey.generate()
    signing = platform.apps["control"].state.control.settings.signing_key
    now = int(time.time())
    flipped = signature[:-2] + ("AA" if not signature.endswith("AA") else "BB")
    raised = {**claims, "roles": ["PLATFORM_SUPPORT"], "account_ids": [busy.account]}
    bad = {
        "no token": "",
        "not a token": "Bearer",
        "changed claims": f"{part(head)}.{part(raised)}.{signature}",
        "changed signature": f"{real.rsplit('.', 1)[0]}.{flipped}",
        "no algorithm": f"{part({**head, 'alg': 'none'})}.{part(raised)}.",
        "another key": tokens.sign_token(forger, raised),
        "another key, our key's name": ".".join(
            [part(head), *tokens.sign_token(forger, raised).split(".")[1:]]
        ),
        "wrong issuer": tokens.sign_token(signing, {**claims, "iss": "someone-else"}),
        "wrong audience": tokens.sign_token(signing, {**claims, "aud": "aadhi-mfa"}),
        "expired": tokens.sign_token(signing, {**claims, "iat": now - 900, "exp": now - 300}),
    }
    before = platform.everything_of(busy.tenant_id)
    tried: set[str] = set()
    for sent in busy.sent:
        if sent.operation.public or sent.operation.operation_id in tried:
            continue
        tried.add(sent.operation.operation_id)
        for why, token in bad.items():
            answer = await platform.send(sent, type(busy.admin)(token, ""))
            assert answer.status_code == 401, f"{sent.operation.operation_id}, {why}: {answer.status_code}"  # fmt: skip
            models.Problem.model_validate(answer.json())
    assert tried >= platform.implemented()
    assert platform.everything_of(busy.tenant_id) == before
    assert (await platform.ask("getMe", busy.admin)).is_success


@pytest.mark.req("V3-03.10", "V3-15.01")
@pytest.mark.scenario("AT-09.08")
async def test_isolation_holds_against_hostile_input(platform: Any, busy: Any) -> None:
    """Somebody of another tenant puts SQL, wildcards, path tricks and this tenant's own
    paging cursors into every ID, filter and cursor. No answer shows this tenant's data,
    none is a server error, and nothing changes."""
    outsider = await type(busy).create(platform)
    people = [outsider.admin, outsider.manager]
    foreign_cursors = []
    for name in ("listAuditEvents", "listMembers", "listAccounts", "listRiskEvents", "listMandates", "listHalts"):  # fmt: skip
        page = await platform.call(name, busy.admin, params={"limit": "1"})
        if page.get("next_cursor"):
            foreign_cursors.append((name, page["next_cursor"]))
    assert len(foreign_cursors) >= 4
    hostile = [
        "' OR '1'='1", "x' OR tenant_id <> '", f"{busy.account}' --", "%", "_", "*", "null",
        "'; SELECT set_config('app.tenant_id', '" + busy.tenant_id + "', false); --",
        "..%2f..%2f" + busy.account, busy.account + "%00", busy.tenant_id, "\u202e" + busy.account,
    ]  # fmt: skip
    before = platform.everything_of(busy.tenant_id)

    def check(name: str, value: str, answer: Any) -> None:
        assert answer.status_code < 500, f"{name} with {value!r}: {answer.text}"
        shown = {i for i in busy.ids if i in answer.text and i not in value}
        assert not shown, f"{name} with {value!r} shows {shown}"

    for name, cursor in foreign_cursors:
        for person in people:
            check(name, cursor, await platform.ask(name, person, params={"cursor": cursor}))
    for sent in busy.sent:
        operation = sent.operation
        if operation.public or operation.method != "GET":
            continue
        for value in hostile:
            for person in people:
                if "{" in operation.path:
                    name = operation.path.split("{")[1].split("}")[0]
                    path = operation.path.replace(f"{{{name}}}", value.replace("/", "%2F"))
                    path = path.replace("{export_format}", "JSON_MANIFEST")
                    aimed = type(sent)(operation, path, None, None, None, None)
                else:
                    every = (
                        "cursor",
                        "account_id",
                        "q",
                        "action",
                        "decision_code",
                        "outcome",
                        "venue",
                    )
                    aimed = type(sent)(
                        operation, sent.path, {**(sent.params or {}), **dict.fromkeys(every, value)},
                        None, None, None,
                    )  # fmt: skip
                check(operation.operation_id, value, await platform.send(aimed, person))
    # The setting that names the tenant did not survive in any pooled connection.
    for _ in range(12):
        assert busy.account not in (await platform.ask("listAccounts", outsider.admin)).text
    assert platform.everything_of(busy.tenant_id) == before
