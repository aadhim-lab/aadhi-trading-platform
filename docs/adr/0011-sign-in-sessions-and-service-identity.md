# 0011. Sign-in, sessions, roles, audit trail and service identity

Status: Accepted, 23 December 2026

## Context

Version 3.0 sections 3.1, 6, 13.1 and 15.1 require MFA, short-lived scoped tokens, role and
attribute checks on every request, separation of duties, a tamper-evident audit trail and a
separate identity per service. ADR 0005 left the verifier and the database helper to WP-02.
The owner handed the technical decisions to the build.

## Decision

**Tokens**
- Access tokens are JWTs signed with Ed25519 (`EdDSA`) by the control service, valid for
  10 minutes, audience `aadhi-api`. Public keys are served at `GET /v1/auth/jwks`; the key ID
  is derived from the key. Retired keys stay published until their tokens expire.
- Every service verifies with `aadhi_sdk.tokens.JwtTokenVerifier` (`verifier_from_env()`).
  It accepts one algorithm, checks issuer, audience and times, and fails closed: unknown key
  401, key set unreachable and nothing cached 503.
- A refresh token is opaque, single use and stored only as a hash. Each refresh rotates it;
  presenting an already-used one revokes the session. Sessions end after 14 idle days or 30
  days in total.
- The token ID is `<session_id>.<random>`. The control service checks the session on each of
  its own requests, so sign-out and removal take effect there at once. Other services trust
  a token until it expires, so a revoked session can still read for at most 10 minutes.

**Sign-in**
- The beta is by invitation. There is no open sign-up, because there is no email provider
  yet to prove that an address belongs to the person. An operator creates a workspace and
  its first invitation (`aadhi_control.cli create-workspace`); administrators invite the rest.
- MFA is mandatory. Password sign-in returns only an `mfa_token` (a JWT for another
  audience, refused by the API verifier). API tokens exist only after an authenticator code
  (TOTP, RFC 6238) or a single-use recovery code. Enrolment is refused once a factor exists,
  so a stolen password cannot replace it. A used time step is never accepted again.
- Passwords are hashed with Argon2id; at least 12 characters; common and self-derived
  passwords are refused. Wrong email and wrong password give the same answer in the same
  time. Five failures lock the subject for 1 minute, doubling to 15.
- Sensitive changes (roles, account assignments, removing a member, invitations, password)
  need step-up: a fresh authenticator code, valid for 5 minutes for that session.
- Authenticator secrets are encrypted with AES-256-GCM under a key from the secret store,
  bound to the user ID.
- The backend sets no cookies. The web app keeps tokens in httpOnly cookies on its own
  server; the mobile apps keep them in Keystore and Keychain.

**Workspaces, roles and accounts**
- A person belongs to one workspace in the beta (a unique index; removing it allows more).
- Role rules are in `aadhi_control.policy`: platform roles are never granted by a
  workspace; in an organization nobody holds a risk or compliance role together with a
  trading role; nobody changes their own roles; a personal workspace has one person.
- A token's `account_ids` are the accounts assigned to a person with a trading role.
  An administrator sees accounts but has no implicit ability to trade. `mode_ceiling` is
  `PAPER` with a trading role, else `RESEARCH`; it is never a live mode.
- A change to roles or assignments signs the person out, so it applies at their next sign-in.

**Database**
- `aadhi_sdk.db.Database` opens every transaction with the tenant set (`db.tenant(id)`) and
  refuses to start as a superuser or a role that bypasses row-level security.
- Row-level security is forced on every tenant table, so it binds the owning role too.
- Users and their credentials are identity data, not tenant data: a person signs in before
  a tenant is known. They are read by exact key only. During sign-in a person may read their
  own membership through a second policy keyed on `app.user_id`.
- Migrations are plain SQL files applied in order by `aadhi_sdk.db.migrate` with checksums.
- `aadhi_sdk.idempotency` stores results in the same transaction as the change.
- `aadhi_sdk.testing` starts a throwaway PostgreSQL for tests. Isolation is proven against a
  real database, never a stand-in.

**Audit trail**
- One hash chain per tenant, hashed with `aadhi_sdk.canonical`. Records are written in the
  same transaction as the change, with an `audit.recorded/v1` event in an outbox table.
- The table refuses UPDATE, DELETE and TRUNCATE. `GET /v1/audit/integrity` recomputes the
  chain and reports the first record that does not fit, including records removed from the end.
- Other services append through `POST /internal/v1/audit/events`, only for actions in their
  own namespace (`risk.` for the risk service).

**Service identity**
- Each service has its own secret. It exchanges it at `POST /internal/v1/service-tokens`
  for a 5-minute token for one tenant (`actor_type: SERVICE`, scope `service:<name>`, no
  roles). This request names a tenant, the one exception to "the tenant comes from the
  token": it is what creates the token, the caller is an authenticated platform service, and
  the receiving service still takes the tenant from a verified token.
- Internal paths are not routed from outside (WP-03). As a second lock, the control service
  answers 404 to an internal request that carries a proxy forwarding header.

## Consequences

- Open sign-up, email verification, password reset by email and passkeys wait for an email
  provider and are later work. Until then a lost second factor is reset by an operator
  (`reset-mfa`), which is audited.
- A workspace administrator can create an account for any email address in their own
  workspace. Email verification closes this before open sign-up.
- Someone with full database access can rewrite a whole chain. Anchoring chain heads
  outside the database (signed checkpoints) is required before live trading.
- The outbox is written but not yet relayed to the event bus; the relay comes with the
  server setup (WP-03) and needs its own database role.
- Per-address rate limits belong to the edge proxy (WP-03); the service limits per subject.
