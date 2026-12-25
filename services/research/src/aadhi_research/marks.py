"""The line a price provider's terms require on every answer worked out from its prices.

A test and a final check keep the line they were stored with. One stored before the line
existed says only where its prices came from; it gets the line without the provider's name.
"""

from __future__ import annotations

from typing import Final

from aadhi_contracts import models
from aadhi_sdk import sharing

__all__ = ["line"]

_UNNAMED: Final = "exchange"


def _own(record: models.Backtest | models.ExperimentResult) -> str | None:
    if record.sharing_notice:
        return record.sharing_notice
    source = record.data_source
    return sharing.notice([sharing.restricted_source(source.value if source else None, _UNNAMED)])


def line(*records: models.Backtest | models.ExperimentResult | None) -> str | None:
    """What an answer that shows figures of these records must carry, or None."""
    found = dict.fromkeys(own for r in records if r is not None and (own := _own(r)))
    return " ".join(found) or None
