-- Assistant service schema (WP-21). Runs as svc_assistant (ADR 0005, ADR 0025).
--
-- runs           every finished run with its sources and trace, and the idempotency key
--                that asked for it.
-- tenant_usage   one row per workspace and month: what was used and what is reserved for
--                calls in flight.
-- platform_spend one row per month for the whole platform: what outside models cost and
--                what is reserved. It names no tenant and holds nothing about one, so it
--                has no tenant_id; it is how the monthly budget is kept across workspaces.

CREATE TABLE IF NOT EXISTS runs (
  tenant_id        text        NOT NULL,
  run_id           text        NOT NULL,
  idempotency_key  text        NOT NULL,
  request_hash     text        NOT NULL,
  requested_by     text        NOT NULL,
  account_scope    text,
  created_at       timestamptz NOT NULL,
  run              jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, run_id),
  UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS runs_by_person ON runs (tenant_id, requested_by, created_at);

CREATE TABLE IF NOT EXISTS tenant_usage (
  tenant_id        text    NOT NULL,
  month            text    NOT NULL,
  runs             bigint  NOT NULL DEFAULT 0,
  input_tokens     bigint  NOT NULL DEFAULT 0,
  output_tokens    bigint  NOT NULL DEFAULT 0,
  reserved_tokens  bigint  NOT NULL DEFAULT 0,
  cost             numeric(20, 8) NOT NULL DEFAULT 0,
  PRIMARY KEY (tenant_id, month),
  CHECK (runs >= 0 AND input_tokens >= 0 AND output_tokens >= 0 AND reserved_tokens >= 0 AND cost >= 0)
);

CREATE TABLE IF NOT EXISTS platform_spend (
  month     text PRIMARY KEY,
  spent     numeric(20, 8) NOT NULL DEFAULT 0,
  reserved  numeric(20, 8) NOT NULL DEFAULT 0,
  CHECK (spent >= 0 AND reserved >= 0)
);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['runs', 'tenant_usage']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
END
$$;
