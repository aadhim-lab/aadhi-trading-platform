"""AT-08, operating model: no custody, honest connectors, and Paper unless approved."""

from __future__ import annotations

import inspect
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from aadhi_adapter_coindcx.feed import CoinDCXFeed
from aadhi_adapter_paper.venue import PaperVenue
from aadhi_adapter_upstox import UpstoxReader
from aadhi_adapter_zerodha.tradebook import ZerodhaTradebookParser
from aadhi_contracts import models, operations
from aadhi_data.instruments import load_seed
from aadhi_data.synthetic import SyntheticFeed
from aadhi_risk.testing import make_intent
from aadhi_sdk.adapters import CapabilityManifest
from aadhi_sdk.errors import ApiError
from aadhi_sdk.ids import new_id

pytestmark = pytest.mark.at("AT-08")

REPO = Path(__file__).resolve().parents[3]
MOVES_FUNDS = re.compile(
    r"withdraw|deposit(?!ory)|payout|beneficiary|custod|wallet|seed_phrase", re.I
)
VENUE_KEY = re.compile(r"api_?key|api_?secret|private_?key|broker_?(token|password)", re.I)


def contract_fields() -> dict[str, set[str]]:
    """Every property name in the contract, with the schemas that have it."""
    found: dict[str, set[str]] = {}

    def walk(node: Any, where: str) -> None:
        if isinstance(node, dict):
            for name in node.get("properties") or {}:
                found.setdefault(name, set()).add(where)
            for child in node.values():
                walk(child, where)
        elif isinstance(node, list):
            for child in node:
                walk(child, where)

    for path in sorted((REPO / "packages/contracts/openapi").glob("*.yaml")):
        walk(yaml.safe_load(path.read_text(encoding="utf-8")), path.name)
    return found


@pytest.mark.scenario("AT-08.06")
@pytest.mark.req("V3-00.01")
async def test_nothing_can_hold_or_move_a_customers_funds(platform: Any, organisation: Any) -> None:
    """No operation or field of the contract takes in, sends out or stores funds, or takes
    a broker or exchange key. An account can only be simulated or imported history, and a
    key sent along with one is refused and kept nowhere."""
    for operation in operations.OPERATIONS:
        assert not MOVES_FUNDS.search(f"{operation.operation_id} {operation.path}"), operation
    fields = contract_fields()
    assert len(fields) > 300, "the whole contract was read"
    assert [n for n in fields if MOVES_FUNDS.search(n) or VENUE_KEY.search(n)] == []
    assert {kind.value for kind in models.AccountKind} == {"PAPER", "IMPORTED"}

    planted = f"planted{new_id('user')}"
    account = {"name": "Mine", "kind": "IMPORTED", "base_currency": "INR", "broker": "zerodha"}
    for extra in ("api_key", "api_secret", "withdrawal_address"):
        refused = await platform.ask(
            "createAccount", organisation.manager, json={**account, extra: planted}
        )
        assert refused.status_code == 422, f"{extra}: {refused.text}"
    for kind in ("LIVE", "BROKER", "CUSTODY"):
        refused = await platform.ask(
            "createAccount", organisation.manager, json={**account, "kind": kind}
        )
        assert refused.status_code == 422, refused.text
    for schema, table in platform.tenant_tables():
        [(count,)] = platform.sql(
            f'SELECT count(*) FROM "{schema}"."{table}" t WHERE t::text LIKE %s', [f"%{planted}%"]
        )
        assert count == 0, f"{schema}.{table} kept what was refused"


async def no_quotes(tenant_id: str, instrument_id: str) -> None:
    return None


def adapters() -> dict[str, Any]:
    return {
        "paper": PaperVenue(no_quotes),
        "coindcx": CoinDCXFeed([], client=httpx.AsyncClient(transport=httpx.MockTransport(offline))),
        "upstox": UpstoxReader("a-stand-in-for-the-owners-token", client=httpx.AsyncClient(transport=httpx.MockTransport(offline))),
        "zerodha": ZerodhaTradebookParser(
            models.ImportSource.ZERODHA_TRADEBOOK_CSV, lambda *_, **__: None
        ),
        "synthetic": SyntheticFeed(load_seed()),
    }  # fmt: skip


def offline(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"called {request.url}")


