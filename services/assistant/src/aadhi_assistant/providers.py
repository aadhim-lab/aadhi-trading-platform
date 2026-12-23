"""The provider interface of the AI gateway, and the providers behind it.

``RulesProvider`` is the default: it returns the statements the agent's own rules drafted
from the records. It calls nothing and costs nothing, so the assistant works with no AI
account. ``AnthropicProvider`` calls an outside model and is built only by
``provider_for`` when ``GatewaySettings.external`` exists, that is, when a key, a monthly
budget and both prices are set.

A provider returns text. Nothing it returns is trusted: ``aadhi_assistant.guard`` decides
what of it is shown.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Final, Protocol

import anthropic

from aadhi_assistant.settings import ExternalModel, GatewaySettings

__all__ = [
    "AnthropicProvider",
    "ModelDeclined",
    "ModelFailure",
    "ModelRequest",
    "ModelResponse",
    "ModelTimeout",
    "ModelUnavailable",
    "Provider",
    "RulesProvider",
    "provider_for",
]

RULES_MODEL: Final = "rules-v1"


@dataclass(frozen=True, slots=True)
class ModelRequest:
    system: str
    prompt: str
    schema: dict[str, Any]
    """JSON Schema the answer must match."""
    max_output_tokens: int
    timeout_seconds: float
    draft: str
    """The statements the agent's rules wrote from the records, as JSON. ``RulesProvider``
    returns it. An outside model never sees it."""


@dataclass(frozen=True, slots=True)
class ModelResponse:
    text: str
    input_tokens: int
    output_tokens: int
    request_id: str | None = None


class ModelFailure(Exception):
    """The model gave no usable answer. ``input_tokens`` and ``output_tokens`` are what
    the provider says it billed for the attempt, if it said."""

    def __init__(self, detail: str, *, input_tokens: int = 0, output_tokens: int = 0) -> None:
        super().__init__(detail)
        self.detail = detail
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens


class ModelUnavailable(ModelFailure):
    pass


class ModelTimeout(ModelFailure):
    pass


class ModelDeclined(ModelFailure):
    pass


class Provider(Protocol):
    kind: str
    """``RULES`` or ``EXTERNAL``."""
    model: str

    async def complete(self, request: ModelRequest) -> ModelResponse: ...


class RulesProvider:
    """No model: the agent's own draft, unchanged."""

    kind = "RULES"
    model = RULES_MODEL

    async def complete(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(request.draft, 0, 0)


class AnthropicProvider:
    """One request to the Messages API, answering in the agent's JSON Schema.

    The client does not retry: a second attempt would spend budget the gateway did not
    reserve. The model is given no tools.
    """

    kind = "EXTERNAL"

    def __init__(
        self, settings: ExternalModel, *, client: anthropic.AsyncAnthropic | None = None
    ) -> None:
        self.model = settings.model
        self._client = client or anthropic.AsyncAnthropic(api_key=settings.api_key, max_retries=0)

    async def complete(self, request: ModelRequest) -> ModelResponse:
        try:
            message = await self._client.messages.create(
                model=self.model,
                max_tokens=request.max_output_tokens,
                system=request.system,
                messages=[{"role": "user", "content": request.prompt}],
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": request.schema},
                },
                timeout=request.timeout_seconds,
            )
        except anthropic.APITimeoutError as exc:
            raise ModelTimeout("The model did not answer in time.") from exc
        except anthropic.APIConnectionError as exc:
            raise ModelUnavailable("The model could not be reached.") from exc
        except anthropic.APIStatusError as exc:
            raise ModelUnavailable(f"The model provider answered {exc.status_code}.") from exc
        used = {
            "input_tokens": int(message.usage.input_tokens)
            + int(message.usage.cache_creation_input_tokens or 0)
            + int(message.usage.cache_read_input_tokens or 0),
            "output_tokens": int(message.usage.output_tokens),
        }
        if message.stop_reason == "refusal":
            raise ModelDeclined("The model declined to answer.", **used)
        if message.stop_reason != "end_turn":
            # max_tokens, schema_enforcement_failed and anything new: no complete answer.
            raise ModelFailure(
                f"The model stopped without an answer ({message.stop_reason}).", **used
            )
        texts = [block.text for block in message.content if block.type == "text"]
        if not texts:
            raise ModelFailure("The model returned no text.", **used)
        return ModelResponse(texts[-1], request_id=message._request_id, **used)


def provider_for(settings: GatewaySettings) -> Provider:
    """The outside model if, and only if, the settings hold everything it needs."""
    if settings.external is None:
        return RulesProvider()
    if settings.external.provider == "anthropic":
        return AnthropicProvider(settings.external)
    raise RuntimeError("unknown provider")  # pragma: no cover - settings refuse it first


def canonical_draft(statements: list[dict[str, Any]]) -> str:
    return json.dumps({"statements": statements}, ensure_ascii=False, sort_keys=True)
