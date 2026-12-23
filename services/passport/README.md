# passport service

Trade Decision Passport: hash-chained signed events, verification and export.

| | |
|---|---|
| Work package | WP-09 |
| Lane | Decisions |
| Contract | [`packages/contracts/openapi/passport.yaml`](../../packages/contracts/openapi/passport.yaml) |
| Database schema | `passport` (own role `svc_passport`; no other service reads or writes it) |
| Tables it will own | passport_events, signing_keys, exports |
| Events it produces | passport.event/v1 |
| Events it consumes | opportunity.candidate/v1, validation.attested/v1, risk.decision/v1, order.state/v1, trade.fill/v1 |

## Failure behaviour

Has its own signing identity and no path to an order. If a required event cannot be signed and stored, the intent is not released.

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_passport.main:app --reload --port 8000
uv run pytest services/passport
```
