"""The contract itself: valid OpenAPI, complete against Version 3.0 section 13, and the
platform rules cannot be broken by a single careless file.

Evidence for V3-13.01 to V3-13.22 (contract level) and V3-05.10 (one canonical event schema).
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml
from aadhi_contracts import models, operations, topics
from openapi_spec_validator import validate

CONTRACTS = Path(__file__).resolve().parents[2]
pytestmark = [pytest.mark.req("V3-13.01", "V3-13.13", "V3-13.14", "V3-05.10")]


def _load_bundler() -> Any:
    spec = importlib.util.spec_from_file_location("bundle", CONTRACTS / "scripts" / "bundle.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["bundle"] = module
    spec.loader.exec_module(module)
    return module


bundler = _load_bundler()


@pytest.fixture(scope="module")
def bundled() -> tuple[dict[str, Any], dict[str, Any]]:
    return bundler.bundle()  # type: ignore[no-any-return]


def test_bundle_is_valid_openapi(bundled: tuple[dict[str, Any], dict[str, Any]]) -> None:
    doc = json.loads(json.dumps(bundled[0]))
    validate(doc)


# Completeness against the specification -------------------------------------------------------
SPEC_ENDPOINTS = """
GET /v1/markets/instruments | GET /v1/markets/quotes
POST /v1/connections | DELETE /v1/connections/{connection_id}
GET /v1/accounts/{account_id}/portfolio
POST /v1/strategies | POST /v1/strategies/{strategy_id}/versions
POST /v1/backtests | GET /v1/backtests/{backtest_id}
POST /v1/mandates | POST /v1/mandates/{mandate_id}/approve
POST /v1/orders/preview | POST /v1/orders
GET /v1/orders/{order_id} | POST /v1/orders/{order_id}/cancel | POST /v1/orders/{order_id}/replace
POST /v1/risk/halts | POST /v1/risk/halts/{halt_id}/resume
GET /v1/risk/events | GET /v1/reports
GET /v1/opportunities | GET /v1/opportunities/{candidate_id}/evidence
POST /v1/research/evaluations | GET /v1/research/evaluations/{evaluation_id}
POST /v1/strategies/{strategy_id}/promotion | POST /v1/strategies/{strategy_id}/suspend
GET /v1/decisions/{decision_id}/timeline
GET /v1/admin/partner-capabilities | GET /v1/admin/unit-economics
POST /v1/imports | GET /v1/imports/{import_id} | POST /v1/imports/{import_id}/confirm
POST /v1/signals | GET /v1/signals/{signal_id}
GET /v1/decisions/{decision_id}/passport | POST /v1/decisions/{decision_id}/exports
GET /v1/exports/{export_id}
POST /v1/replays | GET /v1/replays/{replay_id}
GET /v1/tca/orders/{order_id} | GET /v1/tca/summary
"""
SPEC_TOPICS = [
    "market.quote/v1", "signal.intent/v1", "risk.decision/v1", "order.state/v1", "trade.fill/v1",
    "ledger.posted/v1", "reconcile.exception/v1", "risk.halt/v1", "opportunity.candidate/v1",
    "validation.attested/v1", "decision.abstained/v1", "signal.ingested/v1", "signal.rejected/v1",
    "replay.completed/v1", "tca.calculated/v1", "tca.revised/v1",
]  # fmt: skip
# Version 3.0 section 13.2 and 13.3 entities that exist as schemas today.
SPEC_ENTITIES = [
    "Tenant", "User", "Membership", "Role", "Account", "Connection", "Instrument", "Quote",
    "Strategy", "StrategyVersion", "Mandate", "RiskPolicy", "RiskReservation", "OrderIntent",
    "Order", "Fill", "LedgerEntry", "Position", "ReconciliationCase", "AuditEvent",
    "OpportunityCandidate", "ValidationAttestation", "DecisionEvidence", "ExperimentProtocol",
    "ExperimentResult", "PromotionApproval", "DecisionPassport", "ScenarioJob", "SignalEnvelope",
]  # fmt: skip
# Entities whose schema is added by the work package that first needs it. Listed so that
# nothing is silently dropped; each row names the owner.
DEFERRED_ENTITIES = {
    "Consent": "control (WP-02, with connections in Phase 3)",
    "Capability": "control (WP-02 entitlements; SurfaceStatus covers the beta)",
    "ModelVersion": "research (WP-10)",
    "DatasetVersion": "data (WP-04)",
    "Run": "research (WP-14; Backtest covers the beta)",
    "Approval": "risk (WP-12; Mandate and PromotionApproval carry approvals in the beta)",
    "Incident": "control (WP-20 runbooks)",
    "Subscription": "control (Phase 4 billing)",
    "PartnerApproval": "control (Phase 3; PartnerCapability covers the read model)",
    "CapabilityExpiry": "control (Phase 3)",
    "EntitlementPolicy": "control (WP-02)",
    "MeteringEvent": "control (Phase 2 metering)",
    "CohortMetric": "control (Phase 2 analytics)",
}


def test_every_endpoint_in_the_specification_is_in_the_contract() -> None:
    wanted = {
        tuple(entry.split())
        for line in SPEC_ENDPOINTS.strip().splitlines()
        for entry in line.split(" | ")
    }
    have = {(op.method, op.path) for op in operations.OPERATIONS}
    assert not wanted - have, f"missing from the contract: {sorted(wanted - have)}"


def test_every_topic_in_the_specification_is_registered() -> None:
    assert not set(SPEC_TOPICS) - set(topics.TOPICS)


def test_every_entity_is_either_a_schema_or_explicitly_assigned() -> None:
    schemas = {name for name in dir(models) if not name.startswith("_")}
    assert not set(SPEC_ENTITIES) - schemas
    overlap = set(DEFERRED_ENTITIES) & schemas
    assert not overlap, f"now defined, remove from DEFERRED_ENTITIES: {sorted(overlap)}"
    assert len(SPEC_ENTITIES) + len(DEFERRED_ENTITIES) >= 39


def test_every_operation_has_an_owner_phase_and_unique_id() -> None:
    services = {p.name for p in (CONTRACTS.parents[1] / "services").iterdir() if p.is_dir()}
    ids = [op.operation_id for op in operations.OPERATIONS]
    assert len(ids) == len(set(ids))
    for op in operations.OPERATIONS:
        assert op.owner in services, f"{op.operation_id}: no service folder named {op.owner}"
        assert op.phase in {"beta", "2", "3", "4", "5"}
    for topic in topics.TOPICS.values():
        assert topic.owner in services


# Platform rules in the bundled document -----------------------------------------------------
# Sign-in (ADR 0012). These carry no Idempotency-Key, because a stored token must never be
# replayed, and all but the ones in SIGNED_IN_ONLY are public, because they are how a person gets a
# token. A ticket for the live connection (ADR 0027) is such a token too.
SIGN_IN_OPERATIONS = {
    "acceptInvitation", "signIn", "startTotpEnrolment", "confirmTotpEnrolment", "verifyMfa",
    "refreshSession", "signOut", "issueServiceToken", "stepUp", "changePassword",
    "createStreamTicket", "startOrganizationSignIn", "finishOrganizationSignIn",
}  # fmt: skip
SIGNED_IN_ONLY = {"stepUp", "changePassword", "createStreamTicket"}


def test_rules_applied_to_every_operation(bundled: tuple[dict[str, Any], dict[str, Any]]) -> None:
    doc = bundled[0]
    for path, item in doc["paths"].items():
        for method, op in item.items():
            where = f"{method.upper()} {path}"
            params = {p.get("$ref", p.get("name")) for p in op["parameters"]}
            assert "tenant_id" not in params, where
            assert "#/components/parameters/RequestId" in params, where
            if method in ("post", "put", "patch", "delete") and op["operationId"] not in {
                "previewOrder", "previewStrategy", "readImportColumns", "verifyPassportManifest",
                # Only a token that ends by itself; asked twice, two tokens for the same file.
                "createUploadSession",
                # Known by its content: the same signed message counts once.
                "ingestSignal", "ingestTradingViewAlert", *SIGN_IN_OPERATIONS,
            }:  # fmt: skip
                assert "#/components/parameters/IdempotencyKey" in params, where
            assert "default" in op["responses"], where
            if op.get("security") != []:
                assert {"401", "403"} <= set(op["responses"]), where
    public = sorted(op.operation_id for op in operations.OPERATIONS if op.public)
    assert public == sorted(
        # A signal from outside carries a signature in place of a sign-in (ADR 0067), and an
        # alert of TradingView is sent to a secret address (ADR 0092).
        {
            "getBetaNotice",
            "getBrand",
            "listPassportKeys",
            *SIGN_IN_OPERATIONS,
            "getJwks",
            "ingestSignal",
            "ingestTradingViewAlert",
            # Whoever is given a record can have it checked (ADR 0091).
            "verifyPassportManifest",
        }
        - SIGNED_IN_ONLY
    ), "any new public endpoint needs a decision"


def test_no_floating_point_and_no_tenant_in_request_bodies(
    bundled: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    schemas = bundled[0]["components"]["schemas"]
    text = json.dumps(schemas)
    assert '"type": "number"' not in text and '"format": "double"' not in text
    for name, schema in schemas.items():
        if name.endswith(("Create", "Request", "Replace", "Resume")):
            assert "tenant_id" not in schema.get("properties", {}), name
    for name in ["Money"]:
        amount = schemas[name]["properties"]["amount"]
        assert amount == {"$ref": "#/components/schemas/DecimalString"}


def test_everything_that_carries_results_is_marked_simulated(
    bundled: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    schemas = bundled[0]["components"]["schemas"]
    must = ["Order", "Fill", "Portfolio", "Position", "Backtest", "Bot", "TcaReport", "RiskDecision",
            "DecisionPassport", "OpportunityCandidate", "ScenarioJob", "OrderPreview", "Report"]  # fmt: skip
    for name in must:
        assert schemas[name].get("x-carries-results") is True, name
        assert "simulated" in schemas[name]["required"], name


def test_only_the_paper_venue_and_no_live_endpoint_exist(
    bundled: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    assert [m.value for m in models.ExecutionMode] == [
        "RESEARCH",
        "PAPER",
        "ASSISTED",
        "AUTONOMOUS",
    ]
    for op in operations.OPERATIONS:
        assert "live" not in op.path.lower() and "withdraw" not in op.path.lower()
    connection_scopes = bundled[0]["components"]["schemas"]["ConnectionCreate"]["properties"][
        "scopes"
    ]
    assert all(scope.startswith("READ_") for scope in connection_scopes["items"]["enum"])


# The bundler refuses rule-breaking files ----------------------------------------------------
BAD_FILES = {
    "float money": (
        "components:\n  schemas:\n    BadPrice:\n      type: object\n      properties:\n"
        "        price: { type: number }\n",
        "floating point is not allowed",
    ),
    "tenant parameter": (
        "paths:\n  /v1/bad:\n    get:\n      operationId: bad\n      summary: s\n      x-phase: beta\n"
        "      parameters: [{ name: tenant_id, in: query, schema: { type: string } }]\n"
        "      responses: { '200': { description: ok } }\n",
        "the tenant comes from the token",
    ),
    "tenant in body": (
        "components:\n  schemas:\n    ThingCreate:\n      type: object\n      properties:\n"
        "        tenant_id: { type: string }\n",
        "may not carry tenant_id",
    ),
    "duplicate schema": (
        "components:\n  schemas:\n    Money:\n      type: object\n",
        "already defined in common.yaml",
    ),
    "unversioned path": (
        "paths:\n  /bad:\n    get:\n      operationId: bad\n      summary: s\n      x-phase: beta\n"
        "      responses: { '200': { description: ok } }\n",
        "must start with /v1/",
    ),
    "missing phase": (
        "paths:\n  /v1/bad:\n    get:\n      operationId: bad\n      summary: s\n"
        "      responses: { '200': { description: ok } }\n",
        "x-phase must be one of",
    ),
    "results without simulated": (
        "components:\n  schemas:\n    BadResult:\n      type: object\n      x-carries-results: true\n"
        "      properties:\n        pnl: { type: string }\n",
        "'simulated' must be required",
    ),
    "camelCase property": (
        "components:\n  schemas:\n    BadCase:\n      type: object\n      properties:\n"
        "        accountId: { type: string }\n",
        "must be snake_case",
    ),
    "unresolved reference": (
        "components:\n  schemas:\n    BadRef:\n      type: object\n      properties:\n"
        "        x: { $ref: '#/components/schemas/DoesNotExist' }\n",
        "unresolved reference",
    ),
    "event without schema": (
        "x-events:\n  bad.thing/v1:\n    description: d\n    payload: Missing\n"
        "    partition_key: id\n    classification: INTERNAL\n    tenant_scoped: true\n",
        "payload schema Missing does not exist",
    ),
    "comma splits a description": (
        "components:\n  schemas:\n    BadComma:\n      type: object\n      properties:\n"
        "        x: { type: string, description: one, two }\n",
        "put the text in quotes",
    ),
    "duplicate operation id": (
        "paths:\n  /v1/bad:\n    get:\n      operationId: getMe\n      summary: s\n      x-phase: beta\n"
        "      responses: { '200': { description: ok } }\n",
        "operationId getMe already used",
    ),
}


@pytest.mark.parametrize("case", sorted(BAD_FILES))
def test_bundler_refuses(case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    content, message = BAD_FILES[case]
    source = tmp_path / "openapi"
    shutil.copytree(CONTRACTS / "openapi", source)
    (source / "zzbad.yaml").write_text(content, encoding="utf-8")
    monkeypatch.setattr(bundler, "SRC", source)
    with pytest.raises(bundler.ContractError, match=message):
        bundler.bundle()


# Event payload schemas ------------------------------------------------------------------------
def test_standalone_event_schemas_agree_with_the_models(
    bundled: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    doc, registry = bundled
    schemas = doc["components"]["schemas"]
    assert {e["topic"] for e in registry["events"]} == set(topics.TOPICS)
    now = datetime.now(UTC)
    quote = models.Quote(
        instrument_id="ins_01jg2m4t6y8a0c2e4g6j8m0p2r", bid="100.05", ask=None, currency="INR",
        as_of=now, received_at=now, stale=True, data_source=models.DataSource.SYNTHETIC, sequence=1,
    )  # fmt: skip
    schema = bundler.to_json_schema("Quote", schemas)
    validator = jsonschema.Draft202012Validator(schema)
    validator.validate(quote.to_wire())
    for broken in [{"bid": 100.05}, {"bid": "1e3"}, {"stale": "yes"}, {"instrument_id": "bad"}]:
        with pytest.raises(jsonschema.ValidationError):
            validator.validate({**quote.to_wire(), **broken})
    for event in registry["events"]:
        jsonschema.Draft202012Validator.check_schema(
            bundler.to_json_schema(event["payload"], schemas)
        )


def test_source_files_are_owned_by_exactly_one_service() -> None:
    names = sorted(p.stem for p in (CONTRACTS / "openapi").glob("*.yaml"))
    assert {"_base", "common"} < set(names)
    for name in (n for n in names if n not in {"_base", "common"}):
        data = yaml.safe_load((CONTRACTS / "openapi" / f"{name}.yaml").read_text(encoding="utf-8"))
        assert set(data) <= {"paths", "components", "x-events"}
