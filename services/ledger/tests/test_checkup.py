"""The check-up of past trades (V3-29.06): the arithmetic by hand, and through the API."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_ledger import book, checkup
from aadhi_ledger.ports import CostAnalysisCharges
from aadhi_ledger.store import TradeRecord
from aadhi_sdk.ids import new_id
from hypothesis import given, settings
from hypothesis import strategies as st

from .conftest import ACCOUNT, OTHER_ACCOUNT, RELIANCE, TCS, World

pytestmark = pytest.mark.req("V3-29.06")
D = Decimal
NOW = datetime(2026, 12, 29, 9, 0, tzinfo=UTC)
_NAMES: dict[str, str] = defaultdict(lambda: new_id("instrument"))
"""An ID for every short name a test gives an instrument."""
MONDAY = datetime(2026, 11, 2, 4, 0, tzinfo=UTC)  # 09:30 in Mumbai


def trade(
    side: str, quantity: str, price: str, at: datetime, *, order: str | None = None,
    instrument: str = "ins_a", supersedes: str | None = None, **more: Any,
) -> TradeRecord:  # fmt: skip
    trade_id = new_id("trade")
    return TradeRecord(
        trade_id=trade_id, account_id="acc", instrument_id=_NAMES[instrument], side=models.Side(side),
        quantity=D(quantity), price=D(price), currency="INR", multiplier=D(1), executed_at=at,
        source_type="IMPORTED_TRADE", source_event_id="evt",
        source_confidence=models.SourceConfidence.USER_IMPORTED, simulated=False,
        broker_order_id=order or f"o-{trade_id}", recorded_at=NOW, supersedes=supersedes,
        trade_date=(at + timedelta(hours=5, minutes=30)).date(), **more,
    )  # fmt: skip


def charge(record: TradeRecord, total: str, quantity: str | None = None, known: bool = True) -> models.TcaReport:  # fmt: skip
    return models.TcaReport.model_validate(
        {
            "tca_id": new_id("tca"), "subject_id": record.trade_id, "account_id": ACCOUNT,
            "stage": "EXECUTION_OBSERVED", "coverage": "FILL_ONLY", "side": record.side,
            "intended_quantity": quantity or record.quantity,
            "executed_quantity": quantity or record.quantity,
            "explicit_costs": {"currency": "INR", "total": total},
            "turnover": {"amount": D(quantity or record.quantity) * record.price, "currency": "INR"},
            "cost_source": "SCHEDULE_ESTIMATE" if known else "NONE",
            "calculated_at": NOW, "model_version": "tca-1", "simulated": False,
        }
    )  # fmt: skip


def run(
    *records: TradeRecord, charges: list[models.TcaReport] | None = None,
    actions: tuple[book.Action, ...] = (), **period: Any,
) -> checkup.Checkup:  # fmt: skip
    """Without ``charges`` every order cost nothing, and that is known."""
    of: dict[str, list[TradeRecord]] = {}
    for record in records:
        of.setdefault(record.instrument_id, []).append(record)
    if charges is None:
        charges = [charge(r, "0") for r in records]
    holdings = [checkup.Holding(r, actions) for r in of.values()]
    found = checkup.check(holdings, charges, now=NOW, **period)
    # Everything it says fits the contract.
    for result in found.results:
        models.CheckupResults.model_validate(result)
    models.CheckupLeftOut.model_validate(found.left_out)
    return found


def after(**delta: float) -> datetime:
    return MONDAY + timedelta(**delta)


def test_a_result_is_what_was_paid_and_received_less_the_charges_of_both_sides() -> None:
    buy, sell = trade("BUY", "10", "100", MONDAY), trade("SELL", "4", "110", after(days=2))
    found = run(buy, sell, charges=[charge(buy, "5"), charge(sell, "1.50")])
    [result] = found.results
    # 4 x 10 gained. Four tenths of the purchase's 5 rupees, and all of the sale's 1.50.
    assert result["result_before_charges"] == D("40")
    assert result["charges"] == D("3.50") and result["result"] == D("36.50")
    assert result["basis"] == "AFTER_CHARGES"
    assert (result["trades"], result["gains"], result["losses"]) == (1, 1, 0)
    assert result["median_seconds_held_gains"] == 2 * 86400
    assert found.left_out["open_positions"] == 1


def test_an_order_filled_in_parts_is_one_trade() -> None:
    found = run(
        trade("BUY", "5", "100", MONDAY), trade("BUY", "5", "102", after(minutes=5)),
        trade("SELL", "3", "110", after(hours=1), order="S"),
        trade("SELL", "7", "111", after(hours=1, seconds=2), order="S"),
    )  # fmt: skip
    [result] = found.results
    assert result["trades"] == 1 and found.orders == 3
    assert result["result"] == D(3 * 110 + 7 * 111 - 5 * 100 - 5 * 102)


def test_charges_can_turn_a_gain_into_a_loss_and_that_is_counted() -> None:
    buy, sell = trade("BUY", "1", "100", MONDAY), trade("SELL", "1", "101", after(hours=1))
    [result] = run(buy, sell, charges=[charge(buy, "1"), charge(sell, "1")]).results
    assert (result["gains"], result["losses"], result["turned_by_charges"]) == (0, 1, 1)
    assert result["average_loss"] == result["largest_loss"] == D("-1")
    assert result["average_gain"] is None


@pytest.mark.parametrize("reason", ["missing", "unknown", "another quantity"])
def test_one_unknown_charge_puts_every_result_of_the_currency_before_charges(reason: str) -> None:
    buy, sell = trade("BUY", "1", "100", MONDAY), trade("SELL", "1", "101", after(hours=1))
    other = [trade("BUY", "1", "50", MONDAY, instrument="ins_b"),
             trade("SELL", "1", "60", after(hours=1), instrument="ins_b")]  # fmt: skip
    charges = [charge(r, "3") for r in (buy, *other)]
    if reason == "unknown":
        charges.append(charge(sell, "0", known=False))
    if reason == "another quantity":
        charges.append(charge(sell, "3", quantity="2"))
    [result] = run(buy, sell, *other, charges=charges).results
    assert result["basis"] == "BEFORE_CHARGES"
    assert result["charges"] is None and result["turned_by_charges"] is None
    assert result["result"] == result["result_before_charges"] == D(11)


def test_shares_bought_before_the_file_begins_get_no_result() -> None:
    """100 were held. The file starts with their sale, then a purchase and its sale."""
    old = trade("SELL", "100", "500", MONDAY)
    buy, sell = trade("BUY", "50", "10", after(days=1)), trade("SELL", "50", "12", after(days=3))
    found = run(old, buy, sell)
    [result] = found.results
    assert result["trades"] == 1 and result["result"] == D(100)
    assert found.left_out["sales_without_purchase"] == 1
    assert found.left_out["open_positions"] == 0


def test_old_shares_are_sold_first_when_new_ones_were_bought_before_the_sale() -> None:
    found = run(
        trade("BUY", "10", "100", MONDAY), trade("SELL", "15", "120", after(days=1)),
        trade("SELL", "5", "130", after(days=2)),
    )  # fmt: skip
    [result] = found.results
    # 10 were held before: they go first, so 5 of the 10 bought are in each sale.
    assert result["trades"] == 2 and result["result"] == D(5 * 20 + 5 * 30)
    assert found.left_out["sales_without_purchase"] == 1


def test_shares_held_before_a_split_are_counted_in_todays_shares() -> None:
    split = book.Action("cor", book.ActionType.SPLIT, after(days=1), numerator=5)
    found = run(
        trade("SELL", "10", "500", MONDAY), trade("SELL", "50", "100", after(days=2)),
        trade("BUY", "10", "100", after(days=3)), trade("SELL", "10", "90", after(days=4)),
        actions=(split,),
    )  # fmt: skip
    [result] = found.results
    assert result["trades"] == 1 and result["result"] == D(-100)
    assert found.left_out["sales_without_purchase"] == 2


def test_a_split_between_purchase_and_sale_is_no_loss() -> None:
    split = book.Action("cor", book.ActionType.SPLIT, after(days=1), numerator=5)
    buy, sell = trade("BUY", "10", "500", MONDAY), trade("SELL", "50", "101", after(days=2))
    [result] = run(
        buy, sell, actions=(split,), charges=[charge(buy, "5"), charge(sell, "5")]
    ).results
    assert result["result_before_charges"] == D(50) and result["charges"] == D(10)


def test_selling_first_and_buying_back_the_same_day_is_an_ordinary_trade() -> None:
    found = run(trade("SELL", "10", "100", MONDAY), trade("BUY", "10", "95", after(hours=2)))
    [result] = found.results
    assert result["result"] == D(50) and found.left_out["sales_without_purchase"] == 0
    assert result["holding"][0] == {"group": "SAME_DAY", "trades": 1, "gains": 1, "result": D(50)}


def test_a_contract_may_be_sold_short_for_days_and_one_left_to_end_is_counted() -> None:
    expiry = after(days=20)
    found = run(
        trade("SELL", "50", "100", MONDAY, expiry=expiry, margined=True),
        trade("BUY", "50", "90", after(days=3), expiry=expiry, margined=True),
        trade("BUY", "50", "8", MONDAY, instrument="ins_option", expiry=expiry),
    )  # fmt: skip
    [result] = found.results
    assert result["result"] == D(500) and result["trades"] == 1
    assert found.left_out["ended_contracts"] == 1, "its loss may be missing, and that is said"
    assert found.left_out["open_positions"] == found.left_out["sales_without_purchase"] == 0


def test_a_corrected_trade_counts_once_and_keeps_the_charge_of_its_order() -> None:
    buy = trade("BUY", "10", "100", MONDAY)
    wrong = trade("SELL", "10", "900", after(days=1), order="S")
    right = trade("SELL", "10", "90", after(days=1), order="S", supersedes=wrong.trade_id)
    [result] = run(buy, wrong, right, charges=[charge(buy, "1"), charge(wrong, "2")]).results
    assert result["trades"] == 1
    # Only the price was corrected. Until cost analysis has the new one, the charge is not known.
    assert result["basis"] == "BEFORE_CHARGES" and result["result"] == D(-100)
    again = charge(wrong, "2").model_copy(update={"turnover": models.Money(amount=D(900), currency="INR")})  # fmt: skip
    [result] = run(buy, wrong, right, charges=[charge(buy, "1"), again]).results
    assert result["basis"] == "AFTER_CHARGES" and result["result"] == D(-103)


def _size_cases(*first: TradeRecord) -> tuple[int, int]:
    """The cases of POSITION_SIZE for one order on the Tuesday after ``first``."""
    [result] = run(*first, trade("BUY", "1", "50", after(days=1), instrument="ins_z")).results
    size = result["comparisons"][1]
    return size["after_loss"]["cases"], size["after_gain"]["cases"]


@pytest.mark.parametrize(
    ("prices", "cases"),
    [
        (("90", "110"), (0, 0)),
        (("110", "90"), (0, 0)),
        (("90", "80"), (1, 0)),
        (("110", "120"), (0, 1)),
        (("110", "100"), (0, 0)),
    ],
)
def test_the_last_trade_of_a_day_without_times_counts_only_when_all_agree(
    prices: tuple[str, str], cases: tuple[int, int]
) -> None:
    midnight = datetime(2026, 11, 1, 18, 30, tzinfo=UTC)
    day = []
    for name, price in zip("ab", prices, strict=True):
        day += [trade("BUY", "1", "100", midnight, instrument=name, ordinal=0),
                trade("SELL", "1", price, midnight, instrument=name, ordinal=1)]  # fmt: skip
    assert _size_cases(*day) == cases


def test_a_gain_and_a_loss_at_the_same_moment_leave_the_case_out() -> None:
    def pair(name: str, price: str) -> list[TradeRecord]:
        return [trade("BUY", "1", "100", after(days=-7), instrument=name),
                trade("SELL", "1", price, MONDAY, instrument=name)]  # fmt: skip

    assert _size_cases(*pair("a", "90"), *pair("b", "110")) == (0, 0)
    assert _size_cases(*pair("a", "90"), *pair("b", "80")) == (1, 0)


def test_every_closed_trade_is_in_one_holding_group() -> None:
    records = []
    for n, days in enumerate((0, 1, 7, 8, 30, 31, 400)):
        name = f"ins_{n}"
        start = after(days=-500, hours=n / 10)
        records += [
            trade("BUY", "1", "100", start, instrument=name),
            trade("SELL", "1", "101", start + timedelta(days=days, minutes=5), instrument=name),
        ]
    [result] = run(*records).results
    assert [g["trades"] for g in result["holding"]] == [1, 2, 2, 2]
    assert result["trades"] == 7 == sum(g["trades"] for g in result["holding"])


def _days(count: int, *, lose: bool, reenter: bool, size: str, first: int) -> list[TradeRecord]:
    """Each week: a trade closed at a gain or a loss, then perhaps a new one 20 minutes on,
    and a day later one more order. The later trades come out even, so they add no case."""
    records = []
    for n in range(count):
        start, name = after(days=7 * n + first), f"ins_{first}_{n}"
        records += [
            trade("BUY", "1", "100", start, instrument=name),
            trade("SELL", "1", "90" if lose else "110", start + timedelta(hours=1), instrument=name),
        ]  # fmt: skip
        if reenter:
            again = start + timedelta(hours=1, minutes=20)
            records += [
                trade("BUY", "1", size, again, instrument=name + "x"),
                trade("SELL", "1", size, again + timedelta(hours=2), instrument=name + "x"),
            ]
    return records


def test_what_was_done_after_a_loss_stands_beside_what_was_done_after_a_gain() -> None:
    records = _days(12, lose=True, reenter=True, size="300", first=0)
    records += _days(12, lose=False, reenter=False, size="0", first=3)
    [result] = run(*records).results
    habits = {c["habit"]: c for c in result["comparisons"]}
    again = habits["QUICK_REENTRY"]
    assert again["after_loss"] == {"cases": 12, "value": D(1)}
    assert again["after_gain"] == {"cases": 12, "value": D(0)}
    size = habits["POSITION_SIZE"]
    # After each loss 300 was put in. After each gain the next order is the next week's 100.
    assert size["after_loss"] == {"cases": 12, "value": D(300)}
    assert size["after_gain"] == {"cases": 11, "value": D(100)}
    # A losing day is followed by a day of 2 orders, a gaining day by one of 4.
    assert habits["ORDERS_NEXT_DAY"]["after_loss"] == {"cases": 12, "value": D(2)}
    assert habits["ORDERS_NEXT_DAY"]["after_gain"] == {"cases": 11, "value": D(4)}
    assert result["opened_soon_after_loss"]["trades"] == 12


def test_a_comparison_of_few_cases_shows_no_figure() -> None:
    records = _days(9, lose=True, reenter=True, size="300", first=0)
    records += _days(12, lose=False, reenter=False, size="0", first=3)
    [result] = run(*records).results
    again = result["comparisons"][0]
    assert again["after_loss"] == {"cases": 9, "value": None}
    assert again["after_gain"] == {"cases": 12, "value": None}


def test_a_date_without_a_time_is_left_out_of_what_needs_one() -> None:
    midnight = datetime(2026, 11, 1, 18, 30, tzinfo=UTC)  # the start of 2 November in Mumbai
    records = [
        trade("BUY", "1", "100", midnight, order="1"),
        trade("SELL", "1", "90", midnight, order="2"),
        trade("BUY", "1", "100", midnight, order="3"),
        trade("SELL", "1", "120", midnight + timedelta(days=2)),
    ]
    for n, record in enumerate(records):
        record.ordinal = n
    found = run(*records)
    [result] = found.results
    assert found.left_out["orders_without_time"] == 4
    assert result["opened_soon_after_loss"] is None
    assert result["comparisons"][0]["after_loss"]["cases"] == 0
    assert result["comparisons"][1]["after_loss"]["cases"] == 0
    assert result["median_seconds_held_losses"] is None, "how long within the day is not known"
    assert result["median_seconds_held_gains"] == 2 * 86400


def test_a_period_describes_its_own_trades_with_the_cost_of_earlier_ones() -> None:
    records = (
        trade("BUY", "2", "100", MONDAY), trade("SELL", "1", "90", after(days=1)),
        trade("SELL", "1", "130", after(days=10)),
    )  # fmt: skip
    found = run(*records, start=after(days=5), end=after(days=11))
    [result] = found.results
    assert result["trades"] == 1 and result["result"] == D(30) and found.orders == 1
    assert run(*records, start=after(days=11)).results == []


_moves = st.lists(
    st.tuples(
        st.sampled_from(["BUY", "SELL"]),
        st.integers(1, 40),
        st.decimals("0.05", "999", places=2),
        st.integers(0, 900),
    ),
    min_size=1,
    max_size=25,
)


@settings(max_examples=150, deadline=None)
@given(_moves)
def test_the_parts_add_up_whatever_was_traded(moves: list[tuple[str, int, D, int]]) -> None:
    at, records = MONDAY, []
    for side, quantity, price, minutes in moves:
        at += timedelta(minutes=minutes)
        records.append(trade(side, str(quantity), str(price), at))
    found = run(*records, charges=[charge(r, "1.17") for r in records])
    bought = sum((r.quantity for r in records if r.side is models.Side.BUY), D(0))
    sold = sum((r.quantity for r in records if r.side is models.Side.SELL), D(0))
    assert found.left_out["sales_without_purchase"] > 0 or sold <= bought
    for result in found.results:
        assert result["result"] == result["result_before_charges"] - result["charges"]
        assert 0 <= result["charges"] <= D("1.17") * len(records) + D("0.01")
        assert result["gains"] + result["losses"] <= result["trades"]
        assert sum(g["trades"] for g in result["holding"]) == result["trades"]
        spread = abs(sum(g["result"] for g in result["holding"]) - result["result"])
        assert spread <= D("0.05"), "the groups are the whole, but for rounding to the paisa"
        assert sum(g["gains"] for g in result["holding"]) == result["gains"]


# -- through the API ----------------------------------------------------------------------


def _get(world: World, account: str = ACCOUNT, **params: Any) -> Any:
    return world.get(f"/v1/accounts/{account}/trade-checkup", params=params)


@pytest.mark.at("AT-21")
def test_the_checkup_of_an_imported_account(world: World) -> None:
    buy = world.imported(RELIANCE, "BUY", "10", "100")
    sell = world.imported(RELIANCE, "SELL", "10", "104")
    world.apply(buy, sell, world.imported(TCS, "BUY", "1", "3000"))
    world.charges.set(buy, "12")
    world.charges.set(sell, "13")
    found = _get(world)
    [result] = found["results"]
    assert result["basis"] == "AFTER_CHARGES"
    assert (result["result_before_charges"], result["charges"], result["result"]) == ("40.00", "25.00", "15.00")  # fmt: skip
    assert result["instruments"][0]["instrument_id"] == RELIANCE
    assert found["orders"] == 3 and found["left_out"]["open_positions"] == 1
    assert found["fee_schedules"][0]["version"] == "test@1"
    assert found["simulated"] is False and "not advice" in found["notice"]
    assert found["absences"] == []


def test_results_are_before_charges_while_cost_analysis_does_not_answer(world: World) -> None:
    world.apply(world.imported(RELIANCE, "BUY", "1", "100"), world.imported(RELIANCE, "SELL", "1", "99"))  # fmt: skip
    world.charges.down = True
    found = _get(world)
    assert found["results"][0]["basis"] == "BEFORE_CHARGES"
    assert found["absences"] == [{"field": "results.INR.charges", "reason": "NOT_YET_AVAILABLE"}]
    assert found["fee_schedules"] == []


def test_a_recorded_split_is_taken_into_account(world: World) -> None:
    world.apply(world.imported(RELIANCE, "BUY", "10", "500", at=MONDAY))
    world.apply(world.action(RELIANCE, "SPLIT", "2026-11-05", new=5))
    world.apply(world.imported(RELIANCE, "SELL", "50", "101", at=after(days=10)))
    assert _get(world)["results"][0]["result_before_charges"] == "50.00"


def test_paper_fills_are_not_part_of_it_and_an_empty_account_says_so(world: World) -> None:
    world.apply(world.fill(RELIANCE, "BUY", "1", "100"), world.fill(RELIANCE, "SELL", "1", "90"))
    found = _get(world)
    assert found["results"] == [] and found["orders"] == 0
    assert found.get("first_trade_at") is None and found["simulated"] is True
    assert world.charges.asked == []


def test_only_a_person_with_the_account_reads_it(world: World) -> None:
    path = f"/v1/accounts/{ACCOUNT}/trade-checkup"
    stranger = world.client.get(path, headers=world.user(accounts=(OTHER_ACCOUNT,)))
    assert stranger.status_code == 404
    for name in ("risk", "tca", "research"):
        assert world.client.get(path, headers=world.service_caller(name)).status_code == 403
    backwards = world.client.get(
        path, headers=world.user(),
        params={"from": "2026-02-01T00:00:00Z", "to": "2026-01-01T00:00:00Z"},
    )  # fmt: skip
    assert backwards.status_code == 422


async def test_charges_are_read_page_by_page_and_never_in_part() -> None:
    pages = {None: "two", "two": None}
    broken = False

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer x"
        cursor = request.url.params.get("cursor")
        if broken and cursor:
            return httpx.Response(503)
        record = trade("BUY", "1", "1", MONDAY)
        page = models.TcaReportPage(items=[charge(record, "1")], next_cursor=pages[cursor])
        return httpx.Response(200, json=page.to_wire())

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://tca")
    charges = CostAnalysisCharges(client)
    found = await charges.of_account("acc", authorization="Bearer x")
    assert found is not None and len(found) == 2
    broken = True
    assert await charges.of_account("acc", authorization="Bearer x") is None
