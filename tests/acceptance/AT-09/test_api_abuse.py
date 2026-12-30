"""AT-09: the OWASP API security list against the running services.

Broken object, property and function level authorisation, injection and excessive data
exposure. The requests are the ones ``Workspace.exercise`` makes, so an operation that is
added to a service is covered here without a change to this file.
"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytestmark = [pytest.mark.at("AT-09"), pytest.mark.scenario("AT-09.01")]

CONTRACT = Path(__file__).parents[3] / "packages" / "contracts" / "dist" / "openapi.json"

# The only answers that may carry a credential: each gives it to the person or service it
# is for, once.
ISSUES_A_CREDENTIAL = {
    "acceptInvitation", "signIn", "verifyMfa", "refreshSession", "startTotpEnrolment",
    "confirmTotpEnrolment", "createInvitation", "issueServiceToken", "stepUp",
    "startOrganizationSignIn", "finishOrganizationSignIn",
    # Lets the person it is for upload one file, and gives no access by itself.
    "createUploadSession",
    # The secret address of a TradingView source, for the person who set it up.
    "createTradingViewSource",
}  # fmt: skip
CREDENTIAL = re.compile(r"password|secret|token|private_key|totp|api_key", re.I)
# The assistant counts the words a language model reads and writes, which are called tokens.
# These are whole numbers, named one by one; any other field with "token" in it is still a
# credential.
MODEL_USAGE_COUNTS = frozenset({
    "input_tokens", "output_tokens", "max_input_tokens", "max_output_tokens",
    "token_limit", "tokens_remaining",
})  # fmt: skip


def leaves(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    """The place of every text in a JSON body."""
    if isinstance(value, dict):
        for key, inner in value.items():
            yield from leaves(inner, (*path, key))
    elif isinstance(value, list):
        for index, inner in enumerate(value):
            yield from leaves(inner, (*path, index))
    elif isinstance(value, str):
        yield path


def put(body: Any, path: tuple[Any, ...], value: Any) -> Any:
    changed = copy.deepcopy(body)
    at = changed
    for step in path[:-1]:
        at = at[step]
    at[path[-1]] = value
    return changed


def credentials(value: Any) -> Iterator[str]:
    """The fields of an answer that are named like a credential, except a usage count that
    is a whole number."""
    if isinstance(value, dict):
        for key, inner in value.items():
            is_count = key in MODEL_USAGE_COUNTS and type(inner) in (int, type(None))
            if CREDENTIAL.search(key) and not is_count:
                yield key
            yield from credentials(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from credentials(inner)


class Contract:
    """What the published contract says an answer may contain."""

    def __init__(self) -> None:
        self.document = json.loads(CONTRACT.read_text())
        self.answers = {
            operation["operationId"]: operation["responses"]
            for methods in self.document["paths"].values()
            for operation in methods.values()
            if isinstance(operation, dict) and "operationId" in operation
        }

    def resolved(self, node: dict[str, Any]) -> dict[str, Any]:
        while "$ref" in node:
            found: Any = self.document
            for step in node["$ref"].removeprefix("#/").split("/"):
                found = found[step]
            node = found
        return node

    def undeclared(self, node: dict[str, Any], value: Any, where: str = "") -> Iterator[str]:
        """The fields of an answer that the contract does not mention."""
        node = self.resolved(node)
        if node.get("type") == "string":
            return  # a file to download, which is described by its own format
        parts = [self.resolved(part) for part in node.get("allOf", [])]
        if isinstance(value, list):
            items = next((p["items"] for p in [node, *parts] if "items" in p), {})
            for inner in value:
                yield from self.undeclared(items, inner, f"{where}[]")
        elif isinstance(value, dict):
            every = [node, *parts]
            declared: dict[str, Any] = {}
            for part in every:
                declared |= part.get("properties", {})
            is_open = any(part.get("additionalProperties") for part in every)
            for key, inner in value.items():
                if key in declared:
                    yield from self.undeclared(declared[key], inner, f"{where}.{key}")
                elif not is_open:
                    yield f"{where}.{key}"


@pytest.mark.req("V3-15.03")
def test_a_usage_count_is_allowed_only_as_a_number() -> None:
    """A field named like a credential is reported wherever it is, also under the name of a
    usage count when it holds text."""
    fine = {"input_tokens": 12, "usage": [{"tokens_remaining": None}]}
    assert not list(credentials(fine))
    bad = {"input_tokens": "eyJhbGciOi", "a": [{"token_limit": True}, {"access_token": 1}]}
    assert list(credentials(bad)) == ["input_tokens", "token_limit", "access_token"]


@pytest.mark.req("V3-15.01", "V3-15.03")
async def test_answers_contain_what_the_contract_says_and_no_secret(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every operation is used once. No answer has a field the contract does not declare,
    and none but the few that issue a credential has one in it. No stored secret or hash
    of one is in any answer."""
    contract = Contract()
    answers: list[tuple[str, Any]] = []
    send = platform.send

    async def kept(sent: Any, *args: Any, **kwargs: Any) -> Any:
        answer = await send(sent, *args, **kwargs)
        answers.append((sent.operation.operation_id, answer))
        return answer

    monkeypatch.setattr(platform, "send", kept)
    ws = await organisation.exercise(opened=True)
    assert {name for name, _ in answers} >= platform.implemented()

    stored = {
        str(value)
        for schema, table, column in platform.sql(
            "SELECT table_schema, table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = 'control' AND column_name IN "
            "('password_hash', 'refresh_hash', 'previous_refresh_hash', 'token_hash', 'secret_enc')"
        )
        for (value,) in platform.sql(
            f'SELECT "{column}"::text FROM "{schema}"."{table}" WHERE "{column}" IS NOT NULL'
        )
    } | {ws.admin.totp_secret, ws.manager.totp_secret, *platform.service_secrets.values()}
    assert len(stored) > 10

    problems = []
    for name, answer in answers:
        issues = name in ISSUES_A_CREDENTIAL
        if not issues:
            problems += [f"{name} shows a stored secret" for s in stored if s in answer.text]
        if "json" not in answer.headers.get("content-type", ""):
            continue
        body = answer.json()
        if not issues:
            problems += [f"{name} has a field {n}" for n in credentials(body)]
        declared = contract.answers[name].get(str(answer.status_code))
        if declared is None:
            problems.append(f"{name} answers {answer.status_code}, which is not in the contract")
            continue
        content = contract.resolved(declared).get("content", {})
        for media in content.values():
            problems += [f"{name}: {f}" for f in contract.undeclared(media["schema"], body)]
    assert not problems, sorted(set(problems))


