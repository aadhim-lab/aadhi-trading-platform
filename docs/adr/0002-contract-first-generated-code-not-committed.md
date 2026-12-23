# 0002. Contract first; generated code is not committed

Status: Accepted, 23 December 2026

## Context

Web, Android, iPhone and ten services must agree on the API before any of them exists, and
Version 3.0 section 5.2 asks for one canonical schema instead of separate client logic.
Several threads will change the contract in the same week.

## Decision

- The source of truth is OpenAPI 3.0.3, one YAML file per owning service, plus
  `common.yaml` for shared types. Events are declared in the same files under `x-events`
  and reuse the same schemas.
- `scripts/bundle.py` merges the files, applies the conventions every operation must follow
  (idempotency key, request ID, problem responses, owner tag) and refuses rule-breaking
  input: floating point, a tenant in a request, unlabelled results, duplicate names.
- Python (Pydantic v2), TypeScript (openapi-typescript with an openapi-fetch client) and
  Dart (openapi-generator) code is generated from the bundle.
- Generated code and the bundle are **not committed**. `make contracts` rebuilds them; CI
  and image builds run it first.
- OpenAPI 3.0.3 is used instead of 3.1 because all three generators handle it reliably.

## Alternatives considered

- Pydantic models as the source: no generation step for Python, but clients would wait for
  services to exist, and paths would live in service code.
- Committing generated code: no generation step for readers, but every pair of contract
  changes would conflict in the generated files.

## Consequences

- Two threads can change two services' contracts with no conflict.
- A fresh checkout needs `make bootstrap` before anything imports.
- The Dart generator needs Java; CI runners have it.
- Rules live in the bundler, so a rule cannot be forgotten in one file.
