"""Base class and exact-decimal type for every generated contract model."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, PlainSerializer, StringConstraints

__all__ = ["ContractModel", "DecimalStr", "IdStr", "format_decimal", "parse_decimal"]

_MAX_DIGITS = 40


def parse_decimal(value: Any) -> Decimal:
    """Parse an exact decimal. Floats are refused because they are not exact."""
    if isinstance(value, bool):
        raise ValueError("a boolean is not a decimal")
    if isinstance(value, float):
        raise ValueError("floating point is not allowed for money, prices or quantities")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        text = value
        if len(text) > _MAX_DIGITS or not _is_plain_decimal(text):
            raise ValueError("expected a plain decimal string such as '1250.50'")
        try:
            result = Decimal(text)
        except InvalidOperation as exc:  # pragma: no cover - guarded by _is_plain_decimal
            raise ValueError("invalid decimal") from exc
    else:
        raise ValueError(f"cannot read a decimal from {type(value).__name__}")
    if not result.is_finite():
        raise ValueError("decimal must be finite")
    return result


def _is_plain_decimal(text: str) -> bool:
    body = text[1:] if text.startswith("-") else text
    if not body:
        return False
    whole, dot, fraction = body.partition(".")
    if not whole.isascii() or not whole.isdigit():
        return False
    if len(whole) > 1 and whole.startswith("0"):
        return False
    return not dot or (fraction.isascii() and fraction.isdigit())


def format_decimal(value: Decimal) -> str:
    """Plain decimal string: no exponent, scale preserved, no negative zero."""
    if not value.is_finite():
        raise ValueError("decimal must be finite")
    text = format(value, "f")
    if value.is_zero() and text.startswith("-"):
        text = text[1:]
    return text


DecimalStr = Annotated[
    Decimal,
    BeforeValidator(parse_decimal),
    PlainSerializer(format_decimal, return_type=str, when_used="json"),
]
"""An exact decimal that travels as a string and can never be built from a float."""


IdStr = Annotated[str, StringConstraints(pattern=r"^[a-z]{2,5}_[0-9a-hjkmnp-tv-z]{26}$")]
"""A prefixed identifier inside a list. A plain ``str`` at runtime, validated on input."""


class ContractModel(BaseModel):
    """Base for all contract models: strict about unknown enum values, tolerant of extra
    fields only where the schema allows them, and stable when serialised."""

    model_config = ConfigDict(
        populate_by_name=True,
        validate_assignment=True,
        ser_json_timedelta="iso8601",
        use_enum_values=False,
    )

    def to_wire(self) -> dict[str, Any]:
        """JSON-ready dict exactly as it goes on the wire (decimals as strings, UTC times)."""
        return self.model_dump(mode="json", exclude_none=False)
