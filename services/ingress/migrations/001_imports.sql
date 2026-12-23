-- Ingress service tables (WP-05). Runs as svc_ingress in schema "ingress".
-- Every table is tenant-owned: tenant_id on every row and row-level security that compares
-- it with the tenant of the current transaction (shared.current_tenant_id(), ADR 0005).
-- FORCE makes the policy apply to the table owner too, so the service itself cannot read
-- across tenants even by mistake. With no tenant set, every query sees nothing.

CREATE TABLE imports (
  tenant_id      text        NOT NULL,
  import_id      text        NOT NULL,
  account_id     text        NOT NULL,
  source_sha256  text        NOT NULL,
  status         text        NOT NULL,
  created_by     text        NOT NULL,
  created_at     timestamptz NOT NULL,
  job            jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, import_id)
);
CREATE INDEX imports_by_source ON imports (tenant_id, account_id, source_sha256, created_at);

CREATE TABLE import_rows (
  tenant_id  text    NOT NULL,
  import_id  text    NOT NULL,
  source_row integer NOT NULL,
  payload    jsonb   NOT NULL,
  PRIMARY KEY (tenant_id, import_id, source_row),
  FOREIGN KEY (tenant_id, import_id) REFERENCES imports (tenant_id, import_id)
);

-- Append-only. A correction is a new row that names the trade it supersedes.
CREATE TABLE trades (
  tenant_id    text        NOT NULL,
  trade_id     text        NOT NULL,
  account_id   text        NOT NULL,
  business_key text        NOT NULL,
  row_sha256   text        NOT NULL,
  recorded_at  timestamptz NOT NULL DEFAULT now(),
  seq          bigint      GENERATED ALWAYS AS IDENTITY,
  trade        jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, trade_id),
  UNIQUE (tenant_id, account_id, business_key, row_sha256)
);
CREATE INDEX trades_by_key ON trades (tenant_id, account_id, business_key, seq);

CREATE TABLE idempotency_keys (
  tenant_id   text        NOT NULL,
  key         text        NOT NULL,
  fingerprint text        NOT NULL,
  import_id   text        NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, key)
);

CREATE TABLE event_sequences (
  tenant_id     text   NOT NULL,
  partition_key text   NOT NULL,
  last          bigint NOT NULL,
  PRIMARY KEY (tenant_id, partition_key)
);

-- Events are written here in the same transaction as the change they describe and are
-- published from here (ADR 0007).
CREATE TABLE outbox (
  tenant_id    text        NOT NULL,
  event_id     text        NOT NULL,
  seq          bigint      GENERATED ALWAYS AS IDENTITY,
  envelope     jsonb       NOT NULL,
  published_at timestamptz,
  PRIMARY KEY (tenant_id, event_id)
);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['imports','import_rows','trades','idempotency_keys','event_sequences','outbox']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
END
$$;
