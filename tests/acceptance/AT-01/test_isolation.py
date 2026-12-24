"""AT-01, isolation: tenants, roles and accounts, over every operation the services serve.

``busy`` is an organisation that has just performed every implemented operation. The tests
send those same requests again as somebody who should not be able to, so a refusal is a
refusal of the person and never of a malformed request. Before that they check that the
list is complete: an operation added to a service without being added to
``Workspace.exercise`` fails here instead of going untested.
"""

from __future__ import annotations

import itertools
import json
from typing import Any

import psycopg
import pytest
from aadhi_contracts import models
from aadhi_sdk.ids import new_id
from psycopg import sql

pytestmark = [pytest.mark.at("AT-01"), pytest.mark.req("V3-03.10")]

R = models.Role
DENIED = {403, 404}

# These store something in the caller's own workspace under an ID the caller typed. An ID of
# another workspace is then only a name that matches nothing: the victim's data is compared
# before and after to prove it.
KEEPS_OWN_COPY = {
    "updateRiskPolicy", "createMandate", "createHalt", "recordAuditEvent", "submitOpportunity",
    "applyLedgerEvents", "applyTcaEvents", "applyAlertEvents", "applyCostObservations",
    "appendPassportEvent",  # only once the event is rewritten to name the attacker's tenant
}  # fmt: skip
CARRIES_TENANT = {
    "applyAlertEvents",
    "applyLedgerEvents",
    "applyTcaEvents",
    "applyCostObservations",
    "appendPassportEvent",
    "reserveRisk",
    "previewRisk",
}
RISK_ANSWERS = {"previewRisk", "reserveRisk"}
EMPTY_FOR_SERVICES = {
    "getPortfolio", "listPositions", "listLedgerEntries", "listOrderTca", "getTcaSummary",
    "listOrderReconciliations",
}  # fmt: skip
# Checks a document the caller already holds against public keys. It reads no stored data.
STATELESS = {"verifyPassportManifest"}


def replayable(busy: Any) -> list[Any]:
    """The recorded requests that a token authorises. Signing in needs none, and a step-up
    code works once, for one person, whoever sends it again."""
    return [
        sent for sent in busy.sent
        if not sent.operation.public and sent.operation.operation_id != "stepUp"
    ]  # fmt: skip


def check_complete(platform: Any, busy: Any) -> None:
    tried = {sent.operation.operation_id for sent in busy.sent}
    missing = sorted(platform.implemented() - tried)
    assert not missing, (
        f"add these operations to Workspace.exercise in tests/acceptance/_platform.py: {missing}"
    )


@pytest.mark.req("V3-13.01")
@pytest.mark.scenario("AT-01.03")
async def test_a_role_without_the_permission_is_refused(platform: Any, busy: Any) -> None:
    """Every implemented operation refuses, with a structured error, a colleague whose role
    does not include it. What every signed-in person may do is listed by name, so a new
    operation that nobody restricted fails this test."""
    check_complete(platform, busy)
    # About oneself, or about nothing anyone in the workspace may not know. Lists are
    # filtered to what the person may see: here they must come back without the accounts.
    everyone = {
        "getMe", "getTenant", "getEligibility", "createStreamTicket", "listSessions", "changePassword",
        "listAccounts", "listConnectors", "listInstruments", "getInstrument", "getQuotes", "getCandles", "getCandleSeries", "listNews",
        "registerInstruments", "listReports",
        # Watchlists and price alerts belong to the person. Someone else's answers 404.
        "listWatchlists", "createWatchlist", "listPriceAlerts", "createPriceAlert",
        # Corporate actions recorded from a statement belong to the workspace.
        "listCorporateActions", "recordCorporateAction",
        "listOpportunities", "listMandates",
        "listRiskEvents", "listHalts", "listAlerts", "listPriceNotices", "listOrders", "verifyPassportManifest",
        # Strategies and backtests belong to the whole workspace, not to an account.
        "listStrategyTemplates", "listCostModels", "previewStrategy", "listStrategies",
        "getStrategy", "getStrategyVersion", "listBacktests", "getBacktest",
        "getBacktestEquityCurve", "getBacktestTrades",
        "listEvaluations", "getEvaluation",
        # Which assistants exist and whether an outside model is on: no record of anyone's.
        "listAssistantAgents",
        # Bots are listed for the accounts the person may see.
        "listBots",
    }  # fmt: skip
    researcher = await platform.member(busy.admin, R.RESEARCHER)
    trader = await platform.member(busy.admin, R.TRADER_OPERATOR)
    officer = await platform.member(busy.admin, R.RISK_OFFICER)
    # Who lacks it: a researcher, except where the operation is refused to someone else.
    lacks = {
        "createAccount": trader, "updateRiskPolicy": trader, "createMandate": officer,
        "createStrategy": officer, "createStrategyVersion": officer,
        "createBacktest": officer,
        "createEvaluation": officer,
        # Cost calibrations are for research, risk, compliance and the administrator.
        "listCostCalibrations": trader, "createCostCalibration": trader,
    }  # fmt: skip
    allowed = set()
    for sent in replayable(busy):
        name = sent.operation.operation_id
        who = lacks.get(name, researcher)
        await platform.step_up(who)
        answer = await platform.send(sent.with_ids(busy.twins), who)
        if answer.is_success:
            allowed.add(name)
            continue
        assert answer.status_code in DENIED, f"{name}: {answer.status_code} {answer.text}"
        assert answer.headers["content-type"].startswith("application/problem+json"), name
        problem = models.Problem.model_validate(answer.json())
        assert problem.status == answer.status_code and problem.trace_id, name
        assert problem.code.value in {"FORBIDDEN", "NOT_FOUND"}, name
    assert allowed <= everyone, f"open to a role that should not have it: {allowed - everyone}"