@pytest.mark.scenario("AT-08.07")
@pytest.mark.req("V3-14.07", "V3-14.08", "V3-02.01")
def test_every_connector_says_what_it_is_and_none_claims_certification() -> None:
    """Each adapter in the repository publishes a manifest. Only the simulated venue can
    take an order, and it says it is simulated. None claims to be certified, because no
    provider has certified any."""
    built = adapters()
    folders = {p.name for p in (REPO / "adapters").iterdir() if (p / "src").is_dir()}
    assert folders <= set(built), "a new adapter is added to this test"
    executing = set()
    for name, adapter in built.items():
        manifest = adapter.manifest
        assert isinstance(manifest, CapabilityManifest) and manifest.adapter == name
        assert manifest.version and manifest.venue and manifest.asset_classes and manifest.notes
        assert manifest.certification_expires_at is None, f"{name} claims a certification"
        assert not re.search(r"certified|approved|official", manifest.notes, re.I), name
        methods = {m for m, _ in inspect.getmembers(adapter, callable) if not m.startswith("_")}
        if methods & {"submit", "cancel", "replace"}:
            executing.add(name)
        else:
            assert manifest.order_types == frozenset() and manifest.kind != "EXECUTION_SIMULATED"
    assert executing == {"paper"}
    assert built["paper"].manifest.simulated is True
    assert built["paper"].manifest.kind == "EXECUTION_SIMULATED"


@pytest.mark.scenario("AT-08.07")
@pytest.mark.req("V3-14.08", "V3-10.01", "V3-02.01")
async def test_what_a_connector_does_not_support_is_refused_the_same_way_each_time() -> None:
    """A file format, an instrument, a mode or a change the adapter does not support gives
    the same refusal every time, without a call to anyone."""
    venue = PaperVenue(no_quotes)
    other = next(s for s in models.ImportSource if "ZERODHA" not in s.value)
    live = models.Order.model_construct(mode=models.ExecutionMode.AUTONOMOUS)
    intent = make_intent(
        tenant_id=new_id("tenant"), account_id=new_id("account"),
        instrument_id=new_id("instrument"), now=datetime.now(UTC),
    )  # fmt: skip
    unknown = models.Order.model_construct(
        order_id=new_id("order"), account_id=intent.account_id, intent=intent,
        mode=models.ExecutionMode.PAPER,
    )  # fmt: skip
    for _ in range(3):
        with pytest.raises(ValueError, match="not a Zerodha tradebook format"):
            ZerodhaTradebookParser(other, lambda *_, **__: None)
        with pytest.raises(ApiError) as refused:
            await venue.submit(live)
        assert refused.value.code is models.ErrorCode.LIVE_TRADING_DISABLED
        with pytest.raises((LookupError, ValueError)):
            await venue.cancel(unknown)
        assert await venue.query(unknown.account_id, intent.client_order_id) is None


@pytest.mark.scenario("AT-08.08")
@pytest.mark.req("V3-01.10", "V3-01.11")
async def test_paper_is_the_most_anyone_gets_whatever_their_role(
    platform: Any, organisation: Any
) -> None:
    """Every role a workspace can hold signs in. Nobody's ceiling is above Paper, people who do not
    trade stay at Research, live trading is shown as disabled with the reason, and an
    account opened without naming a mode is a simulated Paper account."""
    grantable = [
        r for r in models.Role
        if r not in {models.Role.RETAIL_TRADER, models.Role.PLATFORM_SUPPORT,
                     models.Role.STRATEGY_PUBLISHER, models.Role.TENANT_ADMIN}
    ]  # fmt: skip
    people = {models.Role.TENANT_ADMIN: organisation.admin}
    people |= {role: await platform.member(organisation.admin, role) for role in grantable}
    people[models.Role.RETAIL_TRADER] = await platform.workspace("INDIVIDUAL")
    ceilings = set()
    for role, person in people.items():
        me = await platform.call("getMe", person)
        ceilings.add(me["mode_ceiling"])
        assert me["mode_ceiling"] in {"RESEARCH", "PAPER"} and me["live_trading_enabled"] is False
        surfaces = {s["surface"]: s for s in me["surfaces"]}
        assert surfaces["live_trading"]["enabled"] is False, role
        assert surfaces["live_trading"]["reason_code"] == "LIVE_TRADING_DISABLED"
    assert ceilings == {"RESEARCH", "PAPER"}
    account = await platform.call(
        "getAccount", organisation.manager, account_id=organisation.account
    )
    assert (account["mode"], account["simulated"]) == ("PAPER", True)


