"""AADHI Quant AI contracts.

``aadhi_contracts.models`` holds every API and event schema as a Pydantic model,
``aadhi_contracts.topics`` the event registry and ``aadhi_contracts.operations`` the
operation table. All three are generated from ``packages/contracts/openapi`` by
``make contracts`` and are not committed.
"""

from aadhi_contracts.base import (
    ContractModel,
    DecimalStr,
    IdStr,
    format_decimal,
    parse_decimal,
)

__all__ = ["ContractModel", "DecimalStr", "IdStr", "format_decimal", "parse_decimal"]

try:  # pragma: no cover - exercised implicitly by every import
    from aadhi_contracts._generated import models, operations, topics
except ModuleNotFoundError as exc:  # pragma: no cover
    raise ImportError(
        "Generated contract code is missing. Run `make contracts` from the repository root."
    ) from exc

__all__ += ["models", "operations", "topics"]
