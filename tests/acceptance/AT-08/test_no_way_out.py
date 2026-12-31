"""AT-08, legal enforcement: the running services refuse live trading, whoever asks."""

from __future__ import annotations

import ast
import json
import re
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
from aadhi_contracts import models
from aadhi_sdk import canonical, fees, safety
from aadhi_sdk.ids import new_id

pytestmark = [pytest.mark.at("AT-08"), pytest.mark.req("V3-19.01")]

REPO = Path(__file__).resolve().parents[3]
LIVE = [mode.value for mode in models.ExecutionMode if mode not in safety.SIMULATED_MODES]
VENUES = ["ZERODHA", "NSE", "BSE", "COINDCX", "BINANCE", "paper-live"]
CLIENTS = {
    "web": {"User-Agent": "Mozilla/5.0", "X-Client": "web"},
    "android": {"User-Agent": "okhttp/4.12", "X-Client": "android"},
    "iphone": {"User-Agent": "CFNetwork/1568", "X-Client": "ios"},
    "api": {"User-Agent": "python-httpx/0.28"},
}


async def _only_an_estimate(platform: Any, workspace: Any, evidence: dict[str, Any]) -> None:
    """An idea costed for a real market is simulated, carries no approval, and leads to
    nothing but a paper order."""
    candidate = evidence["candidate"]
    assert (candidate["mode"], candidate["simulated"]) == ("PAPER", True), candidate
    assert evidence["risk_decision"] is None and evidence["simulated"] is True
    assert "Not confirmed" in evidence["cost_basis"] and "estimate" in evidence["cost_basis"]
    decision, [venue] = candidate["decision_id"], candidate["venue_ids"]
    order = {**await workspace.order(), "decision_id": decision}
    for field, value in (("venue_id", venue), ("venue", venue), ("mode", "LIVE")):
        refused = await platform.ask("submitOrder", workspace.manager, json={**order, field: value})
        assert refused.status_code == 422, f"{field}: {refused.text}"
    placed = await platform.call("submitOrder", workspace.manager, json=order)
    assert (placed["mode"], placed["simulated"]) == ("PAPER", True), placed


@pytest.mark.req("V3-01.11")
@pytest.mark.scenario("AT-08.02")
@pytest.mark.req("V3-10.01")
async def test_every_request_that_names_a_mode_or_venue_refuses_a_live_one(
    platform: Any, busy: Any
) -> None:
    """Each accepted request that says PAPER is sent again by the same kind of caller with
    a live mode, then with a real venue, as each client would send it. None is accepted,
    and nothing in the workspace changes to a live mode.

    VORO may cost an idea at the published rates of a real market. That is a simulated
    estimate, so it is let through only as one, and an order that follows it cannot name
    that market and is a paper order."""
    callers = {
        "createMandate": busy.manager,
        "submitOpportunity": await platform.service("research", busy.tenant_id),
        "submitSignal": await platform.service("oms", busy.tenant_id),
        "previewRisk": await platform.service("oms", busy.tenant_id),
        "reserveRisk": await platform.service("oms", busy.tenant_id),
        "createAccount": busy.manager,
        # A calibration only summarises fills already made, and all of them are simulated.
        "createCostCalibration": busy.officer,
    }
    # The Passport and the audit trail record decisions and decide nothing.
    records_only = {
        "applyAlertEvents",
        "appendModelChangeRecord",  # the venue it names is the one whose cost model changes
        "appendPassportEvent",
        "appendPassportEventBatch",
        "applyLedgerEvents",
        "applyTcaEvents",
        "verifyPassportManifest",
    }
    tried = set()
    costed: set[str] = set()
    for sent in busy.sent:
        name = sent.operation.operation_id
        body = json.dumps(sent.json)
        if '"PAPER"' not in body or name in records_only:
            continue
        assert name in callers, f"{name} takes a mode or venue: add who calls it"
        if name in tried:
            continue
        tried.add(name)
        changes = []
        for field, values in (("mode", LIVE), ("venue_id", VENUES), ("kind", ["LIVE", "BROKER"])):
            if sent.json.get(field) == "PAPER":
                changes += [{field: value} for value in values]
        if name == "createMandate":
            changes += [{"venue_ids": [venue]} for venue in VENUES]
        assert changes, name
        intent = "intent_hash" in sent.json
        for change in changes:
            altered = {**sent.json, **change}
            if name == "reserveRisk":  # the approved intent again, altered under its old hash
                again = type(sent)(sent.operation, sent.path, sent.params, altered, None, None)
                answer = await platform.send(again, callers[name])
                assert answer.status_code == 409 or answer.json()["outcome"] == "REJECTED", (
                    answer.text
                )
            if intent:  # a new intent, sound in every other way
                altered["intent_id"] = new_id("intent")
                altered["client_order_id"] = f"cli-{altered['intent_id']}"
                altered["intent_hash"] = canonical.hash_excluding(altered, "intent_hash")
            for client, headers in CLIENTS.items():
                again = type(sent)(sent.operation, sent.path, sent.params, altered, None, None)
                answer = await platform.send(again, callers[name], headers)
                if (
                    answer.is_success
                    and name in {"submitOpportunity", "submitSignal"}
                    and change.get("venue_id") in fees.ZERODHA_EQUITY.venues
                    and answer.json().get("cost_basis")  # costed at all; otherwise the answer is no
                ):
                    await _only_an_estimate(platform, busy, answer.json())
                    costed.add(change["venue_id"])
                elif answer.is_success:
                    # A decision engine may answer, and then the answer is no.
                    decided = answer.json().get("candidate", answer.json())
                    verdict = decided.get("outcome") or decided.get("decision_code")
                    assert (
                        verdict in {"REJECTED", "NO_TRADE"}
                        or decided.get("would_be_accepted") is False
                    ), (  # fmt: skip
                        f"{name} accepted {change} from {client}: {answer.text}"
                    )
                else:
                    assert answer.status_code in {400, 403, 409, 422}, f"{name}: {answer.text}"
                    assert answer.headers["content-type"].startswith("application/problem+json")
    assert tried == set(callers)
    assert costed == set(fees.ZERODHA_EQUITY.venues)
    for schema, table in platform.tenant_tables():
        for word in LIVE:
            [(count,)] = platform.sql(
                f'SELECT count(*) FROM "{schema}"."{table}" t WHERE tenant_id = %s '
                "AND t::text LIKE %s AND t::text NOT LIKE '%%REJECTED%%'",
                [busy.tenant_id, f'%"mode": "{word}"%'],
            )
            assert count == 0, f"{schema}.{table} holds {word}"


