"""The line that stays with figures a price provider forbids passing on."""

from __future__ import annotations

from typing import Any

import pytest
from aadhi_sdk import sharing
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.req("V3-14.05")

LINE = "Contains figures derived from CoinDCX prices. Not for sharing."


def test_an_internal_exchange_feed_is_restricted_and_named_by_its_venue() -> None:
    assert sharing.restricted_source("EXCHANGE_PUBLIC_INTERNAL", "COINDCX") == "COINDCX"
    for open_source in ("SYNTHETIC", "USER_HISTORY", "LICENSED", None):
        assert sharing.restricted_source(open_source, "COINDCX") is None
    assert sharing.restricted_source("EXCHANGE_PUBLIC_INTERNAL", None) is None


def test_the_notice_names_the_provider_as_it_writes_its_own_name() -> None:
    assert sharing.notice(["COINDCX"]) == LINE
    assert sharing.notice(["COINDCX", None, "COINDCX"]) == LINE
    assert sharing.notice([]) is None and sharing.notice([None]) is None


def test_several_providers_are_all_named_and_an_unlisted_one_keeps_its_code() -> None:
    assert sharing.notice(["XYZ", "COINDCX"]) == (
        "Contains figures derived from CoinDCX and XYZ prices. Not for sharing."
    )
    assert sharing.notice(["B", "A", "C"]) == (
        "Contains figures derived from A, B and C prices. Not for sharing."
    )


@given(st.lists(st.one_of(st.none(), st.sampled_from(["COINDCX", "ABC", "XYZ"]))))
def test_a_notice_exists_exactly_when_something_is_restricted(found: list[str | None]) -> None:
    codes = sharing.sources(found)
    assert codes == sorted(set(codes)) and set(codes) == {c for c in found if c}
    line = sharing.notice(found)
    assert (line is None) == (not codes)
    if line:
        assert line.endswith("Not for sharing.")
        assert all(sharing.PROVIDER_NAMES.get(c, c) in line for c in codes)
    assert sharing.notice(reversed(found)) == line


# -- signed records: the line is read from what the record's payloads say ---------------

COINDCX = {"provider": "CoinDCX", "venue": "COINDCX", "data_source": "EXCHANGE_PUBLIC_INTERNAL", "sharing": "NOT_FOR_SHARING"}  # fmt: skip
SIM = {"provider": "AADHI simulated market", "venue": "SIM", "data_source": "SYNTHETIC", "sharing": "OPEN"}  # fmt: skip


@pytest.mark.req("V3-27.04", "V3-27.06")
def test_a_record_on_restricted_prices_gets_the_line_naming_the_provider() -> None:
    assert sharing.record_notice([{"price_sources": [COINDCX]}]) == LINE
    assert sharing.record_notice([{"quote": {"bid": "1", "price_source": COINDCX}}]) == LINE
    # Wherever it sits, in whichever event, and named once however often it appears.
    deep = [{"a": 1}, {"checks": [{"observed": "5", "inputs": {"price_source": COINDCX}}]}]
    assert sharing.record_notice([*deep, {"price_sources": [COINDCX, COINDCX]}]) == LINE
    other = {**COINDCX, "provider": "Binance", "venue": "BINANCE"}
    third = {**COINDCX, "provider": "Kraken", "venue": "KRAKEN"}
    assert sharing.record_notice([{"price_sources": [COINDCX, other]}]) == (
        "Contains figures derived from Binance and CoinDCX prices. Not for sharing."
    )
    assert sharing.record_providers([{"price_sources": [third, COINDCX, other]}]) == [
        "Binance", "CoinDCX", "Kraken",
    ]  # fmt: skip
    assert "Binance, CoinDCX and Kraken prices" in str(
        sharing.record_notice([{"price_sources": [third, COINDCX, other]}])
    )


@pytest.mark.req("V3-27.04", "V3-27.06")
def test_open_prices_need_no_line() -> None:
    assert sharing.record_notice([]) is None
    assert (
        sharing.record_notice([{"price_sources": [SIM]}, {"quote": {"data_source": "SYNTHETIC"}}])
        is None
    )
    assert (
        sharing.record_notice(
            [{"data_source": "USER_HISTORY"}, {"data_source": None}, None, "x", 3]
        )
        is None
    )
    assert sharing.record_notice([{"price_sources": None, "price_source": None}]) is None
    assert sharing.record_providers([{"net_edge": {"amount": "1.00", "currency": "INR"}}]) is None


@pytest.mark.req("V3-27.04", "V3-27.06")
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
    line = sharing.record_notice([payload])
    assert line is not None and line.endswith("Not for sharing.")


@pytest.mark.req("V3-27.04", "V3-27.06")
def test_without_a_usable_name_the_line_says_exchange_prices() -> None:
    unnamed = "Contains figures derived from exchange prices. Not for sharing."
    assert (
        sharing.record_notice([{"quote": {"data_source": "EXCHANGE_PUBLIC_INTERNAL"}}]) == unnamed
    )
    # A name is printed on exports, so only a plain name is ever printed.
    for name in ["=cmd()", "x" * 41, "", "Co\nin", "<b>", 7, None]:
        assert sharing.record_notice([{"price_source": {**COINDCX, "provider": name}}]) == unnamed
    # A named provider is not lost because another entry has no name.
    mixed = [{"price_sources": [COINDCX]}, {"quote": {"data_source": "EXCHANGE_PUBLIC_INTERNAL"}}]
    assert sharing.record_notice(mixed) == LINE


@pytest.mark.req("V3-27.04", "V3-27.06")
def test_a_source_that_says_open_is_open_and_one_that_says_nothing_goes_by_its_kind() -> None:
    assert sharing.is_restricted(COINDCX) and not sharing.is_restricted(SIM)
    assert not sharing.is_restricted({"data_source": "SYNTHETIC"})
    assert sharing.is_restricted({"data_source": "LICENSED"}) and sharing.is_restricted({})


@pytest.mark.req("V3-27.04", "V3-27.06")
def test_a_bare_provider_code_in_a_record_is_read_as_reports_write_it() -> None:
    assert sharing.record_notice([{"price_source": "COINDCX"}]) == LINE
    assert sharing.record_notice([{"price_sources": ["COINDCX", "XYZ"]}]) == sharing.notice(
        ["COINDCX", "XYZ"]
    )
    assert sharing.record_notice([{"price_sources": ["=cmd()", 7]}]) == (
        "Contains figures derived from exchange prices. Not for sharing."
    )
    assert sharing.record_notice([{"price_source": "", "price_sources": []}]) is None
