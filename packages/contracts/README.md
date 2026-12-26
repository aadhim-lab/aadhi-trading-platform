# Contracts

The API and the events of the whole platform, in one place, so the web app, the phone apps,
the enterprise API and every service agree before any of them is built
(Version 3.0 section 13).

## Where things are

| Path | What |
|---|---|
| `openapi/_base.yaml` | Title, servers, security scheme, tags |
| `openapi/common.yaml` | Shared types: `Money`, `DecimalString`, `Id`, `Problem`, `EventEnvelope`, enums |
| `openapi/<service>.yaml` | One file per service: its paths, its schemas and, under `x-events`, its events |
| `scripts/bundle.py` | Merges the files, applies the rules below, writes `dist/` |
| `scripts/generate.py` | Generates Python models, TypeScript types and client, Dart client |
| `python/` | `aadhi_contracts` package (base classes are hand-written; models are generated) |
| `ts/` | `@aadhi/contracts` package: typed client built on the generated types |
| `dist/` | Generated: bundled OpenAPI, event registry, JSON Schema per event, Dart client |

Nothing generated is committed. `make contracts` rebuilds all of it in a few seconds.

## Changing the contract

1. Edit **your service's** file. Reference shared types as `#/components/schemas/Money`.
2. `make contracts`
3. Use the new models in your service and tests.

Each operation needs only `operationId`, `summary`, `x-phase` (`beta`, `2`, `3`, `4` or `5`)
and its success response. Optionally `x-req: [V3-13.08]` links it to requirements.

## What the bundler does for you

- Adds `Idempotency-Key` (required) to every `POST`, `PUT`, `PATCH` and `DELETE`. Opt out
  with `x-idempotent: false` only for calls that change nothing, such as a preview,
  or that may be repeated without harm, such as announcing an upload.
- Adds `X-Request-Id` and the standard error responses (`application/problem+json`).
- Tags the operation with its owner.

## What the bundler refuses

| Rule | Why |
|---|---|
| `type: number`, `format: float` or `double` anywhere | Money is exact. Use `DecimalString` or `integer` |
| `tenant_id` as a parameter or in a request body | The tenant comes from the token |
| A result-carrying schema (`x-carries-results: true`) without required `simulated` | Simulated results are always labelled |
| Paths outside `/v1/` and `/internal/v1/` | The API is versioned |
| A schema, path, operation ID or topic defined twice | One owner each |
| Property names that are not `snake_case` | One naming style on the wire |
| An enum with a `default`, or a map whose values are a referenced schema | The Dart client cannot build them |
| Unquoted text with a comma inside `{ }` | YAML splits it silently |

## Events

Every event travels in an `EventEnvelope`. A topic is declared by its owning service:

```yaml
x-events:
  order.state/v1:
    description: An order changed state.
    payload: Order            # a schema name
    partition_key: account_id # a property of the payload
    classification: CONFIDENTIAL
    tenant_scoped: true
```

Build and read envelopes with `aadhi_sdk.events.new_event` and `parse_event`. They refuse a
wrong payload type, a producer that does not own the topic, and a private event without a
tenant. `dist/events/<topic>.schema.json` is a standalone JSON Schema for consumers that do
not use the generated code.

## Versioning

- Adding an optional field, a new operation or a new topic is compatible.
- Removing or renaming anything, making a field required, or changing a type is breaking.
  Breaking an event means a new topic version (`order.state/v2`) published alongside the
  old one. Breaking the API means `/v2`.
- CI compares the bundled contract with the base branch and fails on a breaking change.

## Streaming

An app gets a ticket (`createStreamTicket`) and opens a WebSocket at `/v1/stream?ticket=...`.
The server then sends hints (`StreamMessage` in `common.yaml`): which topic changed, and for
which account. The app fetches the matching list again through the API. After every connect the
first message is `READY`, which means fetch everything (ADR 0027). Orders are never queued offline.