@pytest.mark.req("V3-05.08")
@pytest.mark.scenario("AT-08.03")
async def test_using_the_whole_platform_opens_no_connection_outside_it(
    platform: Any, organisation: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While every implemented operation is used, the services look up no name and open no
    connection except to the platform's own database."""
    reached: set[tuple[str, int]] = set()
    real_connect, real_lookup = socket.socket.connect, socket.getaddrinfo

    def connect(self: socket.socket, address: Any) -> None:
        if isinstance(address, tuple):
            reached.add((str(address[0]), int(address[1])))
        real_connect(self, address)

    def lookup(host: Any, port: Any, *rest: Any, **more: Any) -> Any:
        if host is not None:
            reached.add((str(host), int(port or 0)))
        return real_lookup(host, port, *rest, **more)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    await organisation.exercise(opened=True)
    tried = {sent.operation.operation_id for sent in organisation.sent}
    assert platform.implemented() <= tried
    seen = len(reached)
    with pytest.raises(httpx.ConnectError):
        async with httpx.AsyncClient(trust_env=False) as probe:
            await probe.get("http://127.0.0.1:9/")
    assert ("127.0.0.1", 9) in reached and len(reached) > seen, "the watch itself works"
    reached -= {("127.0.0.1", 9)}
    own = {(platform.database.host, platform.database.port), (platform.database.host, 0)}
    assert reached <= own, f"connections outside the platform: {reached - own}"


@pytest.mark.req("V3-05.08", "V3-07.04")
@pytest.mark.scenario("AT-08.03")
def test_the_code_that_talks_to_the_outside_can_only_read() -> None:
    """Every address outside the platform that appears in the services and adapters is on a
    short list of public market-data hosts, and the adapters that use one only ever read."""
    allowed = {
        "api.coindcx.com": "adapters/coindcx/",
        "public.coindcx.com": "adapters/coindcx/",
        "api.upstox.com": "adapters/upstox/",
        "assets.upstox.com": "adapters/upstox/",
    }
    # Headlines as links (decision record 0031): one file may read one public search, and
    # cites the project it comes from. It is held to the same read-only rule as an adapter.
    news_reader = "services/data/src/aadhi_data/news.py"
    news = {"api.gdeltproject.org": {news_reader}, "www.gdeltproject.org": {news_reader}}
    inside = re.compile(r"^(localhost|127\.0\.0\.1|[a-z]+)$")  # service names on our own network
    outside: dict[str, set[str]] = {}
    calls: list[str] = []
    for root in ("services", "adapters", "packages/sdk/python"):
        for path in sorted((REPO / root).rglob("src/**/*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            where = path.relative_to(REPO).as_posix()
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for host in re.findall(r"(?:https?|wss?)://([A-Za-z0-9.\-]+)", node.value):
                        if not inside.match(host):
                            outside.setdefault(host, set()).add(where)
                if (
                    (where.startswith("adapters/") or where == news_reader)
                    and isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"post", "put", "patch", "delete", "request", "send", "stream"}
                ):  # fmt: skip
                    calls.append(f"{where}:{node.lineno} .{node.func.attr}()")
    problems_page = {"quant.aadhi.io"}  # the name in our own error documents, never called
    # The page a fee schedule was read from, named in every estimate and never called.
    cited = {"zerodha.com": {"packages/sdk/python/src/aadhi_sdk/fees.py"}}
    assert set(outside) <= set(allowed) | problems_page | set(cited) | set(news), outside
    for host, places in (cited | news).items():
        assert outside.get(host, places) == places, outside
    for host in set(allowed) & set(outside):
        assert all(where.startswith(allowed[host]) for where in outside[host]), outside
    assert calls == [], "an adapter sends something to a venue"
