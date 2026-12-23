-- control schema: identity, workspaces, sessions, accounts and the audit trail (WP-02).
--
-- Tenant tables carry tenant_id and row-level security that is FORCED, so it also binds
-- svc_control, the role that owns the tables. A transaction with no tenant set sees no
-- tenant rows (ADR 0005). Identity tables (users and their credentials) are not tenant
-- data: a person signs in before a tenant is known, so they are read by exact key only.

-- The user of the current transaction, set during sign-in only, so a person can find
-- their own membership before the tenant is known.
CREATE FUNCTION current_user_id() RETURNS text
  LANGUAGE sql STABLE
  AS $$ SELECT nullif(current_setting('app.user_id', true), '') $$;

CREATE FUNCTION refuse_change() RETURNS trigger
  LANGUAGE plpgsql
  AS $$ BEGIN RAISE EXCEPTION '% is append-only', TG_TABLE_NAME USING ERRCODE = 'restrict_violation'; END $$;

-- Identity -----------------------------------------------------------------------------------

CREATE TABLE users (
  user_id              text PRIMARY KEY,
  email                text NOT NULL UNIQUE CHECK (email = lower(email)),
  display_name         text NOT NULL,
  password_hash        text NOT NULL,
  status               text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'DISABLED')),
  created_at           timestamptz NOT NULL DEFAULT now(),
  password_changed_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE mfa_totp (
  user_id       text PRIMARY KEY REFERENCES users (user_id),
  secret_enc    bytea NOT NULL,
  status        text NOT NULL CHECK (status IN ('PENDING', 'ACTIVE')),
  last_step     bigint NOT NULL DEFAULT 0,
  created_at    timestamptz NOT NULL DEFAULT now(),
  confirmed_at  timestamptz
);

CREATE TABLE recovery_codes (
  user_id    text NOT NULL REFERENCES users (user_id),
  code_hash  text NOT NULL,
  used_at    timestamptz,
  PRIMARY KEY (user_id, code_hash)
);

-- Failed attempts per subject (a hash of the email, a user's second factor, a service).
CREATE TABLE attempt_throttle (
  subject_hash  text PRIMARY KEY,
  failures      integer NOT NULL DEFAULT 0,
  locked_until  timestamptz,
  updated_at    timestamptz NOT NULL DEFAULT now()
);

-- Workspaces ---------------------------------------------------------------------------------

CREATE TABLE tenants (
  tenant_id   text PRIMARY KEY,
  name        text NOT NULL,
  kind        text NOT NULL CHECK (kind IN ('INDIVIDUAL', 'ORGANIZATION')),
  status      text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'SUSPENDED')),
  created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE memberships (
  tenant_id  text NOT NULL REFERENCES tenants (tenant_id),
  user_id    text NOT NULL REFERENCES users (user_id),
  roles      text[] NOT NULL CHECK (cardinality(roles) > 0),
  status     text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'REMOVED')),
  joined_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, user_id)
);
-- One workspace per person in the beta. Dropping this index is what allows several.
CREATE UNIQUE INDEX memberships_one_active_per_user ON memberships (user_id) WHERE status = 'ACTIVE';

CREATE TABLE invitations (
  invitation_id     text PRIMARY KEY,
  tenant_id         text NOT NULL REFERENCES tenants (tenant_id),
  email             text NOT NULL CHECK (email = lower(email)),
  roles             text[] NOT NULL CHECK (cardinality(roles) > 0),
  token_hash        text NOT NULL,
  status            text NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'ACCEPTED', 'REVOKED')),
  created_by        text NOT NULL,
  created_at        timestamptz NOT NULL DEFAULT now(),
  expires_at        timestamptz NOT NULL,
  accepted_at       timestamptz,
  accepted_user_id  text
);
CREATE INDEX invitations_by_tenant ON invitations (tenant_id, created_at DESC);