@pytest.mark.scenario("AT-01.04")
async def test_no_operation_reaches_another_tenants_data(platform: Any, busy: Any) -> None:
    """The administrator, risk officer and portfolio manager of another organisation, and
    every platform service acting for it, repeat each request of this organisation. None
    gets a row, an ID or a change."""
    check_complete(platform, busy)
    outsider = await type(busy).create(platform)
    people = [outsider.admin, outsider.officer, outsider.manager]
    services = [
        await platform.service(name, outsider.tenant_id) for name in platform.service_secrets
    ]
    before = platform.everything_of(busy.tenant_id)
    assert sum(count for count, _ in before.values()) > 100
    for person in people:
        await platform.step_up(person)

    def leaves_ids(sent: Any) -> bool:
        return sent.operation.operation_id in KEEPS_OWN_COPY | RISK_ANSWERS

    # Last, the ones that leave the typed IDs in the attacker's own workspace, so that every
    # list was read before those could explain an ID in it.
    for sent in sorted(replayable(busy), key=leaves_ids):
        name = sent.operation.operation_id
        attack = sent.with_ids(busy.twins)
        # A request that names the tenant is tried as it is, and naming the attacker's own.
        renamed = attack.with_ids({busy.tenant_id: outsider.tenant_id})
        for tried in [attack] if renamed == attack else [attack, renamed]:
            typed = {i for i in busy.ids if tried.mentions({i})}
            for who in [*people, *services]:
                answer = await platform.send(tried, who)
                assert answer.status_code != 401, f"{name}: the attacker is not signed in"
                assert answer.status_code < 500, f"{name}: {answer.text}"
                leaked = {i for i in busy.ids - typed if i in answer.text}
                assert not leaked, f"{name} shows {leaked}"
                if name in CARRIES_TENANT and busy.tenant_id in typed:
                    assert answer.status_code == 403, answer.text
                if not typed or not answer.is_success or name in KEEPS_OWN_COPY | STATELESS:
                    continue
                if name in RISK_ANSWERS:
                    # Risk answers in the attacker's own workspace, and the answer is no.
                    outcome = answer.json()
                    assert outcome.get("outcome", "REJECTED") == "REJECTED", outcome
                    assert not outcome.get("would_be_accepted", False), outcome
                    continue
                # A service may ask about any account of its tenant. For this one it gets
                # exactly what it gets for an account that exists nowhere: nothing.
                assert who in services and name in EMPTY_FOR_SERVICES, f"{name}: {answer.text}"
                nowhere = {busy.account: new_id("account"), busy.imported: new_id("account")}
                blank = (await platform.send(tried.with_ids(nowhere), who)).json()
                shown = answer.text
                for real, unknown in nowhere.items():
                    shown = shown.replace(real, unknown)
                same = json.loads(shown)
                for document in (blank, same):
                    for moment in ("as_of", "from", "to"):
                        document.pop(moment, None)
                assert same == blank, name
    assert platform.everything_of(busy.tenant_id) == before


