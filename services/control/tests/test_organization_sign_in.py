"""Sign-in through an organization's own identity provider (ADR 0065), and its abuse."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import jwt
import pytest
from aadhi_control import cli, openid, relay, security
from aadhi_control.main import create_app
from aadhi_control.settings import Settings
from aadhi_sdk import testing
from aadhi_sdk.errors import ApiError
from aadhi_sdk.testing_openid import TestProvider, openid_provider
from cryptography.hazmat.primitives.asymmetric.rsa import generate_private_key
from fastapi.testclient import TestClient

from .conftest import Authenticator, Person, World

pytestmark = [pytest.mark.req("V3-05.02", "V3-06.01"), pytest.mark.at("AT-01", "AT-09")]
WEB = "https://app.example.com"
RETURN = f"{WEB}/sign-in/organization"


@pytest.fixture
def provider() -> Iterator[TestProvider]:
    with openid_provider() as running:
        yield running


@pytest.fixture
def world(
    settings: Settings, database: testing.TestDatabase, authenticator: Authenticator
) -> Iterator[World]:
    own = dataclasses.replace(settings, web_url=WEB)
    with TestClient(create_app(own), raise_server_exceptions=False) as client:
        yield World(client, own, database, authenticator)


def connect(world: World, admin: Person, provider: TestProvider, **options: Any) -> str:
    box = security.SecretBox(world.settings.data_key or b"")
    answer, code = world.run(
        lambda db: cli.connect_sign_in(
            db, box, email=admin.email,
            **{"issuer": provider.issuer, "client_id": provider.client_id,
               "client_secret": provider.client_secret, "local": True} | options,
        )
    )  # fmt: skip
    assert code is not None, answer
    return str(code)


def start(world: World, code: str) -> dict[str, Any]:
    response = world.client.post("/v1/auth/organization/start", json={"organization_code": code})
    assert response.status_code == 200, response.text
    return dict(response.json())


def at_provider(started: dict[str, Any]) -> dict[str, str]:
    """What a browser brings back from the provider."""
    return brought_back(started["authorization_url"])


def brought_back(address: str) -> dict[str, str]:
    answer = httpx.get(address, follow_redirects=False, trust_env=False)
    back = urlsplit(answer.headers["Location"])
    page, _, provider_id = f"{back.scheme}://{back.netloc}{back.path}".rpartition("/")
    assert page == RETURN
    return {"provider_id": provider_id} | {
        name: values[0] for name, values in parse_qs(back.query).items()
    }


def finish(world: World, started: dict[str, Any], brought: dict[str, str]) -> httpx.Response:
    return world.client.post(
        "/v1/auth/organization/finish", json={"sign_in_token": started["sign_in_token"]} | brought
    )


def sign_in(world: World, code: str) -> httpx.Response:
    started = start(world, code)
    return finish(world, started, at_provider(started))


def who(person: Person, subject: str = "employee-1", **claims: Any) -> dict[str, Any]:
    return {"sub": subject, "email": person.email, "email_verified": True} | claims


def test_a_member_signs_in_at_their_organization_and_with_our_second_factor(
    world: World, provider: TestProvider
) -> None:
    admin = world.new_workspace()
    code = connect(world, admin, provider)
    provider.person = who(admin)
    first = sign_in(world, code)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "MFA_REQUIRED"
    assert set(first.json()) == {"status", "mfa_token", "mfa_token_expires_in", "methods"}
    bearer = {"Authorization": f"Bearer {first.json()['mfa_token']}"}
    assert world.client.get("/v1/me", headers=bearer).status_code == 401
    second = world.client.post(
        "/v1/auth/mfa/verify",
        json={"mfa_token": first.json()["mfa_token"],
              "code": world.authenticator.code(admin.totp_secret)},
    )  # fmt: skip
    assert second.status_code == 200, second.text
    bearer = {"Authorization": f"Bearer {second.json()['access_token']}"}
    assert world.client.get("/v1/me", headers=bearer).json()["user"]["user_id"] == admin.user_id

    # From now on the provider's own number counts, and not the address.
    provider.person = {"sub": "employee-1", "email": "new-name@example.com"}
    assert sign_in(world, code).status_code == 200
    provider.person = who(admin, "somebody-else")
    assert sign_in(world, code).status_code == 401

    # The secret is not readable in the database, and the trail says what was done.
    [(kept,)] = world.admin_sql(
        "SELECT client_secret_enc FROM identity_providers WHERE tenant_id = %s", [admin.tenant_id]
    )
    assert provider.client_secret.encode() not in bytes(kept)
    actions = {row[0] for row in world.admin_sql(
        "SELECT action FROM audit_events WHERE tenant_id = %s", [admin.tenant_id])}  # fmt: skip
    assert {"tenant.identity_provider.connected", "auth.organization.linked",
            "auth.sign_in.failed"} <= actions  # fmt: skip


def test_a_provider_speaks_only_for_its_own_workspace(world: World, provider: TestProvider) -> None:
    ours, theirs = world.new_workspace(), world.new_workspace()
    code = connect(world, ours, provider)
    for person in (who(theirs), who(ours, email="nobody@example.com")):
        provider.person = person
        assert sign_in(world, code).status_code == 401
    # A person who was removed does not get in by the link that they had.
    member = world.invite(ours, ["RESEARCHER"])
    provider.person = who(member, "employee-2")
    assert sign_in(world, code).status_code == 200
    world.admin_sql(
        "UPDATE memberships SET status = 'REMOVED' WHERE user_id = %s", [member.user_id]
    )
    assert sign_in(world, code).status_code == 401


@pytest.mark.parametrize(
    ("claims", "flag", "status"),
    [
        ({"email_verified": False}, False, 401),
        ({"email_verified": False}, True, 401),
        ({"email_verified": "false"}, True, 401),
        ({"email_verified": 1}, True, 401),
        ({"email_verified": None}, False, 401),
        ({"email_verified": None}, True, 200),
        ({"email_verified": "true"}, False, 200),
        ({"email": None}, True, 401),
        ({"email": ["a", "b"]}, True, 401),
    ],
)
def test_the_first_sign_in_needs_a_verified_address(
    world: World, provider: TestProvider, claims: dict[str, Any], flag: bool, status: int
) -> None:
    admin = world.new_workspace()
    code = connect(world, admin, provider, emails_verified=flag)
    provider.person = who(admin) | claims
    assert sign_in(world, code).status_code == status


def _unsigned(provider: TestProvider, claims: dict[str, Any]) -> str:
    return jwt.encode(claims, None, algorithm="none", headers={"kid": "k1"})


FORGERIES: dict[str, Callable[[TestProvider, dict[str, Any]], str]] = {
    "another key": lambda p, c: p.sign(c, key=generate_private_key(65537, 2048)),
    "no signature": _unsigned,
    "signed with the shared secret": lambda p, c: p.sign(c, key=p.client_secret, algorithm="HS256"),
    "another issuer": lambda p, c: p.sign(c | {"iss": "https://other.example.com"}),
    "another client": lambda p, c: p.sign(c | {"aud": "other"}),
    "made for another program": lambda p, c: p.sign(c | {"aud": [p.client_id, "x"], "azp": "x"}),
    "several clients and none named": lambda p, c: p.sign(c | {"aud": [p.client_id, "x"]}),
    "another sign-in": lambda p, c: p.sign(c | {"nonce": "other"}),
    "no nonce": lambda p, c: p.sign({k: v for k, v in c.items() if k != "nonce"}),
    "ended": lambda p, c: p.sign(c | {"exp": int(time.time()) - 120}),
    "no end": lambda p, c: p.sign({k: v for k, v in c.items() if k != "exp"}),
    "nobody": lambda p, c: p.sign(c | {"sub": ""}),
    "not a token": lambda p, c: "abc",
}


@pytest.mark.parametrize("name", FORGERIES)
def test_a_token_that_does_not_prove_it_is_refused(
    world: World, provider: TestProvider, name: str
) -> None:
    admin = world.new_workspace()
    code = connect(world, admin, provider)
    provider.person = who(admin)
    provider.forge = lambda claims: FORGERIES[name](provider, claims)
    refused = sign_in(world, code)
    assert (refused.status_code, refused.json()["code"]) == (401, "UNAUTHENTICATED")
    provider.forge = None
    assert sign_in(world, code).status_code == 200


def test_the_answer_works_once_and_only_on_the_device_that_asked(
    world: World, provider: TestProvider
) -> None:
    admin = world.new_workspace()
    code = connect(world, admin, provider)
    provider.person = who(admin)
    mine, other = start(world, code), start(world, code)
    brought = at_provider(mine)
    # Somebody else's answer given to this device, and an invented state.
    assert finish(world, other, brought).status_code == 401
    assert finish(world, start(world, code), brought | {"state": "x"}).status_code == 401
    assert provider.token_requests == [], "no code leaves before the state is right"
    assert finish(world, mine, brought).status_code == 200
    assert finish(world, mine, brought).status_code == 401
    late = start(world, code)
    brought = at_provider(late)
    world.admin_sql("UPDATE organization_sign_ins SET expires_at = now()")
    assert finish(world, late, brought).status_code == 401
    assert finish(world, late | {"sign_in_token": "x" * 40}, brought).status_code == 401


def test_a_hostile_provider_is_not_handed_the_answer_of_another(
    world: World, provider: TestProvider
) -> None:
    """The mix-up attack (RFC 9700, section 4.4). The hostile provider sends a visitor's browser on
    to the visitor's own provider, with the questions of a sign-in that the attacker began."""
    with openid_provider() as hostile:
        victim, attacker = world.new_workspace(), world.new_workspace()
        good, bad = connect(world, victim, provider), connect(world, attacker, hostile)
        provider.person = who(victim)
        mine, theirs = start(world, good), start(world, bad)
        asked, state = (
            {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
            for url in (mine["authorization_url"], theirs["authorization_url"])
        )
        brought = brought_back(
            f"{provider.issuer}/authorize?{urlencode(asked | {'state': state['state']})}"
        )
        assert finish(world, theirs, brought).status_code == 401
        assert hostile.token_requests == [], "the code did not reach the hostile provider"
        # And an answer of the hostile provider is not taken for one of the other.
        hostile.person = who(victim)
        assert finish(world, mine, at_provider(start(world, bad))).status_code == 401
        assert provider.token_requests == []


def test_a_provider_alone_never_enrols_the_first_authenticator(
    world: World, provider: TestProvider
) -> None:
    admin = world.new_workspace()
    code = connect(world, admin, provider)
    provider.person = who(admin)
    earlier = sign_in(world, code)
    assert earlier.status_code == 200
    # Their phone was lost, and the operator reset the second factor.
    assert world.run(lambda db: cli.reset_mfa(db, email=admin.email))
    token = {"mfa_token": earlier.json()["mfa_token"]}
    assert world.client.post("/v1/auth/mfa/totp", json=token).status_code == 409
    confirm = world.client.post("/v1/auth/mfa/totp/confirm", json=token | {"code": "123456"})
    assert confirm.status_code == 409, "a step taken before the reset enrols nothing after it"
    refused = sign_in(world, code)
    assert (refused.status_code, "mfa_token" in refused.json()) == (409, False)
    assert "email and password" in refused.json()["detail"]
    assert world.password_step(admin.email).json()["status"] == "MFA_ENROLMENT_REQUIRED"


def test_a_provider_that_never_ends_its_answer_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    async def drip(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError):
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 200000\r\n\r\n")
            while True:
                writer.write(b" ")
                await writer.drain()
                await asyncio.sleep(0.05)

    async def go() -> None:
        server = await asyncio.start_server(drip, "127.0.0.1", 0)
        issuer = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        async with openid.client_for(None) as client:
            slow = openid.OpenIdProvider(
                client, issuer=issuer, client_id="c", client_secret="s", local=True
            )
            with pytest.raises(ApiError) as stopped:
                await asyncio.wait_for(slow.discover(), 5)
        assert stopped.value.status == 503
        server.close()

    monkeypatch.setattr(openid, "MAX_ANSWER_SECONDS", 0.5)
    asyncio.run(go())


def test_a_wrong_code_a_missing_provider_and_a_silent_one(
    world: World, provider: TestProvider
) -> None:
    admin = world.new_workspace()
    code = connect(world, admin, provider)
    stranger = world.new_workspace()
    prefix, tenant, number = code.split(".")
    for wrong in ("not a code at all", f"{prefix}.{stranger.tenant_id}.{number}", f"{code}x",
                  f"{prefix}.{tenant}.{tenant}", f"{code}.more"):  # fmt: skip
        answer = world.client.post("/v1/auth/organization/start", json={"organization_code": wrong})
        assert answer.status_code == 422, wrong
    provider.description = {"issuer": "https://other.example.com"}
    assert world.client.post(
        "/v1/auth/organization/start", json={"organization_code": code}
    ).status_code == 503  # fmt: skip
    provider.description = {"token_endpoint": "http://169.254.169.254/latest"}
    assert world.client.post(
        "/v1/auth/organization/start", json={"organization_code": code}
    ).status_code == 503  # fmt: skip
    assert world.run(lambda db: cli.disconnect_sign_in(db, email=admin.email))[1]
    assert world.client.post(
        "/v1/auth/organization/start", json={"organization_code": code}
    ).status_code == 422  # fmt: skip
    assert world.sign_in(admin), "the password still works"


def test_only_an_organization_and_a_plain_https_issuer_are_connected(world: World) -> None:
    box = security.SecretBox(world.settings.data_key or b"")

    def attempt(email: str, **options: Any) -> tuple[str, str | None]:
        given = {"issuer": "https://login.example.com", "client_id": "c", "client_secret": "s"}
        return world.run(  # type: ignore[no-any-return]
            lambda db: cli.connect_sign_in(db, box, email=email, **given | options)
        )

    admin = world.new_workspace()
    for issuer in ("http://login.example.com", "http://127.0.0.1:9", "https://a@b.example.com",
                   "https://login.example.com:8443", "https://login.example.com/#x", "file:///x"):  # fmt: skip
        assert attempt(admin.email, issuer=issuer)[1] is None
    assert attempt(admin.email, client_secret=" ")[1] is None
    assert attempt(world.new_workspace("INDIVIDUAL").email)[1] is None
    assert attempt("nobody@example.com")[1] is None
    assert attempt(admin.email)[1]


def test_outside_development_there_is_no_way_out_but_the_relay(settings: Settings) -> None:
    from aadhi_control.context import Control

    server = dataclasses.replace(settings, environment="production", database_url=None)
    with pytest.raises(ApiError):
        _ = Control(server).provider_client
    with_relay = dataclasses.replace(server, provider_relay="http://sign-in-relay:8000")
    assert Control(with_relay).provider_client.follow_redirects is False
    with pytest.raises(openid.ProviderRefused):
        openid.checked_address("http://127.0.0.1:1/x")


def test_the_relay_opens_only_what_is_on_its_list(monkeypatch: pytest.MonkeyPatch) -> None:
    async def ask(port: int, line: bytes) -> bytes:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(line + b"\r\n\r\n")
        await writer.drain()
        answer = await asyncio.wait_for(reader.readline(), 5)
        if b" 200 " in answer:
            await reader.readline()
            writer.write(b"hello")
            await writer.drain()
            answer = await asyncio.wait_for(reader.read(100), 5)
        writer.close()
        return answer

    async def go() -> None:
        async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write((await reader.read(100)).upper())
            await writer.drain()
            writer.close()

        far = await asyncio.start_server(echo, "127.0.0.1", 0)
        near = await asyncio.start_server(
            relay.Relay(frozenset({"login.example.com", "localhost"})).serve, "127.0.0.1", 0
        )
        port = near.sockets[0].getsockname()[1]
        for line in (
            b"CONNECT other.example.com:443 HTTP/1.1",
            b"CONNECT login.example.com:80 HTTP/1.1",
            b"CONNECT login.example.com.evil.com:443 HTTP/1.1",
            b"CONNECT localhost:443 HTTP/1.1",  # on the list, and leads into this machine
            b"GET http://login.example.com/ HTTP/1.1",
            b"nonsense",
        ):
            assert b" 403 " in await ask(port, line), line

        real_open = asyncio.open_connection

        async def address(host: str) -> str:
            return "203.0.113.9"

        async def to_far(host: str, number: int, **options: Any) -> Any:
            if host == "203.0.113.9":
                return await real_open("127.0.0.1", far.sockets[0].getsockname()[1])
            return await real_open(host, number, **options)

        monkeypatch.setattr(relay, "public_address", address)
        monkeypatch.setattr(relay.asyncio, "open_connection", to_far)
        assert await ask(port, b"CONNECT login.example.com:443 HTTP/1.1") == b"HELLO"

        # One provider cannot take the places of the others.
        monkeypatch.setattr(relay, "MAX_PER_HOST", 1)
        line = b"CONNECT login.example.com:443 HTTP/1.1"
        _, held = first = await real_open("127.0.0.1", port)
        held.write(line + b"\r\n\r\n")
        assert b" 200 " in await first[0].readline()
        assert b" 502 " in await ask(port, line)
        held.write(b"\r\nbye")
        await first[0].read()
        held.close()
        for _ in range(100):  # until the relay has seen the end of it
            if (answer := await ask(port, line)) == b"HELLO":
                break
            await asyncio.sleep(0.02)
        assert answer == b"HELLO", "the place is free again"
        near.close()
        far.close()

    asyncio.run(go())
    monkeypatch.setenv("AADHI_SIGN_IN_HOSTS", "")
    assert relay.hosts_from_env() == frozenset()
    monkeypatch.setenv("AADHI_SIGN_IN_HOSTS", " Login.Example.com, ")
    assert relay.hosts_from_env() == {"login.example.com"}
