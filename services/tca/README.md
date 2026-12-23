# tca service

Transaction cost analysis: fees, slippage and execution quality on imported and simulated trades.

| | |
|---|---|
| Work package | WP-08 |
| Lane | Money |
| Contract | [`packages/contracts/openapi/tca.yaml`](../../packages/contracts/openapi/tca.yaml) |
| Database schema | `tca` (own role `svc_tca`; no other service reads or writes it) |
| Tables it will own | tca_reports, fee_schedules, cost_models |
| Events it produces | tca.calculated/v1, tca.revised/v1 |
| Events it consumes | trade.fill/v1, order.state/v1, import.trade/v1 |

## Failure behaviour

A figure that cannot be calculated is reported as absent with a reason, never estimated silently.

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_tca.main:app --reload --port 8000
uv run pytest services/tca
```
