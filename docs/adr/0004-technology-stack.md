# 0004. Technology stack for the beta

Status: Accepted, 23 December 2026

## Context

Version 3.0 section 5.2 names the stack; the execution plan fixes the choices for the beta.
The owner handed the technical decisions to the build.

## Decision

| Part | Choice |
|---|---|
| Backend services | Python 3.12+, FastAPI, Pydantic v2; one container per service |
| Web | Next.js, React, TypeScript |
| Mobile | Flutter, one codebase for Android and iPhone |
| Main database | PostgreSQL 16 with TimescaleDB for time series |
| Events | Redpanda (Kafka-compatible) |
| Cache and locks | Redis, never a source of truth |
| History | Parquet in object storage |
| Tooling | uv workspace for Python, pnpm workspace for JavaScript, Make as the single entry point |
| Deployment (beta) | Docker Compose on one server, GitHub Actions; owned by WP-03 |

Risk and order services are written in Python for the beta and are kept free of framework
coupling in their core so they can be re-benchmarked and moved to Go or Rust before live
trading if the latency targets in section 17 require it.

## Consequences

- One language across the backend keeps seven parallel threads productive.
- A single server suits prototype and paper workloads only (section 16.1). Cloud with
  failover is required before live trading and is a later decision.