@pytest.mark.scenario("AT-01.05")
async def test_a_tenant_named_in_a_request_changes_nothing(platform: Any, busy: Any) -> None:
    """Somebody of another organisation names this tenant in the query, a header, the body
    and the path. The answer is refused, or is about their own tenant as if they had not."""
    check_complete(platform, busy)
    outsider = await (await type(busy).create(platform)).open_accounts()
    before = platform.everything_of(busy.tenant_id)
    claims = dict.fromkeys(("tenant_id", "tenantId", "tenant"), busy.tenant_id)
    headers = dict.fromkeys(("X-Tenant-Id", "X-Tenant", "Tenant-Id", "X-Aadhi-Tenant"), busy.tenant_id)  # fmt: skip
    honest_ones = 0
    for sent in replayable(busy):
        operation = sent.operation
        if operation.internal or operation.operation_id == "changePassword":
            continue  # services are tried below; a password change would end the session
        who = outsider.manager if sent.mentions(busy.account_ids) else outsider.admin
        own = sent.with_ids({busy.account: outsider.account, busy.imported: outsider.imported})
        await platform.step_up(who)
        query = {**(own.params or {}), **claims}
        body = {**own.json, **claims} if isinstance(own.json, dict) else own.json
        named = type(own)(
            operation,
            own.path,
            query,
            body,
            {**own.data, **claims} if own.data else None,
            own.file,
            own.headers,
        )
        answer = await platform.send(named, who, headers)
        assert answer.status_code not in {401, 500}, f"{operation.operation_id}: {answer.text}"
        shown = {i for i in busy.ids if i in answer.text and not named.mentions({i})}
        assert not shown, f"{operation.operation_id} shows {shown}"
        honest_ones += answer.is_success
    assert honest_ones >= 15, "most of these requests are fine apart from the claim"
    me = await platform.ask("getTenant", outsider.admin, params=claims, headers=headers)
    assert me.json()["tenant_id"] == outsider.tenant_id

    in_path = await platform.http["control"].get(
        f"/v1/tenants/{busy.tenant_id}", headers=outsider.admin.headers
    )
    assert in_path.status_code == 404

    # The two internal messages that do carry a tenant must match the caller's token.
    oms = await platform.service("oms", outsider.tenant_id)
    foreign = await platform.ask("reserveRisk", oms, json=await busy.intent())
    assert foreign.status_code == 403
    control = await platform.service("control", outsider.tenant_id)
    theirs = next(
        b for _, b in platform.deliveries["ledger"] if b["events"][0]["tenant_id"] == busy.tenant_id
    )
    assert (await platform.ask("applyLedgerEvents", control, json=theirs)).status_code == 403
    assert platform.everything_of(busy.tenant_id) == before


@pytest.mark.scenario("AT-01.06")
async def test_a_colleague_without_the_account_is_refused_in_every_service(
    platform: Any, busy: Any
) -> None:
    """A portfolio manager of the same organisation, with an account of their own, repeats
    every request that names the other manager's accounts or anything belonging to them.
    Each is refused, and no list shows them."""
    check_complete(platform, busy)
    other = await platform.call(
        "createAccount", busy.manager,
        json={"name": "Someone else's", "kind": "PAPER", "base_currency": "INR"},
    )  # fmt: skip
    colleague = await platform.member(
        busy.admin, R.PORTFOLIO_MANAGER, accounts=(other["account_id"],)
    )
    assert (
        await platform.ask("getAccount", colleague, account_id=other["account_id"])
    ).is_success, "the colleague's own account works"
    await platform.step_up(colleague)
    before = platform.everything_of(busy.tenant_id, about=busy.account_ids)
    refused_by = set()
    for sent in replayable(busy):
        name = sent.operation.operation_id
        tried = sent.with_ids(busy.twins)
        answer = await platform.send(tried, colleague)
        assert answer.status_code not in {401, 500}, f"{name}: {answer.text}"
        if name in STATELESS:
            continue
        if tried.mentions(busy.account_ids):
            assert answer.status_code in DENIED, f"{name}: {answer.status_code} {answer.text}"
            refused_by.add(sent.operation.owner)
        else:
            shown = {i for i in busy.account_ids if i in answer.text}
            assert not shown, f"{name} shows {shown}"
    assert refused_by == set(platform.apps) - {"data"}, "the data service has no accounts"
    after = platform.everything_of(busy.tenant_id, about=busy.account_ids)
    # To learn whose decision it is, the replay service has the Passport export it to the
    # replay service itself. The colleague was refused and cannot read that copy either.
    changed = {table for table in after if after[table] != before[table]}
    assert changed <= {"passport.exports", "passport.export_files"}, changed
    by_people = "SELECT count(*) FROM passport.exports WHERE tenant_id = %s AND created_by = %s"
    assert platform.sql(by_people, [busy.tenant_id, colleague.user_id]) == [(0,)]


