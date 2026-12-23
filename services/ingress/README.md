# ingress service

Read-only file imports with preview, duplicate detection and mapping review. Signed signal ingress arrives in Phase 2.

| | |
|---|---|
| Work package | WP-05 |
| Lane | Data |
| Contract | [`packages/contracts/openapi/ingress.yaml`](../../packages/contracts/openapi/ingress.yaml) |
| Database schema | `ingress` (own role `svc_ingress`; no other service reads or writes it) |
| Tables it will own | imports, import_rows, mappings, signals |
| Events it produces | import.applied/v1, import.trade/v1, signal.ingested/v1, signal.rejected/v1 |
| Events it consumes | (none) |

## Failure behaviour

Imports are untrusted input and never create orders. A failed parse changes nothing.

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_ingress.main:app --reload --port 8000
uv run pytest services/ingress
```
