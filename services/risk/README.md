# risk service

Independent, deterministic risk engine: limits, atomic reservations, mandates, halts and the kill switch.

| | |
|---|---|
| Work package | WP-12 |
| Lane | Trading |
| Contract | [`packages/contracts/openapi/risk.yaml`](../../packages/contracts/openapi/risk.yaml) |
| Database schema | `risk` (own role `svc_risk`; no other service reads or writes it) |
| Tables it will own | risk_policies, mandates, reservations, risk_decisions, halts |
| Events it produces | risk.decision/v1, risk.halt/v1 |
| Events it consumes | order.state/v1, trade.fill/v1, market.quality/v1, reconcile.exception/v1 |

## Failure behaviour

Fails closed: if risk cannot decide, the answer is no. Holds its own identity; AI, strategies and plans cannot raise a limit. Cancels stay possible during a halt.

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_risk.main:app --reload --port 8000
uv run pytest services/risk
```