@pytest.mark.req("V3-06.25")
@pytest.mark.scenario("AT-01.07")
async def test_events_stay_with_their_tenant(platform: Any, busy: Any) -> None:
    """Two organisations are busy at once. Every stored event names the tenant that caused
    it; every delivery carries a token for exactly that tenant; and a delivery that mixes
    or swaps tenants is refused whole."""
    second = await (await type(busy).create(platform)).exercise()
    tenants = {busy.tenant_id, second.tenant_id}

    rows = 0
    for schema, table in platform.tenant_tables():
        if table != "outbox":
            continue
        for tenant, envelope in platform.sql(
            f"SELECT tenant_id, envelope::jsonb FROM {schema}.outbox WHERE tenant_id = ANY(%s)",
            [list(tenants)],
        ):
            rows += 1
            assert envelope["tenant_id"] == tenant, envelope["event_type"]
            [stranger] = tenants - {tenant}
            others = second if stranger == second.tenant_id else busy
            assert not {i for i in others.ids if i in str(envelope)}, envelope["event_type"]
    assert rows > 40

    verifier = platform.apps["ledger"].state.token_verifier
    delivered = set()
    for token, body in itertools.chain(*platform.deliveries.values()):
        claims = await verifier.verify(token)
        assert {event["tenant_id"] for event in body["events"]} == {claims.tenant_id}
        delivered.add(claims.tenant_id)
    assert delivered >= tenants

    one, two = (
        next(
            b["events"][0]
            for _, b in platform.deliveries["ledger"]
            if b["events"][0]["tenant_id"] == t
        )
        for t in (busy.tenant_id, second.tenant_id)
    )
    before = {t: platform.everything_of(t) for t in tenants}
    sender = await platform.service(one["producer"], busy.tenant_id)
    for events in ([two], [one, two], [two | {"tenant_id": busy.tenant_id, "tenant": None}]):
        answer = await platform.ask("applyLedgerEvents", sender, json={"events": events})
        assert answer.status_code in {403, 422}, answer.text
    assert {t: platform.everything_of(t) for t in tenants} == before


@pytest.mark.req("V3-15.03")
@pytest.mark.scenario("AT-01.08")
async def test_the_database_itself_keeps_tenants_apart(platform: Any, busy: Any) -> None:
    """With each service's own database role, a query without any tenant filter returns the
    current tenant's rows only, in every tenant table of every service. With no tenant set
    it returns none, and another tenant's rows cannot be deleted."""
    second = await (await type(busy).create(platform)).exercise()
    unprotected = platform.sql(
        "SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE (n.nspname, c.relname) IN (SELECT * FROM unnest(%s::text[], %s::text[])) "
        "AND NOT (c.relrowsecurity AND c.relforcerowsecurity)",
        [list(column) for column in zip(*platform.tenant_tables(), strict=True)],
    )
    assert unprotected == []

    checked = 0
    for schema, table in platform.tenant_tables():
        both = {
            row[0] for row in platform.sql(f'SELECT DISTINCT tenant_id FROM "{schema}"."{table}"')
        }
        name = sql.Identifier(schema, table)
        with psycopg.connect(platform.database.service_dsn(schema)) as conn:
            assert conn.execute(
                "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
            ).fetchone() == (False,)
            for tenant in (busy.tenant_id, second.tenant_id):
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", [tenant])
                seen = {r[0] for r in conn.execute(sql.SQL("SELECT DISTINCT tenant_id FROM {}").format(name))}  # fmt: skip
                assert seen - {None} == both & {tenant}, f"{schema}.{table}"
            conn.execute("SELECT set_config('app.tenant_id', '', true)")
            seen = {r[0] for r in conn.execute(sql.SQL("SELECT DISTINCT tenant_id FROM {}").format(name))}  # fmt: skip
            assert seen <= {None}, f"{schema}.{table} is readable with no tenant"
            if {busy.tenant_id, second.tenant_id} <= both:
                checked += 1
                conn.execute("SELECT set_config('app.tenant_id', %s, true)", [busy.tenant_id])
                try:
                    changed = conn.execute(
                        sql.SQL("DELETE FROM {} WHERE tenant_id = %s").format(name),
                        [second.tenant_id],
                    ).rowcount
                except psycopg.errors.RaiseException as refused:
                    assert "append-only" in str(refused), f"{schema}.{table}: {refused}"
                else:
                    assert changed == 0, f"{schema}.{table}"
            conn.rollback()
    assert checked >= 25, f"only {checked} tables held rows of both tenants"