@pytest.mark.req("V3-15.01", "V3-03.10")
async def test_a_caller_cannot_set_what_is_not_theirs_to_set(platform: Any, busy: Any) -> None:
    """Every accepted change is sent again with one field the caller has no right to set:
    another tenant, an owner, a role, live mode, a result. Each is refused by name, and
    nothing is written for this tenant or the other."""
    victim = await platform.workspace()
    planted = {
        "tenant_id": victim.tenant_id, "user_id": victim.user_id, "created_by": victim.user_id,
        "roles": ["PLATFORM_SUPPORT"], "simulated": False, "live": True, "status": "APPROVED",
    }  # fmt: skip
    await platform.step_up(busy.admin)
    before = [platform.everything_of(t) for t in (victim.tenant_id, busy.tenant_id)]
    refused: set[str] = set()
    for sent in busy.sent:
        operation = sent.operation
        name = operation.operation_id
        # A Passport manifest is a file somebody else may have made: it is checked, and
        # nothing in it is stored. An alert of TradingView with a field too many is refused in
        # its receipt, which is kept for the person (AT-21.11 sends the same fields).
        elsewhere = {"verifyPassportManifest", "ingestTradingViewAlert"}
        if operation.method == "GET" or operation.internal or name in elsewhere:
            continue
        if name in refused or not isinstance(sent.json, dict):
            continue
        for key, value in planted.items():
            if key in sent.json:
                continue
            changed = type(sent)(
                operation, sent.path, sent.params, {**sent.json, key: value}, None, None
            )
            for who in (busy.manager, busy.officer, busy.admin):
                answer = await platform.send(changed, who)
                if answer.status_code not in {401, 403}:
                    break
            assert answer.status_code == 422, f"{name} with {key}: {answer.status_code}"
            assert key in answer.text, f"{name} does not name {key}: {answer.text}"
        refused.add(name)
    assert len(refused) > 20, refused
    assert [platform.everything_of(t) for t in (victim.tenant_id, busy.tenant_id)] == before


@pytest.mark.req("V3-15.01")
async def test_hostile_text_in_any_field_is_data_or_refused(platform: Any, busy: Any) -> None:
    """SQL, a template, a path, a control character and a very long text are put into every
    text field of every request. Each is stored as plain data or refused with a stated
    problem: never a server error, never the text of a database error, and another
    tenant's data and the tables themselves are untouched."""
    bystander = await platform.workspace()
    tables = platform.tenant_tables()
    before = platform.everything_of(bystander.tenant_id)
    hostile = [
        "'); DELETE FROM control.users; --",
        "{{7*7}}${7*7}<script>alert(1)</script>",
        "../../../../etc/passwd\x00",
        "9" * 20_000,
    ]
    leaked = re.compile(r"psycopg|syntax error|Traceback|SELECT |relation \"|root:x:", re.I)
    seen: set[tuple[str, tuple[Any, ...]]] = set()
    problems = []
    refused: set[str] = set()
    for sent in busy.sent:
        operation = sent.operation
        if operation.method == "GET" or operation.internal or sent.json is None:
            continue
        for place in leaves(sent.json):
            if (operation.operation_id, place) in seen:
                continue
            seen.add((operation.operation_id, place))
            for value in hostile:
                aimed = type(sent)(
                    operation, sent.path, sent.params, put(sent.json, place, value), None, None
                )
                for who in (busy.manager, busy.officer, busy.admin):
                    answer = await platform.send(aimed, who)
                    if answer.status_code != 403:
                        break
                else:
                    refused.add(operation.operation_id)
                if answer.status_code >= 500:
                    problems.append(f"{operation.operation_id} {place} {value[:12]!r}: {answer.status_code}")  # fmt: skip
                elif not answer.is_success:
                    text = answer.text.replace(value, "")
                    if leaked.search(text) and "json" in answer.headers["content-type"]:
                        problems.append(f"{operation.operation_id} {place}: {text[:200]}")
    assert len(seen) > 60
    assert len({name for name, _ in seen} - refused) > 25, refused
    assert not problems, "\n".join(problems)
    assert platform.tenant_tables() == tables
    assert platform.everything_of(bystander.tenant_id) == before