@pytest.mark.scenario("AT-08.09")
@pytest.mark.req("V3-26.06", "V3-02.01")
async def test_the_whole_catalogue_is_listed_and_nothing_is_offered_as_live(
    platform: Any, organisation: Any
) -> None:
    """All ten kinds of market of the specification are in the table a person reads. Three
    are simulated. Each refusal has a reason and says what must be approved first, no row
    says that a lawyer confirmed it, no real-money mode is allowed for any of them, and the
    instruments on offer are only of the kinds that are simulated."""
    who = organisation.manager
    table = await platform.call("getEligibility", who)
    rows = table["items"]
    assert {r["asset_class"] for r in rows} == {
        "EQUITY", "ETF", "FUTURE", "OPTION", "COMMODITY", "FOREX", "CRYPTO_SPOT",
        "CRYPTO_DERIVATIVE", "BOND", "FUND",
    }  # fmt: skip
    simulated = {"PAPER", "SHADOW"}
    for row in rows:
        assert row["explanation"] and row["needs"] and row["legal_review"] == "UNCONFIRMED", row
        assert row["allowed"] == (row.get("reason_code") is None), row
        if row["mode"] not in simulated:
            assert not row["allowed"] and row["reason_code"] == "LIVE_TRADING_DISABLED", row
    offered = {r["asset_class"] for r in rows if r["allowed"]}
    assert offered == {"EQUITY", "ETF", "CRYPTO_SPOT", "FUTURE", "OPTION"}
    listed = await platform.call("listInstruments", who, params={"limit": "200"})
    assert {i["asset_class"] for i in listed["items"]} <= offered


@pytest.mark.scenario("AT-08.09")
@pytest.mark.req("V3-02.01")
async def test_an_order_is_answered_as_the_published_table_says(
    platform: Any, organisation: Any
) -> None:
    """The table is what the server does. One instrument is given each kind of market of the
    table in turn, with everything else about the order right. A row that is allowed fills;
    every other row is refused by the risk service for that row's own reason, and leaves no
    order at the venue."""
    p, w = platform, organisation
    table = (await p.call("getEligibility", w.manager))["items"]
    rows = [r for r in table if r["mode"] == "PAPER"]
    assert len(rows) == 20, "ten kinds of market, at generated and at real prices"
    # What people import themselves has real prices and is the one real source open to them.
    listed = p.apps["data"].state.market.master._by_id
    usual = listed[w.instrument]
    source = {
        "GENERATED": models.DataSource.SYNTHETIC,
        "REAL": models.DataSource.USER_HISTORY,
    }
    answered = {True: 0, False: 0}
    ends = {
        "contract_multiplier": Decimal(1), "underlying_instrument_id": w.instrument,
        "expiry": p.market_clock() + timedelta(days=20),
    }  # fmt: skip
    terms: dict[str, dict[str, Any]] = {
        "FUTURE": ends,
        "OPTION": ends | {"option_type": models.OptionType.CALL, "strike": Decimal(100)},
    }
    for row in rows:
        # What an account has as a share is not a contract next: each of those has its own.
        account = await w.another_account() if row["asset_class"] in terms else w.account
        listed[w.instrument] = usual.model_copy(
            update={
                "asset_class": models.AssetClass(row["asset_class"]),
                "data_source": source[row["prices"]],
                **terms.get(row["asset_class"], {}),
            }
        )
        try:
            order = await p.call("submitOrder", w.manager, json=await w.order(account_id=account))
        finally:
            listed[w.instrument] = usual
        where = f"{row['asset_class']} {row['prices']}"
        [(decision,)] = p.sql(
            "SELECT decision FROM risk.risk_decisions WHERE intent_id = %s",
            [order["intent"]["intent_id"]],
        )
        [check] = [c for c in decision["checks"] if c["check"] == "market_eligible"]
        assert check["observed"] == where and check["passed"] is row["allowed"], check
        assert check.get("limit") == row.get("reason_code"), check
        assert order["simulated"] is True
        if row["allowed"]:
            assert order["state"] == "FILLED", (where, order["reason_codes"])
        else:
            assert order["state"] == "RISK_REJECTED" and order["venue_order_id"] is None, where
            assert "INELIGIBLE" in order["reason_codes"], (where, order["reason_codes"])
            assert Decimal(order["filled_quantity"]) == 0, where
        answered[row["allowed"]] += 1
    assert answered == {True: 6, False: 14}
