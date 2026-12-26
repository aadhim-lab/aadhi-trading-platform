"""IDs, canonical hashing and event envelopes. Evidence for V3-13.01 and V3-13.14."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from aadhi_contracts import models, topics
from aadhi_sdk import events
from aadhi_sdk.canonical import canonical_json, hash_excluding, sha256_hex
from aadhi_sdk.ids import PREFIXES, id_timestamp, is_valid_id, new_id
from hypothesis import given
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-13.01", "V3-13.14")]


# IDs ------------------------------------------------------------------------------------
def test_ids_match_the_contract_pattern_and_are_unique_and_ordered() -> None:
    ids = [new_id("order") for _ in range(5000)]
    assert all(is_valid_id(i, "order") for i in ids)
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids), "IDs must sort by creation time"
    assert abs(id_timestamp(ids[0]) - datetime.now(UTC)) < timedelta(seconds=5)


def test_prefixes_are_unique_and_unknown_entities_are_refused() -> None:
    assert len(set(PREFIXES.values())) == len(PREFIXES)
    with pytest.raises(ValueError):
        new_id("not-an-entity")
    assert not is_valid_id("ord_123")
    assert not is_valid_id(new_id("order"), "fill")
    assert not is_valid_id(None)


# Canonical JSON (RFC 8785) ----------------------------------------------------------------
def test_canonical_form_sorts_keys_and_has_no_whitespace() -> None:
    assert canonical_json({"b": 1, "a": [True, None, "x"]}) == '{"a":[true,null,"x"],"b":1}'
    assert canonical_json({"amount": Decimal("1250.50")}) == '{"amount":"1250.50"}'


def test_rfc8785_key_ordering_uses_utf16_code_units() -> None:
    # From RFC 8785 section 3.2.3: expected order of these keys.
    value = {"\u20ac": 1, "\r": 2, "\ufb33": 3, "1": 4, "\U0001f600": 5, "\x80": 6, "\u00f6": 7}
    keys = list(json.loads(canonical_json(value)).keys())
    assert keys == ["\r", "1", "\x80", "\u00f6", "\u20ac", "\U0001f600", "\ufb33"]


def test_non_ascii_is_emitted_literally_and_hash_is_sha256_of_utf8() -> None:
    value = {"name": "आधि", "q": 'a"b\\c\n'}
    text = canonical_json(value)
    assert "आधि" in text and '\\"' in text and "\\n" in text
    assert sha256_hex(value) == hashlib.sha256(text.encode("utf-8")).hexdigest()


_VALUES = st.recursive(
    st.none() | st.booleans() | st.integers(-(2**53) + 1, 2**53 - 1) | st.text(),
    lambda inner: st.lists(inner) | st.dictionaries(st.text(), inner),
    max_leaves=30,
)


@given(_VALUES)
def test_the_text_is_what_the_rules_say_for_any_value(value: object) -> None:
    """Compared with the rules written out one value at a time, at every depth."""

    def spelled_out(item: object) -> str:
        if isinstance(item, dict):
            keys = sorted(item, key=lambda key: key.encode("utf-16-be"))
            return "{" + ",".join(f"{spelled_out(k)}:{spelled_out(item[k])}" for k in keys) + "}"
        if isinstance(item, list):
            return "[" + ",".join(map(spelled_out, item)) + "]"
        return json.dumps(item, ensure_ascii=False)

    assert canonical_json(value) == spelled_out(value)


def test_floats_big_integers_and_raw_datetimes_are_refused() -> None:
    for bad in [{"x": 1.5}, {"x": 2**53}, {"x": datetime.now(UTC)}, {1: "x"}, {"x": {1, 2}}]:
        with pytest.raises((TypeError, ValueError)):
            canonical_json(bad)


def test_key_order_does_not_change_the_hash_but_any_value_change_does() -> None:
    a = {"side": "BUY", "quantity": "10", "limit_price": None}
    b = {"limit_price": None, "quantity": "10", "side": "BUY"}
    assert sha256_hex(a) == sha256_hex(b)
    assert sha256_hex(a) != sha256_hex({**a, "quantity": "10.0"})
    assert sha256_hex(a) != sha256_hex({**a, "limit_price": "1"})


def test_model_and_its_wire_form_hash_the_same() -> None:
    money = models.Money(amount="12.340", currency="INR")
    assert sha256_hex(money) == sha256_hex({"amount": "12.340", "currency": "INR"})
    assert hash_excluding({"a": 1, "hash": "zz"}, "hash") == sha256_hex({"a": 1})


# Events -----------------------------------------------------------------------------------
def _quote() -> models.Quote:
    now = datetime.now(UTC)
    return models.Quote(
        instrument_id=new_id("instrument"), bid="100.05", ask="100.10", last="100.10",
        currency="INR", as_of=now, received_at=now, stale=False,
        data_source=models.DataSource.SYNTHETIC, sequence=7,
    )  # fmt: skip


def _halt() -> models.Halt:
    return models.Halt(
        halt_id=new_id("halt"), scope=models.HaltScope.TENANT, status="ACTIVE", reason="test",
        kill_epoch=3, created_by="usr_x", created_at=datetime.now(UTC), open_orders_at_halt=2,
        cancel_requests_sent=2,
    )  # fmt: skip


def _report(simulated: bool = True) -> models.TcaReport:
    return models.TcaReport(
        tca_id=new_id("tca"), subject_id="x", account_id=new_id("account"),
        stage=models.TcaStage.POST_TRADE_RECONCILED, coverage=models.TcaCoverage.FILL_ONLY,
        side=models.Side.BUY, intended_quantity="10", executed_quantity="10",
        explicit_costs=models.CostBreakdown(currency="INR", total="12.50"),
        calculated_at=datetime.now(UTC), model_version="1", simulated=simulated,
    )  # fmt: skip


def test_event_round_trip_validates_envelope_and_payload() -> None:
    quote = _quote()
    envelope = events.new_event(
        topics.MARKET_QUOTE_V1, quote, producer="data", correlation_id="c-1", sequence=1
    )
    assert envelope.partition_key == quote.instrument_id
    assert envelope.simulated is True and envelope.tenant_id is None
    wire = envelope.model_dump_json()
    assert '"bid":"100.05"' in wire, "decimals travel as strings"
    parsed, payload = events.parse_event(wire)
    assert parsed == envelope and payload == quote


def test_private_events_need_a_tenant_and_the_owning_producer() -> None:
    report = _report()
    with pytest.raises(ValueError, match="tenant_id"):
        events.new_event(
            "tca.calculated/v1", report, producer="tca", correlation_id="c", sequence=0
        )
    with pytest.raises(PermissionError):
        events.new_event(
            "tca.calculated/v1", report, producer="oms", correlation_id="c", sequence=0,
            tenant_id=new_id("tenant"),
        )  # fmt: skip
    ok = events.new_event(
        "tca.calculated/v1", report, producer="tca", correlation_id="c", sequence=0,
        tenant_id=new_id("tenant"),
    )  # fmt: skip
    assert ok.classification is models.DataClassification.CONFIDENTIAL


def test_wrong_payload_unknown_topic_and_simulated_mismatch_are_refused() -> None:
    with pytest.raises(TypeError):
        events.new_event(
            "market.quote/v1", _halt(), producer="data", correlation_id="c", sequence=0
        )
    with pytest.raises(ValueError, match="unknown event type"):
        events.new_event("made.up/v1", _quote(), producer="data", correlation_id="c", sequence=0)
    with pytest.raises(ValueError, match="simulated"):
        events.new_event(
            "tca.calculated/v1", _report(simulated=True), producer="tca", correlation_id="c",
            sequence=0, tenant_id=new_id("tenant"), simulated=False,
        )  # fmt: skip


def test_incoming_events_with_bad_payload_or_missing_tenant_are_refused() -> None:
    good = events.new_event(
        "tca.calculated/v1", _report(), producer="tca", correlation_id="c", sequence=0,
        tenant_id=new_id("tenant"),
    ).model_dump(mode="json")  # fmt: skip
    events.parse_event(good)
    with pytest.raises(ValueError):
        events.parse_event({**good, "tenant_id": None})
    with pytest.raises(ValueError):
        events.parse_event({**good, "schema_version": 2})
    with pytest.raises(ValueError):
        events.parse_event({**good, "payload": {**good["payload"], "intended_quantity": 10.5}})
    with pytest.raises(ValueError):
        events.parse_event({**good, "unexpected": 1})
    # An envelope that disagrees with what it carries, or names another sender.
    for change in ({"producer": "oms"}, {"simulated": False}, {"partition_key": new_id("account")}):
        with pytest.raises(ValueError):
            events.parse_event({**good, **change})


def test_a_derived_id_is_the_same_everywhere_and_differs_by_name_time_and_entity() -> None:
    from aadhi_sdk.ids import derived_id

    at = datetime(2026, 11, 27, 3, 45, tzinfo=UTC)
    first = derived_id("instrument", at, "SIM:SIMINDEX27FEBFUT")
    assert first == derived_id("instrument", at, "SIM:SIMINDEX27FEBFUT")
    assert first == "ins_" + first[4:] and is_valid_id(first, "instrument")
    assert id_timestamp(first) == at
    others = {
        derived_id("instrument", at, "SIM:SIMINDEX27FEBFUT "),
        derived_id("instrument", at + timedelta(milliseconds=1), "SIM:SIMINDEX27FEBFUT"),
        derived_id("order", at, "SIM:SIMINDEX27FEBFUT")[4:],
    }
    assert len(others | {first, first[4:]}) == 5
    with pytest.raises(ValueError):
        derived_id("nothing", at, "x")
    with pytest.raises(ValueError):
        derived_id("instrument", at.replace(tzinfo=None), "x")
    with pytest.raises(ValueError):
        derived_id("instrument", datetime(1960, 1, 1, tzinfo=UTC), "x")
