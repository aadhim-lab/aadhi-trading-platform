"""Settings of the AI gateway, and the one rule about outside calls.

An outside model is called only when all of these are set: a provider, its key, a monthly
budget above zero and both token prices. Anything missing means the gateway answers from
the records by fixed rules (``RULES``), which costs nothing and sends nothing anywhere.
There is no default key, budget or price.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from aadhi_sdk.config import secret

__all__ = ["BUDGET_CURRENCY", "ExternalModel", "GatewaySettings"]

BUDGET_CURRENCY = "USD"
_PROVIDERS = frozenset({"anthropic"})
DEFAULT_MODEL = "claude-opus-5-6"


def _decimal(name: str) -> Decimal | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise RuntimeError(f"{name} is not a decimal number") from None
    if not value.is_finite() or value < 0:
        raise RuntimeError(f"{name} must be zero or more")
    return value


def _integer(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    value = int(raw)
    if value < 0:
        raise RuntimeError(f"{name} must be zero or more")
    return value


@dataclass(frozen=True, slots=True)
class ExternalModel:
    """Everything an outside call needs. Exists only when nothing is missing."""

    provider: str
    model: str
    api_key: str
    monthly_budget: Decimal
    input_price_per_million: Decimal
    output_price_per_million: Decimal

    def __repr__(self) -> str:  # the key never reaches a log or a traceback
        return f"ExternalModel(provider={self.provider!r}, model={self.model!r})"


@dataclass(frozen=True, slots=True)
class GatewaySettings:
    external: ExternalModel | None
    reason: str
    """Why outside calls are on or off, in words a person can act on."""
    tenant_monthly_tokens: int = 2_000_000
    runs_per_minute: int = 20

    @classmethod
    def from_env(cls) -> GatewaySettings:
        limits = {
            "tenant_monthly_tokens": _integer("AADHI_AI_TENANT_MONTHLY_TOKENS", 2_000_000),
            "runs_per_minute": _integer("AADHI_AI_RUNS_PER_MINUTE", 20),
        }
        provider = os.environ.get("AADHI_AI_PROVIDER", "").strip().lower()
        if not provider:
            return cls(
                None, "No outside model is configured. Answers come from the records.", **limits
            )
        if provider not in _PROVIDERS:
            raise RuntimeError(f"AADHI_AI_PROVIDER must be one of {sorted(_PROVIDERS)}")
        key = secret("AADHI_AI_API_KEY")
        budget = _decimal("AADHI_AI_MONTHLY_BUDGET_USD")
        price_in = _decimal("AADHI_AI_INPUT_PRICE_PER_MTOK_USD")
        price_out = _decimal("AADHI_AI_OUTPUT_PRICE_PER_MTOK_USD")
        missing = [
            name
            for name, value in (
                ("the provider key", key),
                ("a monthly budget above zero", budget),
                ("the input token price", price_in),
                ("the output token price", price_out),
            )
            if not value
        ]
        if missing or key is None or budget is None or price_in is None or price_out is None:
            return cls(
                None,
                "Outside calls are off until these are set: " + ", ".join(missing) + ".",
                **limits,
            )
        model = os.environ.get("AADHI_AI_MODEL", "").strip() or DEFAULT_MODEL
        return cls(
            ExternalModel(provider, model, key, budget, price_in, price_out),
            "A provider key and a monthly budget are set.",
            **limits,
        )
