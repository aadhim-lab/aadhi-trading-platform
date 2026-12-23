-- Passport service schema (WP-09). Runs as svc_passport in schema "passport" (ADR 0005).
--
-- passport_events is append-only: the service role may insert and read, never update or
-- delete, and a trigger refuses both even for the table owner. One decision's events are
-- numbered 0, 1, 2 ... with no gaps; decision_heads is the row that an append locks, so two
-- writers cannot both become event n.

CREATE TABLE IF NOT EXISTS passport.decision_heads (
  tenant_id      text    NOT NULL,
  decision_id    text    NOT NULL,
  next_sequence  integer NOT NULL CHECK (next_sequence >= 0),
  head_hash      text    CHECK (head_hash ~ '^[0-9a-f]{64}$'),
  PRIMARY KEY (tenant_id, decision_id)
);

CREATE TABLE IF NOT EXISTS passport.passport_events (
  tenant_id       text        NOT NULL,
  decision_id     text        NOT NULL,
  sequence        integer     NOT NULL CHECK (sequence >= 0),
  event_type      text        NOT NULL,
  event_time      timestamptz NOT NULL,
  knowledge_time  timestamptz NOT NULL,
  event_hash      text        NOT NULL CHECK (event_hash ~ '^[0-9a-f]{64}$'),
  previous_hash   text        CHECK (previous_hash ~ '^[0-9a-f]{64}$'),
  signing_key_id  text        NOT NULL,
  -- The signed event exactly as it is served. Stored as text, not jsonb, so the bytes that
  -- were signed are the bytes that are read back.
  event           text        NOT NULL,
  PRIMARY KEY (tenant_id, decision_id, sequence),
  UNIQUE (tenant_id, event_hash),
  CHECK ((sequence = 0) = (previous_hash IS NULL)),
  CHECK (event_time <= knowledge_time + interval '5 seconds')
);

CREATE TABLE IF NOT EXISTS passport.append_requests (
  tenant_id        text    NOT NULL,
  idempotency_key  text    NOT NULL,
  request_hash     text    NOT NULL,
  decision_id      text    NOT NULL,
  sequence         integer NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, idempotency_key),
  FOREIGN KEY (tenant_id, decision_id, sequence) REFERENCES passport.passport_events
);

-- Written in the same transaction as the event (ADR 0007); a relay publishes and marks it.
CREATE TABLE IF NOT EXISTS passport.outbox (
  outbox_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id     text        NOT NULL,
  decision_id   text        NOT NULL,
  sequence      integer     NOT NULL,
  envelope      text        NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  published_at  timestamptz,
  FOREIGN KEY (tenant_id, decision_id, sequence) REFERENCES passport.passport_events
);
CREATE INDEX IF NOT EXISTS outbox_unpublished ON passport.outbox (outbox_id) WHERE published_at IS NULL;

CREATE TABLE IF NOT EXISTS passport.exports (
  tenant_id        text        NOT NULL,
  export_id        text        NOT NULL,
  decision_id      text        NOT NULL,
  idempotency_key  text        NOT NULL,
  request_hash     text        NOT NULL,
  record           text        NOT NULL,
  created_by       text        NOT NULL,
  created_at       timestamptz NOT NULL,
  expires_at       timestamptz,
  PRIMARY KEY (tenant_id, export_id),
  UNIQUE (tenant_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS passport.export_files (
  tenant_id      text  NOT NULL,
  export_id      text  NOT NULL,
  export_format  text  NOT NULL CHECK (export_format IN ('JSON_MANIFEST', 'PDF', 'CSV')),
  media_type     text  NOT NULL,
  content        bytea NOT NULL,
  PRIMARY KEY (tenant_id, export_id, export_format),
  FOREIGN KEY (tenant_id, export_id) REFERENCES passport.exports ON DELETE CASCADE
);

-- Public key history. Not tenant data: every tenant's Passports are verified with it.
-- Private keys are never stored here.
CREATE TABLE IF NOT EXISTS passport.signing_keys (
  key_id      text        PRIMARY KEY,
  algorithm   text        NOT NULL CHECK (algorithm = 'Ed25519'),
  public_key  text        NOT NULL,
  valid_from  timestamptz NOT NULL,
  valid_to    timestamptz,
  status      text        NOT NULL CHECK (status IN ('ACTIVE', 'RETIRED', 'REVOKED'))
);
CREATE UNIQUE INDEX IF NOT EXISTS signing_keys_one_active ON passport.signing_keys ((true)) WHERE status = 'ACTIVE';

CREATE OR REPLACE FUNCTION passport.refuse_change() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'passport_events is append-only';
END
$$;

DROP TRIGGER IF EXISTS passport_events_append_only ON passport.passport_events;
CREATE TRIGGER passport_events_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON passport.passport_events
  FOR EACH STATEMENT EXECUTE FUNCTION passport.refuse_change();

DO $$
DECLARE
  tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['decision_heads','passport_events','append_requests','outbox','exports','export_files']
  LOOP
    EXECUTE format('ALTER TABLE passport.%I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE passport.%I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON passport.%I', tbl);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON passport.%I USING (tenant_id = shared.current_tenant_id()) WITH CHECK (tenant_id = shared.current_tenant_id())',
      tbl);
  END LOOP;
END
$$;
