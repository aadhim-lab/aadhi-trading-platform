# ledger service

Immutable double-entry ledger, positions, portfolio, P&L and report exports.

| | |
|---|---|
| Work package | WP-07 |
| Lane | Money |
| Contract | [`packages/contracts/openapi/ledger.yaml`](../../packages/contracts/openapi/ledger.yaml) |
| Database schema | `ledger` (own role `svc_ledger`; no other service reads or writes it) |
| Tables it will own | posting_groups, ledger_entries, positions, reports, reconciliation_cases |
| Events it produces | ledger.posted/v1, reconcile.exception/v1 |
| Events it consumes | trade.fill/v1, import.trade/v1 |

## Failure behaviour

Entries are never edited; corrections are new entries. An open reconciliation exception blocks new exposure on the account.

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_ledger.main:app --reload --port 8000
uv run pytest services/ledger
```
