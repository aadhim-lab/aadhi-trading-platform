# 0001. One repository, one owner per folder

Status: Accepted, 23 December 2026

## Context

Twenty-one work packages are built by up to seven threads at once in 30 days. The product
must stay completely separate from the existing AADHI platform. Version 3.0 section 6 asks
for bounded contexts that each own their data, started as a modest number of deployments.

## Decision

- One repository, `aadhim-lab/aadhi-trading-platform`, verified on Day 1 to contain only a
  one-line README. It holds no code of the existing AADHI platform and never will.
- The layout is the one in the execution plan: `apps/`, `services/`, `adapters/`,
  `packages/`, `platform/`, `tests/`, `docs/`.
- Ten services, each a separately deployable Python package with its own contract file,
  database schema and role: control, data, ingress, ledger, tca, passport, research,
  replay, risk, oms.
- Every folder has exactly one owning work package, listed in `docs/OWNERSHIP.md`.
- Shared code is limited to `packages/contracts` and `packages/sdk`. A service never imports
  another service.
- `packages/brand` is added to the plan's layout to hold the brand file and logo assets.

## Consequences

- Threads rarely touch the same file, so pull requests merge without conflict.
- Cross-service behaviour must go through the API or events, which is slower to write than a
  function call and is the point: it keeps risk, signing and execution separable.
- Adding or removing a service is an architecture change and needs a new record.
