# oms service

Order manager with the full order lifecycle against the paper venue, and the server-side bot runtime.

| | |
|---|---|
| Work package | WP-13, WP-15, WP-16 |
| Lane | Trading |
| Contract | [`packages/contracts/openapi/oms.yaml`](../../packages/contracts/openapi/oms.yaml) |
| Database schema | `oms` (own role `svc_oms`; no other service reads or writes it) |
| Tables it will own | orders, fills, outbox, bots, bot_runs |
| Events it produces | order.state/v1, trade.fill/v1, bot.state/v1 |
| Events it consumes | signal.intent/v1, risk.halt/v1, market.quote/v1 |

## Failure behaviour

Every intent passes risk before the paper venue. An ambiguous submission becomes UNKNOWN and is reconciled, never resent. Bots run on the server whether or not any app is open.

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_oms.main:app --reload --port 8000
uv run pytest services/oms
```
