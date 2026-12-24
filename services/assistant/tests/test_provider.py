"""The outside-model provider, against a stand-in for the provider's client.

No request leaves the machine: the client the provider is given is the test's own.

Evidence for V3-06.06 (models behind the gateway, structured outputs) and V3-09.11 (safe
behaviour when a model is down).
"""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest
from aadhi_assistant.providers import (
    AnthropicProvider,
    ModelDeclined,
    ModelFailure,
    ModelRequest,
    ModelTimeout,
    ModelUnavailable,
)
from aadhi_assistant.settings import ExternalModel

pytestmark = [pytest.mark.at("AT-11"), pytest.mark.req("V3-06.06", "V3-09.11")]

SETTINGS = ExternalModel("anthropic", "claude-opus-5-6", "not-a-secret-test-key",
                         Decimal(5), Decimal(4), Decimal(20))  # fmt: skip
REQUEST = ModelRequest("system text", '{"records": []}', {"type": "object"}, 2000, 20.0, "{}")


class Client:
    def __init__(self, result: Any) -> None:
        self.result = result
        self.sent: dict[str, Any] = {}
        self.messages = SimpleNamespace(create=self.create)

    async def create(self, **kwargs: Any) -> Any:
        self.sent = kwargs
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def message(stop: str = "end_turn", text: str | None = '{"statements": []}') -> Any:
    content = [SimpleNamespace(type="thinking", thinking="")]
    if text is not None:
        content.append(SimpleNamespace(type="text", text=text))
    return SimpleNamespace(
        stop_reason=stop, content=content, _request_id="req_1",
        usage=SimpleNamespace(input_tokens=800, output_tokens=120,
                              cache_creation_input_tokens=None, cache_read_input_tokens=50),
    )  # fmt: skip


async def test_one_request_with_the_agents_structure_and_no_tools() -> None:
    client = Client(message())
    response = await AnthropicProvider(SETTINGS, client=client).complete(REQUEST)  # type: ignore[arg-type]
    assert response.text == '{"statements": []}' and response.request_id == "req_1"
    assert (response.input_tokens, response.output_tokens) == (850, 120)
    assert client.sent["model"] == "claude-opus-5-6" and client.sent["max_tokens"] == 2000
    assert client.sent["system"] == "system text" and client.sent["timeout"] == 20.0
    assert client.sent["messages"] == [{"role": "user", "content": '{"records": []}'}]
    assert client.sent["output_config"]["format"] == {
        "type": "json_schema",
        "schema": {"type": "object"},
    }
    assert not {"tools", "tool_choice", "mcp_servers"} & set(client.sent)


def test_the_real_client_does_not_retry_on_its_own() -> None:
    provider = AnthropicProvider(SETTINGS)
    assert provider._client.max_retries == 0, "a retry would spend what was not reserved"


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (message("refusal", None), ModelDeclined),
        (message("max_tokens"), ModelFailure),
        (message("schema_enforcement_failed", None), ModelFailure),
        (message("tool_use"), ModelFailure),
        (message("end_turn", None), ModelFailure),
    ],
)
async def test_an_answer_that_did_not_end_normally_is_not_used_and_is_still_counted(
    result: Any, expected: type[ModelFailure]
) -> None:
    with pytest.raises(expected) as failure:
        await AnthropicProvider(SETTINGS, client=Client(result)).complete(REQUEST)  # type: ignore[arg-type]
    assert type(failure.value) is expected
    assert (failure.value.input_tokens, failure.value.output_tokens) == (850, 120)


async def test_provider_errors_become_the_gateways_own() -> None:
    request = httpx2.Request("POST", "https://provider.invalid/v1/messages")
    overloaded = anthropic.APIStatusError(
        "overloaded", response=httpx2.Response(529, request=request), body=None
    )
    for error, expected in (
        (anthropic.APITimeoutError(request), ModelTimeout),
        (anthropic.APIConnectionError(request=request), ModelUnavailable),
        (overloaded, ModelUnavailable),
    ):
        with pytest.raises(expected) as failure:
            await AnthropicProvider(SETTINGS, client=Client(error)).complete(REQUEST)  # type: ignore[arg-type]
        assert "not-a-secret" not in failure.value.detail
