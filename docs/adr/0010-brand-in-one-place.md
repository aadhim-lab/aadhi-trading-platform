# 0010. Brand in one configuration file

Status: Accepted, 23 December 2026

## Context

The company name may still change. The owner supplied an interim AADHI logo set and the
domain quant.aadhi.io (Version 3.0 proposed a different domain; the owner's instruction
wins and is recorded in the tracker under V3-05.12).

## Decision

- `packages/brand/brand.json` holds company name, product name, domain, colours, logo
  paths and the standing legal notice. The logo files live beside it.
- The control service serves it at `GET /v1/brand`; clients read it at build time.
- No other file hard-codes the product name in code, a brand colour or the domain. A guard
  test checks the brand file and the code.
- App store identifiers stay empty until the owner confirms the name is final, because
  they are permanent once submitted.

## Consequences

- A rename is one file plus assets.
- Documentation and comments still use the current name in prose; that is acceptable and
  is found by search when the name changes.