CREATE TABLE sessions (
  session_id             text PRIMARY KEY,
  tenant_id              text NOT NULL REFERENCES tenants (tenant_id),
  user_id                text NOT NULL REFERENCES users (user_id),
  device_name            text,
  refresh_hash           text NOT NULL,
  previous_refresh_hash  text,
  created_at             timestamptz NOT NULL DEFAULT now(),
  last_used_at           timestamptz NOT NULL DEFAULT now(),
  idle_expires_at        timestamptz NOT NULL,
  absolute_expires_at    timestamptz NOT NULL,
  step_up_until          timestamptz,
  revoked_at             timestamptz,
  revoked_reason         text
);
CREATE INDEX sessions_by_user ON sessions (tenant_id, user_id, created_at DESC);

CREATE TABLE accounts (
  account_id            text PRIMARY KEY,
  tenant_id             text NOT NULL REFERENCES tenants (tenant_id),
  name                  text NOT NULL,
  kind                  text NOT NULL CHECK (kind IN ('PAPER', 'IMPORTED')),
  broker                text,
  base_currency         text NOT NULL,
  mode                  text NOT NULL CHECK (mode IN ('RESEARCH', 'PAPER')),
  simulated             boolean NOT NULL,
  status                text NOT NULL DEFAULT 'ACTIVE' CHECK (status IN ('ACTIVE', 'SUSPENDED', 'CLOSED')),
  starting_cash_amount  numeric,
  created_by            text NOT NULL,
  created_at            timestamptz NOT NULL DEFAULT now(),
  -- Only the simulated venue exists: a paper account is always simulated (rule 1).
  CHECK (kind <> 'PAPER' OR (simulated AND mode = 'PAPER')),
  CHECK (kind <> 'IMPORTED' OR (mode = 'RESEARCH' AND starting_cash_amount IS NULL))
);
CREATE UNIQUE INDEX accounts_name_per_tenant ON accounts (tenant_id, lower(name));

CREATE TABLE membership_accounts (
  tenant_id   text NOT NULL,
  user_id     text NOT NULL,
  account_id  text NOT NULL REFERENCES accounts (account_id),
  PRIMARY KEY (tenant_id, user_id, account_id),
  FOREIGN KEY (tenant_id, user_id) REFERENCES memberships (tenant_id, user_id)
);

-- Audit trail --------------------------------------------------------------------------------
-- One hash chain per tenant. `record` is the AuditEvent exactly as it is served; its
-- record_hash covers every other field including previous_hash.

CREATE TABLE audit_events (
  tenant_id    text NOT NULL REFERENCES tenants (tenant_id),
  seq          bigint NOT NULL,
  audit_id     text NOT NULL UNIQUE,
  action       text NOT NULL,
  occurred_at  timestamptz NOT NULL,
  record       jsonb NOT NULL,
  PRIMARY KEY (tenant_id, seq)
);
CREATE INDEX audit_events_by_action ON audit_events (tenant_id, action, seq DESC);
CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events
  FOR EACH ROW EXECUTE FUNCTION refuse_change();
CREATE TRIGGER audit_events_no_truncate BEFORE TRUNCATE ON audit_events
  FOR EACH STATEMENT EXECUTE FUNCTION refuse_change();

CREATE TABLE audit_heads (
  tenant_id    text PRIMARY KEY REFERENCES tenants (tenant_id),
  seq          bigint NOT NULL,
  record_hash  text
);

-- Events to publish, written in the same transaction as the change they describe.
CREATE TABLE outbox (
  event_id      text PRIMARY KEY,
  tenant_id     text NOT NULL,
  topic         text NOT NULL,
  envelope      jsonb NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  published_at  timestamptz
);
CREATE INDEX outbox_unpublished ON outbox (created_at) WHERE published_at IS NULL;

-- Row-level security -------------------------------------------------------------------------

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['tenants', 'memberships', 'invitations', 'sessions', 'accounts',
                           'membership_accounts', 'audit_events', 'audit_heads', 'outbox']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
END
$$;

-- During sign-in a person may read their own membership, and nothing else, before the
-- tenant is known. Writing still needs the tenant.
CREATE POLICY own_membership ON memberships FOR SELECT USING (user_id = current_user_id());
