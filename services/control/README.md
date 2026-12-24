# control service

Sign-in with MFA, tenants, memberships, roles, accounts, audit log and brand configuration.

| | |
|---|---|
| Work package | WP-02 |
| Lane | Platform |
| Contract | [`packages/contracts/openapi/control.yaml`](../../packages/contracts/openapi/control.yaml) |
| Database schema | `control` (own role `svc_control`; no other service reads or writes it) |
| Tables it owns | users, mfa_totp, recovery_codes, attempt_throttle, tenants, memberships, invitations, sessions, accounts, membership_accounts, audit_events, audit_heads, outbox, alerts, alert_events_seen, price_notices, account_notices, stream_tickets, usage_daily, usage_events_seen, product_consents, product_use |
| Events it produces | audit.recorded/v1, account.opened/v1 |
| Events it consumes | order.state/v1, trade.fill/v1, bot.state/v1, ledger.posted/v1, risk.decision/v1, risk.halt/v1, risk.limit/v1, market.alert.triggered/v1, market.alert.expired/v1, backtest.completed/v1, import.applied/v1 |

## Failure behaviour

Issues the access tokens every other service trusts. If it is down nobody can sign in; existing short-lived tokens keep working until they expire.

## Status

Built: every beta operation in the contract (42 of 42). Sign-in by invitation with mandatory
authenticator MFA, rotating refresh tokens, sessions, step-up, workspaces, members, roles
with separation of duties, account assignments, paper and import-only accounts, the
hash-chained audit trail, service tokens and audit ingestion for other services, alerts
([0026](../../docs/adr/0026-alerts-from-events-in-the-control-service.md)) and live updates
([0027](../../docs/adr/0027-live-updates-as-hints.md)), and counting opened screens for people
who allow it ([0038](../../docs/adr/0038-product-analytics-by-consent.md)).
Decisions: [`docs/adr/0012`](../../docs/adr/0012-sign-in-sessions-and-service-identity.md).

Not built yet: open sign-up, email verification, password reset by email, passkeys, SSO.

## For other services

```python
from aadhi_sdk import tokens
from aadhi_sdk.db import database_from_env

app = create_service("risk", routers=[...], token_verifier=tokens.verifier_from_env())
db = database_from_env("risk")
async with db.tenant(principal.tenant_id) as conn:
    ...  # row-level security applies
```

- `AADHI_AUTH_JWKS_URL` points at this service's `/v1/auth/jwks`.
- `tokens.ServiceTokenClient.from_env("risk")` gets the service's own token for a tenant
  (`AADHI_CONTROL_URL`, `AADHI_SERVICE_SECRET`); `tokens.require_service("oms")` guards an
  endpoint that only another service may call.
- `aadhi_sdk.db.migrate`, `aadhi_sdk.idempotency` and `aadhi_sdk.testing` (a throwaway
  PostgreSQL and signed test tokens) are shared; do not write your own.

## Configuration

| Variable | Meaning |
|---|---|
| `AADHI_DATABASE_URL` | Connection as `svc_control`. Without it every data endpoint answers 503. |
| `AADHI_CONTROL_SIGNING_KEY` or `_FILE` | Ed25519 private key (PEM). Required outside development. |
| `AADHI_CONTROL_RETIRED_KEYS` | JWKS of earlier public keys, during a rotation. |
| `AADHI_CONTROL_DATA_KEY` or `_FILE` | 32 bytes, base64. Encrypts authenticator secrets. Required outside development. |
| `AADHI_CONTROL_SERVICE_SECRET_HASHES` | JSON map of service name to the SHA-256 of its secret. |
| `AADHI_BRAND_FILE` | Path of `brand.json` when the repository layout is not present. |

## Run

```
make contracts
make dev-up
export AADHI_DATABASE_URL=postgresql://svc_control@localhost:5432/aadhi_quant
uv run python -m aadhi_control.cli migrate
uv run python -m aadhi_control.cli create-workspace --name "My workspace" --kind INDIVIDUAL --admin-email you@example.com
uv run uvicorn aadhi_control.main:app --reload --port 8000
uv run pytest services/control        # needs local PostgreSQL binaries (initdb, pg_ctl)
```
