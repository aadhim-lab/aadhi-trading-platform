# control service

Sign-in with MFA, tenants, memberships, roles, accounts, audit log and brand configuration.

| | |
|---|---|
| Work package | WP-02 |
| Lane | Platform |
| Contract | [`packages/contracts/openapi/control.yaml`](../../packages/contracts/openapi/control.yaml) |
| Database schema | `control` (own role `svc_control`; no other service reads or writes it) |
| Tables it will own | tenants, users, memberships, sessions, accounts, audit_events |
| Events it produces | audit.recorded/v1 |
| Events it consumes | (none) |

## Failure behaviour

Issues the access tokens every other service trusts. If it is down nobody can sign in; existing short-lived tokens keep working until they expire.

## Status

Foundation only: the service starts, answers `/healthz`, `/readyz` and `/version`, and
serves nothing else. `make conformance` lists the contract operations still to build.

## Run

```
make contracts
uv run uvicorn aadhi_control.main:app --reload --port 8000
uv run pytest services/control
```
