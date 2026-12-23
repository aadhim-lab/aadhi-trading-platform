"""Merge the per-service contract files into one OpenAPI document and an event registry.

Each file in ``packages/contracts/openapi`` is owned by one service (the file name is the
owner). This script merges them, applies the conventions every operation must follow, and
fails on anything that breaks a platform rule, so a rule cannot be forgotten in one file.

Outputs (never committed, see ADR 0002):
    dist/openapi.json, dist/openapi.yaml
    dist/events/registry.json
    dist/events/<topic>.v<n>.schema.json   standalone JSON Schema per event payload
"""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "openapi"
DIST = ROOT / "dist"

HTTP_METHODS = ("get", "post", "put", "patch", "delete")
MUTATING = ("post", "put", "patch", "delete")
PATH_RE = re.compile(r"^/(internal/)?v1/[a-z0-9\-/{}_]+$")
TOPIC_RE = re.compile(r"^[a-z]+(\.[a-z_]+)+/v[0-9]+$")
SNAKE_RE = re.compile(r"^[a-z][a-z0-9_]*$")
SCHEMA_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9]+$")
PHASES = {"beta", "2", "3", "4", "5"}
CLASSIFICATIONS = {"PUBLIC", "INTERNAL", "CONFIDENTIAL", "RESTRICTED"}
COMPONENT_KINDS = ("schemas", "parameters", "headers", "responses")


class ContractError(Exception):
    """A contract file breaks a platform rule."""


def _load(path: Path) -> dict[str, Any]:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    if not isinstance(data, dict):
        raise ContractError(f"{path.name}: file must be a mapping")
    return data


