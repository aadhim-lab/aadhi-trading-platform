"""The one rule that says whether a record's figures may be shared, and words the line."""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_sdk import sharing

pytestmark = pytest.mark.req("V3-27.04", "V3-27.06")

COINDCX = {"provider": "CoinDCX", "venue": "COINDCX", "data_source": "EXCHANGE_PUBLIC_INTERNAL", "sharing": "NOT_FOR_SHARING"}  # fmt: skip
SIM = {"provider": "AADHI simulated market", "venue": "SIM", "data_source": "SYNTHETIC", "sharing": "OPEN"}  # fmt: skip
LINE = "Contains figures derived from CoinDCX prices. Not for sharing."


def test_a_record_on_restricted_prices_gets_the_line_naming_the_provider() -> None:
    assert sharing.notice([{"price_sources": [COINDCX]}]) == LINE
    assert sharing.notice([{"quote": {"bid": "1", "price_source": COINDCX}}]) == LINE
    # Wherever it sits, in whichever event, and named once however often it appears.
    deep = [{"a": 1}, {"checks": [{"observed": "5", "inputs": {"price_source": COINDCX}}]}]
    assert sharing.notice([*deep, {"price_sources": [COINDCX, COINDCX]}]) == LINE
    other = {**COINDCX, "provider": "Binance", "venue": "BINANCE"}
    third = {**COINDCX, "provider": "Kraken", "venue": "KRAKEN"}
    assert sharing.notice([{"price_sources": [COINDCX, other]}]) == (
        "Contains figures derived from Binance and CoinDCX prices. Not for sharing."
    )
    assert sharing.providers([{"price_sources": [third, COINDCX, other]}]) == [
        "Binance", "CoinDCX", "Kraken",
    ]  # fmt: skip
    assert "Binance, CoinDCX and Kraken prices" in str(
        sharing.notice([{"price_sources": [third, COINDCX, other]}])
    )


def test_open_prices_need_no_line() -> None:
    assert sharing.notice([]) is None
    assert (
        sharing.notice([{"price_sources": [SIM]}, {"quote": {"data_source": "SYNTHETIC"}}]) is None
    )
    assert (
        sharing.notice([{"data_source": "USER_HISTORY"}, {"data_source": None}, None, "x", 3])
        is None
    )
    assert sharing.notice([{"price_sources": None, "price_source": None}]) is None
    assert sharing.providers([{"net_edge": {"amount": "1.00", "currency": "INR"}}]) is None


@pytest.mark.parametrize(
    "payload",
    [
        {"quote": {"data_source": "EXCHANGE_PUBLIC_INTERNAL"}},
        {"quote": {"data_source": "LICENSED"}},
        {"quote": {"data_source": "SOMETHING_NEW"}},
        {"price_source": {"provider": "CoinDCX", "sharing": "ASK_FIRST"}},
        {"price_source": {"venue": "COINDCX", "data_source": "EXCHANGE_PUBLIC_INTERNAL"}},
        {"price_sources": ["COINDCX"]},
        {"price_source": {"data_source": "SYNTHETIC", "sharing": "NOT_FOR_SHARING"}},
    ],
)
def test_anything_not_known_to_be_open_is_not_for_sharing(payload: dict[str, Any]) -> None:
    line = sharing.notice([payload])
    assert line is not None and line.endswith("Not for sharing.")


def test_without_a_usable_name_the_line_says_exchange_prices() -> None:
    unnamed = "Contains figures derived from exchange prices. Not for sharing."
    assert sharing.notice([{"quote": {"data_source": "EXCHANGE_PUBLIC_INTERNAL"}}]) == unnamed
    # A name is printed on exports, so only a plain name is ever printed.
    for name in ["=cmd()", "x" * 41, "", "Co\nin", "<b>", 7, None]:
        assert sharing.notice([{"price_source": {**COINDCX, "provider": name}}]) == unnamed
    # A named provider is not lost because another entry has no name.
    mixed = [{"price_sources": [COINDCX]}, {"quote": {"data_source": "EXCHANGE_PUBLIC_INTERNAL"}}]
    assert sharing.notice(mixed) == LINE


def test_a_source_that_says_open_is_open_and_one_that_says_nothing_goes_by_its_kind() -> None:
    assert sharing.is_restricted(COINDCX) and not sharing.is_restricted(SIM)
    assert not sharing.is_restricted({"data_source": "SYNTHETIC"})
    assert sharing.is_restricted({"data_source": "LICENSED"}) and sharing.is_restricted({})
