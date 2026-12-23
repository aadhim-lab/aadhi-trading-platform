"""AT-07, financial accuracy: amounts are exact decimals and floating point is refused."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction

import pytest
from aadhi_contracts import models
from aadhi_sdk.ids import new_id
from aadhi_sdk.money import Money, total
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

AMOUNTS = st.decimals(
    min_value=Decimal("-1000000000"), max_value=Decimal("1000000000"), places=8,
    allow_nan=False, allow_infinity=False,
)  # fmt: skip


@pytest.mark.scenario("AT-07.01")
@pytest.mark.req("V3-13.01")
@given(amounts=st.lists(AMOUNTS, min_size=1, max_size=30))
def test_sums_are_exact(amounts: list[Decimal]) -> None:
    """Adding amounts gives the exact rational sum, and the wire form is a decimal string that reads back to the same value."""
    money = [Money.of(format(amount, "f"), "INR") for amount in amounts]
    summed = total(money, "INR")
    assert Fraction(summed.amount) == sum((Fraction(a) for a in amounts), Fraction(0))
    wire = summed.to_wire()
    assert isinstance(wire["amount"], str) and "e" not in wire["amount"].lower()
    assert Money.from_wire(wire) == summed


@pytest.mark.scenario("AT-07.01")
@pytest.mark.req("V3-13.01")
@pytest.mark.parametrize("value", [0.1, 1.0, 1e-9, float("nan"), float("inf")])
def test_the_money_type_refuses_floating_point(value: float) -> None:
    """A float is refused when an amount is made, inside arithmetic, and in the wire model."""
    with pytest.raises((TypeError, ValueError)):
        Money.of(value, "INR")
    with pytest.raises((TypeError, ValueError)):
        Money.of("100", "INR").times(value)
    with pytest.raises(ValidationError):
        models.Money.model_validate({"amount": value, "currency": "INR"})


@pytest.mark.scenario("AT-07.01")
@pytest.mark.req("V3-13.01")
@pytest.mark.parametrize("field", ["quantity", "limit_price"])
def test_an_order_with_a_floating_point_number_is_refused(field: str) -> None:
    """An order request whose quantity or price is a JSON number instead of a decimal string does not validate."""
    order = {
        "account_id": new_id("account"), "instrument_id": new_id("instrument"), "side": "BUY",
        "type": "LIMIT", "quantity": "10", "limit_price": "100.05", "time_in_force": "DAY",
        "client_order_id": "client-0001",
    }  # fmt: skip
    models.OrderRequest.model_validate(order)
    with pytest.raises(ValidationError) as refused:
        models.OrderRequest.model_validate({**order, field: 10.5})
    assert any(field in error["loc"] for error in refused.value.errors())
