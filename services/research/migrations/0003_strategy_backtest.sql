-- Strategies and backtests (WP-14) in the research service's schema. Runs as svc_research
-- (ADR 0005, ADR 0019).
--
-- research_requests remembers which record an idempotency key created. strategies holds a
-- strategy with all its versions; strategy_versions finds the strategy of a version.
-- backtests holds a run, and its equity curve and fills once it has finished. Events go to
-- the outbox of 0001_voro.sql in the same transaction as the result they describe.

CREATE TABLE IF NOT EXISTS research_requests (
  tenant_id        text        NOT NULL,
  idempotency_key  text        NOT NULL,
  request_hash     text        NOT NULL,
  record_id        text        NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS strategies (
  tenant_id    text        NOT NULL,
  strategy_id  text        NOT NULL,
  record       text        NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, strategy_id)
);

CREATE TABLE IF NOT EXISTS strategy_versions (
  tenant_id            text NOT NULL,
  strategy_version_id  text NOT NULL,
  strategy_id          text NOT NULL,
  PRIMARY KEY (tenant_id, strategy_version_id),
  FOREIGN KEY (tenant_id, strategy_id) REFERENCES strategies (tenant_id, strategy_id)
);

CREATE TABLE IF NOT EXISTS backtests (
  tenant_id    text        NOT NULL,
  backtest_id  text        NOT NULL,
  strategy_id  text,
  status       text        NOT NULL,
  record       text        NOT NULL,
  curve        text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, backtest_id)
);
CREATE INDEX IF NOT EXISTS backtests_by_strategy
  ON backtests (tenant_id, strategy_id, backtest_id DESC);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['research_requests', 'strategies', 'strategy_versions', 'backtests']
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
