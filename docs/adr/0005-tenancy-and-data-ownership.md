# 0005. Tenant from the token; one schema and role per service; row-level security

Status: Accepted, 23 December 2026

## Context

Version 3.0 sections 13.1 and 15.1 require that no client-supplied tenant overrides the
token, tenant-level row policies plus service checks, and separate workload identities.

## Decision

- **Tenant from the token only.** The control service issues short-lived access tokens with
  the claims in `AccessTokenClaims`. Services build a `Principal` from the verified token
  and take the tenant from nowhere else. The contract bundler refuses a `tenant_id`
  parameter or request-body field.
- **Fail closed.** A service with no token verifier installed answers 401 on every
  protected endpoint.
- **One schema and one role per service** in one PostgreSQL database for the beta
  (`platform/postgres/init`). A service's role can use only its own schema. Roles have no
  `BYPASSRLS`.
- **Row-level security on every tenant table.** Each has `tenant_id text not null` and a
  policy `tenant_id = shared.current_tenant_id()`. The service sets `app.tenant_id` from the
  principal at the start of each transaction (`SET LOCAL`). Unset means no rows.
- A record that belongs to another tenant is reported as not found, not as forbidden.
- WP-02 supplies the verifier and the shared database session helper that sets the tenant;
  every other service uses those and does not write its own.

## Consequences

- A missing `WHERE tenant_id` in one query cannot leak data, because the database refuses.
- Cross-tenant platform work (support, operations) needs explicit, audited break-glass
  paths; there is no superuser shortcut in application code.
- Before live trading the single database is split by trust level (risk, ledger and
  passport first), which the schema-per-service layout makes a move, not a redesign.
