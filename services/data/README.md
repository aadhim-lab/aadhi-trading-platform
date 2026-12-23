# data service

Instrument master, synthetic market generator, price feeds through adapters, and data quality checks.

| | |
|---|---|
| Work package | WP-04, WP-06 |
| Lane | Data |
| Contract | [`packages/contracts/openapi/data.yaml`](../../packages/contracts/openapi/data.yaml) |
| Database schema | `data` (own role `svc_data`; no other service reads or writes it) |
| Tables it will own | instruments, calendars, quotes, candles, quality_issues |
| Events it produces | market.quote/v1, market.quality/v1 |
| Events it consumes | (none) |

## Failure behaviour

Marks quotes stale instead of hiding them. Stale or missing prices block new orders downstream.

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_data.main:app --reload --port 8000
uv run pytest services/data
```
