"""What the order manager tells the simulated venue about an instrument."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from aadhi_adapter_paper.venue import ContractTerms
from aadhi_contracts import models
from aadhi_oms.orders.ports import HttpMarket, Unavailable

EXPIRY = datetime(2026, 12, 31, 10, 0, tzinfo=UTC)


class _Tokens:
    async def token_for(self, tenant_id: str) -> str:
        return "token"


class _Market(HttpMarket):
    def __init__(self, found: Any) -> None:
        super().__init__("http://data", _Tokens())
        self.found = found

    async def instrument(self, tenant_id: str, instrument_id: str) -> Any:
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


def _instrument(kind: str, multiplier: str | None, expiry: datetime | None) -> Any:
    return SimpleNamespace(
        asset_class=models.AssetClass(kind),
        contract_multiplier=None if multiplier is None else Decimal(multiplier),
        expiry=expiry,
        quote_currency="INR",
    )


def terms(found: Any) -> ContractTerms | None:
    return asyncio.run(_Market(found).terms("ten", "ins"))


@pytest.mark.req("V3-10.02")
def test_a_contract_is_passed_on_with_its_multiplier_and_its_end() -> None:
    assert terms(_instrument("FUTURE", "50", EXPIRY)) == ContractTerms(
        "FUTURE", Decimal(50), EXPIRY, "INR"
    )
    option = terms(_instrument("OPTION", "1", EXPIRY))
    assert option is not None and option.contract and option.expiry == EXPIRY


@pytest.mark.req("V3-10.02")
def test_a_share_has_no_end_and_one_unit_is_one_unit() -> None:
    share = terms(_instrument("EQUITY", None, None))
    assert share == ContractTerms("EQUITY", Decimal(1), None, "INR") and not share.contract


@pytest.mark.req("V3-10.02", "V3-11.09")
def test_an_instrument_that_is_not_known_or_cannot_be_read_has_no_terms() -> None:
    """The venue rejects an order without terms, so neither case is guessed here."""
    assert terms(None) is None
    with pytest.raises(Unavailable):
        terms(Unavailable("the data service"))