def _walk(node: Any, where: str = ""):  # type: ignore[no-untyped-def]
    """Yield (location, mapping) for every mapping in a document."""
    if isinstance(node, dict):
        yield where, node
        for key, value in node.items():
            yield from _walk(value, f"{where}/{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk(value, f"{where}/{index}")


def _problem_ref() -> dict[str, str]:
    return {"$ref": "#/components/responses/Problem"}


def _apply_operation_rules(
    service: str, path: str, method: str, op: dict[str, Any], errors: list[str]
) -> None:
    where = f"{service}.yaml {method.upper()} {path}"
    for required in ("operationId", "summary", "responses"):
        if required not in op:
            errors.append(f"{where}: missing {required}")
    phase = str(op.get("x-phase", ""))
    if phase not in PHASES:
        errors.append(f"{where}: x-phase must be one of {sorted(PHASES)}")
    op["x-phase"] = phase
    op["x-owner"] = service
    op["tags"] = [service]
    internal = path.startswith("/internal/")
    if internal != bool(op.get("x-internal", False)):
        errors.append(f"{where}: /internal/ paths and x-internal must go together")

    params = op.setdefault("parameters", [])
    refs = {p.get("$ref") for p in params if isinstance(p, dict)}
    names = {p.get("name") for p in params if isinstance(p, dict)}
    if "tenant_id" in names:
        errors.append(f"{where}: tenant_id may not be a parameter; the tenant comes from the token")
    if "#/components/parameters/RequestId" not in refs:
        params.append({"$ref": "#/components/parameters/RequestId"})
    idempotent = op.pop("x-idempotent", True)
    if method in MUTATING and idempotent and "#/components/parameters/IdempotencyKey" not in refs:
        params.append({"$ref": "#/components/parameters/IdempotencyKey"})
    op["x-idempotency-key"] = bool(method in MUTATING and idempotent)

    responses = op.setdefault("responses", {})
    if not any(str(code).startswith("2") for code in responses):
        errors.append(f"{where}: needs a 2xx response")
    public = op.get("security") == []
    wanted = ["400", "422", "429", "default"]
    if not public:
        wanted += ["401", "403"]
    if "{" in path:
        wanted.append("404")
    if method in MUTATING:
        wanted.append("409")
    if "#/components/parameters/IfMatch" in refs:
        wanted.append("412")
    for code in wanted:
        responses.setdefault(code, _problem_ref())
    op["responses"] = dict(sorted(responses.items(), key=lambda kv: str(kv[0])))


def _check_schema_rules(name: str, schema: dict[str, Any], owner: str, errors: list[str]) -> None:
    where = f"{owner}.yaml schema {name}"
    if not SCHEMA_NAME_RE.match(name):
        errors.append(f"{where}: schema names are PascalCase")
    for location, node in _walk(schema):
        node_type = node.get("type")
        if node_type == "number" or node.get("format") in ("float", "double"):
            errors.append(
                f"{where}{location}: floating point is not allowed; use DecimalString or integer"
            )
        if "enum" in node and "default" in node:
            errors.append(
                f"{where}{location}: an enum may not have a default (the Dart client cannot "
                "build it); make the field required or leave the default out"
            )
        extra = node.get("additionalProperties")
        if isinstance(extra, dict) and "$ref" in extra:
            errors.append(
                f"{where}{location}: a map of referenced schemas is not portable to the Dart "
                "client; use an array of small objects instead"
            )
        props = node.get("properties")
        if isinstance(props, dict) and node.get("type") == "object":
            for prop in props:
                if not SNAKE_RE.match(prop):
                    errors.append(f"{where}{location}: property '{prop}' must be snake_case")
            if "tenant_id" in props and name.endswith(("Create", "Request", "Replace", "Resume")):
                errors.append(f"{where}: request bodies may not carry tenant_id")
    if schema.get("x-carries-results") and "simulated" not in schema.get("required", []):
        errors.append(f"{where}: carries trading results, so 'simulated' must be required")


def _check_refs(doc: dict[str, Any], errors: list[str]) -> None:
    for location, node in _walk(doc):
        ref = node.get("$ref")
        if ref is None:
            continue
        if not isinstance(ref, str) or not ref.startswith("#/components/"):
            errors.append(f"{location}: $ref must be '#/components/<kind>/<Name>', got {ref!r}")
            continue
        _, _, kind, name = ref.split("/", 3)
        if name not in doc["components"].get(kind, {}):
            errors.append(f"{location}: unresolved reference {ref}")


def bundle() -> tuple[dict[str, Any], dict[str, Any]]:
    """Return (openapi document, event registry). Raises ContractError listing every problem."""
    errors: list[str] = []
    doc = _load(SRC / "_base.yaml")
    doc.setdefault("paths", {})
    components = doc.setdefault("components", {})
    for kind in COMPONENT_KINDS:
        components.setdefault(kind, {})
    owners: dict[tuple[str, str], str] = {}
    path_owner: dict[str, str] = {}
    operation_ids: dict[str, str] = {}
    events: dict[str, dict[str, Any]] = {}

    files = sorted(p for p in SRC.glob("*.yaml") if p.name != "_base.yaml")
    for file in files:
        service = file.stem
        data = _load(file)
        unknown = set(data) - {"paths", "components", "x-events"}
        if unknown:
            errors.append(f"{file.name}: unexpected top-level keys {sorted(unknown)}")
        for location, node in _walk(data):
            for key, value in node.items():
                if value is None and key != "example":
                    errors.append(
                        f"{file.name}{location}: '{key}' has no value. A comma in unquoted "
                        "text inside { } splits it; put the text in quotes"
                    )
        if service == "common" and (data.get("paths") or data.get("x-events")):
            errors.append("common.yaml: only shared components belong here")

        for kind, items in (data.get("components") or {}).items():
            if kind not in COMPONENT_KINDS:
                errors.append(f"{file.name}: component kind '{kind}' is not allowed")
                continue
            for name, value in (items or {}).items():
                if (kind, name) in owners:
                    errors.append(
                        f"{file.name}: {kind}/{name} is already defined in "
                        f"{owners[(kind, name)]}.yaml"
                    )
                    continue
                owners[(kind, name)] = service
                value = copy.deepcopy(value)
                if kind == "schemas":
                    _check_schema_rules(name, value, service, errors)
                    value["x-owner"] = service
                components[kind][name] = value

        for path, item in (data.get("paths") or {}).items():
            if not PATH_RE.match(path):
                errors.append(f"{file.name}: path {path} must start with /v1/ or /internal/v1/")
            if path in path_owner:
                errors.append(f"{file.name}: path {path} is already owned by {path_owner[path]}")
                continue
            path_owner[path] = service
            item = copy.deepcopy(item)
            for method, op in item.items():
                if method not in HTTP_METHODS:
                    errors.append(f"{file.name}: {path}: unsupported key '{method}'")
                    continue
                _apply_operation_rules(service, path, method, op, errors)
                op_id = op.get("operationId", "")
                if op_id in operation_ids:
                    errors.append(
                        f"{file.name}: operationId {op_id} already used in "
                        f"{operation_ids[op_id]}.yaml"
                    )
                operation_ids[op_id] = service
            doc["paths"][path] = item

        for topic, meta in (data.get("x-events") or {}).items():
            where = f"{file.name} event {topic}"
            if not TOPIC_RE.match(topic):
                errors.append(f"{where}: topic must look like 'order.state/v1'")
            if topic in events:
                errors.append(f"{where}: already defined by {events[topic]['owner']}")
                continue
            missing = {"description", "payload", "partition_key", "classification", "tenant_scoped"}
            missing -= set(meta)
            if missing:
                errors.append(f"{where}: missing {sorted(missing)}")
                continue
            if meta["classification"] not in CLASSIFICATIONS:
                errors.append(f"{where}: unknown classification {meta['classification']}")
            events[topic] = {"topic": topic, "owner": service, **meta}

    doc["paths"] = dict(sorted(doc["paths"].items()))
    for kind in COMPONENT_KINDS:
        components[kind] = dict(sorted(components[kind].items()))

    _check_refs(doc, errors)
    for topic, meta in events.items():
        payload = meta["payload"]
        schema = components["schemas"].get(payload)
        if schema is None:
            errors.append(f"event {topic}: payload schema {payload} does not exist")
            continue
        props = schema.get("properties", {})
        if meta["partition_key"] not in props:
            errors.append(f"event {topic}: partition key {meta['partition_key']} not in {payload}")
        if "simulated" in props and "simulated" not in schema.get("required", []):
            errors.append(f"event {topic}: {payload}.simulated must be required")

    if errors:
        raise ContractError("\n".join(f"  - {e}" for e in errors))

    registry = {
        "envelope": "EventEnvelope",
        "events": [
            {
                **meta,
                "schema_version": int(topic.rsplit("/v", 1)[1]),
                "schema_file": _schema_file_name(topic),
            }
            for topic, meta in sorted(events.items())
        ],
    }
    doc["x-events"] = {e["topic"]: e for e in registry["events"]}
    _type_nullable_refs(doc)
    return doc, registry


def _type_nullable_refs(doc: dict[str, Any]) -> None:
    """OpenAPI 3.0 honours `nullable` only beside `type`. Authors write a nullable reference as
    `allOf: [$ref], nullable: true`; this copies the referenced schema's type next to it."""
    schemas = doc["components"]["schemas"]

    def type_of(node: dict[str, Any]) -> str | None:
        seen: set[str] = set()
        while "type" not in node:
            parts = node.get("allOf") or ([node] if "$ref" in node else [])
            if len(parts) != 1 or "$ref" not in parts[0] or parts[0]["$ref"] in seen:
                return None
            seen.add(parts[0]["$ref"])
            node = schemas[parts[0]["$ref"].rsplit("/", 1)[1]]
        return str(node["type"])

    for _where, node in _walk(doc):
        if isinstance(node, dict) and node.get("nullable") is True and "type" not in node:
            found = type_of(node)
            if found is None:
                raise SystemExit(f"nullable schema without a resolvable type: {node}")
            node["type"] = found


def _schema_file_name(topic: str) -> str:
    name, version = topic.split("/")
    return f"{name}.{version}.schema.json"


def to_json_schema(name: str, components: dict[str, Any]) -> dict[str, Any]:
    """Standalone JSON Schema (2020-12) for one component schema, with its dependencies."""
    defs: dict[str, Any] = {}

    def convert(node: Any) -> Any:
        if isinstance(node, list):
            return [convert(item) for item in node]
        if not isinstance(node, dict):
            return node
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in ("nullable", "example") or key.startswith("x-"):
                continue
            if key == "$ref":
                target = value.rsplit("/", 1)[1]
                if target not in defs:
                    defs[target] = {}
                    defs[target] = convert(components[target])
                out["$ref"] = f"#/$defs/{target}"
            else:
                out[key] = convert(value)
        if node.get("nullable"):
            return {"anyOf": [out, {"type": "null"}]}
        return out

    root = convert(components[name])
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://quant.aadhi.io/schemas/{name}.json",
        "title": name,
        **root,
        "$defs": dict(sorted(defs.items())),
    }


