# AADHI Quant AI: rules for every build thread

Read this first. It is the short form of the execution plan and of `docs/adr/`.

## What this repository is

A new, independent AI trading platform: one backend for web, Android, iPhone and an
enterprise API. Version 3.0 of the implementation specification is the authority; the
requirement tracker (`docs/tracker/requirements.csv`) lists all 447 requirements with their
phase. The 30-day beta trades in simulation only.

## Start here

```
make bootstrap     # install everything and generate contract code
make check         # contract check, lint, types, Python and TypeScript tests
make conformance   # which contract operations each service has built
```

Find your work package in `docs/OWNERSHIP.md`. Work only in the folders it owns.

## The ten rules

1. **No live orders.** The only venue adapter that accepts orders is `adapters/paper`.
   No code path reaches a real broker or exchange order endpoint. `LIVE_TRADING_ENABLED`
   in `aadhi_sdk.safety` is a constant; do not make it configurable.
2. **Risk is separate.** Every order intent passes the risk service, which has its own
   identity and fails closed. If risk cannot answer, the answer is no.
3. **AI proposes, rules decide.** AI output is structured and untrusted. It never
   calculates money and never reaches the order manager directly.
4. **Money is exact.** Use `aadhi_sdk.money` (Python), `@aadhi/sdk` (TypeScript),
   `aadhi_sdk` (Dart). Never `float`, `number` or `double` for a price, quantity or amount.
   On the wire they are decimal strings.
5. **Every decision is recorded.** A signed Passport event is written before an intent is
   released. Rejected and no-trade decisions are recorded too.
6. **Tenant on every row.** The tenant comes from the verified token (`CurrentPrincipal`),
   never from a path, query, header or body. Every tenant table has `tenant_id` and
   row-level security.
7. **Simulated is labelled.** Every response, event, export and screen that carries
   trading results has `simulated: true` and shows it.
8. **Separate from the existing AADHI platform.** Own repository, database, server and keys.
   Never reference or touch the existing AADHI servers, repositories or data.
9. **Brand in one place.** Name, logo, colours and domain come from `packages/brand/brand.json`.
10. **Done means tested.** A requirement is closed only by a passing automated test that
    names it. Static screens, mock responses and placeholders are not done.

`tests/guards/` enforces rules 1, 8 and 9 on every pull request.

## How to build a feature

1. **Contract first.** Add or change the operation, schema or event in your service's file
   under `packages/contracts/openapi/`, then `make contracts`. The bundler adds the
   idempotency key, request ID and error responses for you and refuses anything that breaks
   a rule. Never edit generated code.
2. **Build it** in your service with `aadhi_sdk.service.create_service`, the generated
   models in `aadhi_contracts.models`, `ApiError` for errors and `CurrentPrincipal` for
   the caller.
3. **Test it** and mark the tests with the requirement and acceptance IDs they prove:
   `@pytest.mark.req("V3-11.03")`, `@pytest.mark.at("AT-06")`. Financial and risk maths get
   property tests.
4. **Check it**: `make check`, then `make conformance`.

## Things that are easy to get wrong

- Do not read `tenant_id` from a request. The bundler rejects such a contract, but a
  hand-written query can still do it.
- Do not retry an order whose outcome is unknown. Mark it `UNKNOWN` and reconcile.
- Do not hash JSON yourself. Use `aadhi_sdk.canonical`; the Passport verifier depends on it.
- Do not create IDs yourself. Use `aadhi_sdk.ids.new_id("order")`.
- Do not publish an event another service owns.
- Do not claim, in code, copy or documentation, that any strategy is or will be profitable.
- Do not skip, disable or weaken a test or a guard to get a green build.

## Stop and ask

Stop work and tell the owner at once if a task would need to place a real order, touch an
existing AADHI server, show market data that a provider's terms forbid, or store a real
credential in the repository.
