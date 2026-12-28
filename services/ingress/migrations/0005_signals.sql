-- Signals from outside (V3-28.03, V3-28.07, ADR 0067): who may send them, with which keys, and
-- every signed message that was received with what came of it.
CREATE TABLE signal_sources (
  tenant_id  text        NOT NULL,
  source_id  text        NOT NULL,
  account_id text        NOT NULL,
  name       text        NOT NULL,
  scope      jsonb       NOT NULL,
  created_by text        NOT NULL,
  created_at timestamptz NOT NULL,
  revoked_at timestamptz,
  PRIMARY KEY (tenant_id, source_id)
);

-- Public keys only. A key belongs to one source for good, in any workspace, so that a message
-- can never be taken for one of another.
CREATE TABLE signal_keys (
  tenant_id  text        NOT NULL,
  key_id     text        NOT NULL,
  source_id  text        NOT NULL,
  public_key text        NOT NULL UNIQUE,
  created_at timestamptz NOT NULL,
  ends_at    timestamptz,
  PRIMARY KEY (tenant_id, key_id),
  FOREIGN KEY (tenant_id, source_id) REFERENCES signal_sources (tenant_id, source_id)
);

CREATE TABLE signals (
  tenant_id      text        NOT NULL,
  signal_id      text        NOT NULL,
  source_id      text        NOT NULL,
  message_sha256 text        NOT NULL,
  external_id    text        NOT NULL,
  nonce          text        NOT NULL,
  -- True once it passed every check. Only then do its name and its nonce count as used.
  admitted       boolean     NOT NULL,
  -- False while VORO has not answered. The same message sent again goes on from there.
  settled        boolean     NOT NULL,
  message        jsonb       NOT NULL,
  receipt        jsonb       NOT NULL,
  received_at    timestamptz NOT NULL,
  seq            bigint      GENERATED ALWAYS AS IDENTITY,
  PRIMARY KEY (tenant_id, signal_id),
  UNIQUE (tenant_id, source_id, message_sha256),
  FOREIGN KEY (tenant_id, source_id) REFERENCES signal_sources (tenant_id, source_id)
);
CREATE UNIQUE INDEX signals_nonce ON signals (tenant_id, source_id, nonce) WHERE admitted;
CREATE UNIQUE INDEX signals_name ON signals (tenant_id, source_id, external_id) WHERE admitted;
CREATE INDEX signals_newest ON signals (tenant_id, source_id, seq DESC);
CREATE INDEX signals_rate ON signals (tenant_id, source_id, received_at);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['signal_sources','signal_keys','signals']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
END
$$;

-- A message says which key signed it and has no workspace yet. The gateway may read that one
-- key, to check the signature with it; everything after runs inside the key's own workspace.
CREATE POLICY signature_check ON signal_keys FOR SELECT
  USING (key_id = nullif(current_setting('app.signal_key', true), ''));
