"""The line that stays with figures a price provider forbids passing on."""

from __future__ import annotations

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