def write(doc: dict[str, Any], registry: dict[str, Any]) -> None:
    (DIST / "events").mkdir(parents=True, exist_ok=True)
    (DIST / "openapi.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    (DIST / "openapi.yaml").write_text(
        yaml.safe_dump(doc, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8"
    )
    (DIST / "events" / "registry.json").write_text(
        json.dumps(registry, indent=2) + "\n", encoding="utf-8"
    )
    schemas = doc["components"]["schemas"]
    for event in registry["events"]:
        schema = to_json_schema(event["payload"], schemas)
        (DIST / "events" / event["schema_file"]).write_text(
            json.dumps(schema, indent=2) + "\n", encoding="utf-8"
        )
    envelope = to_json_schema("EventEnvelope", schemas)
    (DIST / "events" / "envelope.schema.json").write_text(
        json.dumps(envelope, indent=2) + "\n", encoding="utf-8"
    )


def main() -> int:
    try:
        doc, registry = bundle()
    except ContractError as exc:
        print(f"Contract check failed:\n{exc}", file=sys.stderr)
        return 1
    write(doc, registry)
    operations = sum(1 for item in doc["paths"].values() for m in item if m in HTTP_METHODS)
    print(
        f"Bundled {len(doc['paths'])} paths, {operations} operations, "
        f"{len(doc['components']['schemas'])} schemas, {len(registry['events'])} events"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
