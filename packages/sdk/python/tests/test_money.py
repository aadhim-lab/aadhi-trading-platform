"""Exact money arithmetic. Evidence for V3-13.13 (exact decimals with currency) and AT-07."""

from __future__ import annotations

import importlib.util
import json
from decimal import Decimal
from pathlib import Path

import pytest
from aadhi_sdk.money import (
    CurrencyMismatchError,
    Money,
    Rounding,
    allocate,
    divide,
    notional,
    quantize_to_step,
    to_decimal,
    to_wire,
)
from hypothesis import given
from hypothesis import strategies as st

pytestmark = [pytest.mark.req("V3-13.01", "V3-13.13"), pytest.mark.at("AT-07")]

TESTDATA = Path(__file__).resolve().parents[2] / "testdata"
VECTORS = json.loads((TESTDATA / "money_vectors.json").read_text(encoding="utf-8"))

decimals = st.decimals(
    min_value=Decimal("-1e12"), max_value=Decimal("1e12"), allow_nan=False, allow_infinity=False,
    places=8,
)  # fmt: skip


def test_committed_vectors_match_the_reference_implementation() -> None:
    spec = importlib.util.spec_from_file_location("gen", TESTDATA / "generate_vectors.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.build() == VECTORS, "run packages/sdk/testdata/generate_vectors.py"


@pytest.mark.parametrize("text", VECTORS["parse_valid"])
def test_valid_decimal_strings_round_trip(text: str) -> None:
    assert to_wire(to_decimal(text)) == text


@pytest.mark.parametrize("text", VECTORS["parse_invalid"])
def test_invalid_decimal_strings_are_refused(text: str) -> None:
    with pytest.raises(ValueError):
        to_decimal(text)


@pytest.mark.parametrize("value", [1.1, 0.0, float("nan"), True, None, b"1", [1]])
def test_floats_and_other_types_are_refused(value: object) -> None:
    with pytest.raises(ValueError):
        to_decimal(value)


def test_float_is_refused_inside_arithmetic() -> None:
    with pytest.raises(ValueError):
        Money.of("10", "INR").times(1.5)
    with pytest.raises(ValueError):
        Money(1.5, "INR")  # type: ignore[arg-type]


def test_known_values() -> None:
    assert (Money.of("0.1", "INR") + Money.of("0.2", "INR")) == Money.of("0.3", "INR")
    assert to_wire(notional(Money.of("2450.35", "INR"), "15").amount) == "36755.25"
    assert to_wire(quantize_to_step("101.025", "0.05", Rounding.HALF_EVEN)) == "101.00"
    assert to_wire(quantize_to_step("101.075", "0.05", Rounding.HALF_EVEN)) == "101.10"
    assert to_wire(divide("1", "3", 4, Rounding.HALF_EVEN)) == "0.3333"
    assert to_wire(Money.of("-0.004", "INR").round(Rounding.HALF_EVEN).amount) == "0.00"
    assert Money.of("1.005", "INR").round(Rounding.HALF_UP) == Money.of("1.01", "INR")
    assert Money.of("0.123456789", "BTC").round(Rounding.DOWN) == Money.of("0.12345678", "BTC")
    assert str(Money.of("1250.50", "INR")) == "1250.50 INR"


def test_currencies_never_mix() -> None:
    with pytest.raises(CurrencyMismatchError):
        Money.of("1", "INR") + Money.of("1", "USD")
    with pytest.raises(CurrencyMismatchError):
        assert Money.of("1", "INR") < Money.of("2", "USD")
    assert Money.of("1", "INR") != Money.of("1", "USD")
    for bad in ["inr", "IN", "RUPEES_LONG", "IN R", ""]:
        with pytest.raises(ValueError):
            Money.of("1", bad)


def test_wire_format_is_a_string_pair() -> None:
    money = Money.of("1250.50", "INR")
    assert money.to_wire() == {"amount": "1250.50", "currency": "INR"}
    assert Money.from_wire(money.to_wire()) == money
    assert json.dumps(money.to_wire()) == '{"amount": "1250.50", "currency": "INR"}'


def test_equal_amounts_hash_equal_whatever_their_scale() -> None:
    assert Money.of("1.0", "INR") == Money.of("1.00", "INR")
    assert len({Money.of("1.0", "INR"), Money.of("1.00", "INR")}) == 1


@pytest.mark.parametrize("case", VECTORS["add"])
def test_vector_add(case: list[str]) -> None:
    assert to_wire((Money.of(case[0], "INR") + Money.of(case[1], "INR")).amount) == case[2]


@pytest.mark.parametrize("case", VECTORS["quantize"][::7])
def test_vector_quantize(case: list[str]) -> None:
    assert to_wire(quantize_to_step(case[0], case[1], Rounding(case[2]))) == case[3]


def test_allocate_examples() -> None:
    shares = allocate(Money.of("100.00", "INR"), [1, 1, 1])
    assert [to_wire(s.amount) for s in shares] == ["33.34", "33.33", "33.33"]
    with pytest.raises(ValueError):
        allocate(Money.of("1.001", "INR"), [1, 1])
    with pytest.raises(ValueError):
        allocate(Money.of("1.00", "INR"), [0, 0])
    with pytest.raises(ValueError):
        allocate(Money.of("1.00", "INR"), [1, -1])


@given(
    units=st.integers(min_value=-(10**12), max_value=10**12),
    weights=st.lists(st.integers(min_value=0, max_value=1000), min_size=1, max_size=12),
)
def test_allocation_never_creates_or_loses_a_unit(units: int, weights: list[int]) -> None:
    if sum(weights) == 0:
        weights[0] = 1
    amount = Money(Decimal(units).scaleb(-2), "INR")
    shares = allocate(amount, weights)
    assert sum((s.amount for s in shares), Decimal(0)) == amount.amount
    assert len(shares) == len(weights)
    for share, weight in zip(shares, weights, strict=True):
        if weight == 0:
            assert share.is_zero
        assert share.amount == share.amount.quantize(Decimal("0.01"))
        assert share.amount * amount.amount >= 0  # a share never has the opposite sign


@given(a=decimals, b=decimals, c=decimals)
def test_addition_is_exact_and_associative(a: Decimal, b: Decimal, c: Decimal) -> None:
    x, y, z = Money(a, "INR"), Money(b, "INR"), Money(c, "INR")
    assert (x + y) + z == x + (y + z)
    assert (x + y) - y == x
    assert x + y == y + x


@given(value=decimals, step=st.sampled_from(["0.01", "0.05", "0.25", "1", "5", "0.00000001"]))
def test_quantize_lands_on_the_grid_and_stays_within_one_step(value: Decimal, step: str) -> None:
    increment = Decimal(step)
    for mode in Rounding:
        result = quantize_to_step(value, step, mode)
        assert result % increment == 0
        assert abs(result - value) < increment
    assert quantize_to_step(value, step, Rounding.FLOOR) <= value
    assert quantize_to_step(value, step, Rounding.CEILING) >= value
    assert abs(quantize_to_step(value, step, Rounding.DOWN)) <= abs(value)
