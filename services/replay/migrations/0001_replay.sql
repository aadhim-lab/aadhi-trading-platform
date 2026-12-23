-- Replay service schema (WP-11). Runs as svc_replay (ADR 0005).
--
-- replay_jobs holds each finished job with the idempotency key that asked for it.
-- outbox has the platform's usual shape: events written with the change they describe.

CREATE TABLE IF NOT EXISTS replay_jobs (
  tenant_id        text        NOT NULL,
  replay_id        text        NOT NULL,
  decision_id      text        NOT NULL,
  idempotency_key  text        NOT NULL,
  request_hash     text        NOT NULL,
  job              text        NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, replay_id),
  UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX IF NOT EXISTS replay_jobs_by_decision ON replay_jobs (tenant_id, decision_id);

CREATE TABLE IF NOT EXISTS outbox (
  event_id      text PRIMARY KEY,
  tenant_id     text NOT NULL,
  topic         text NOT NULL,
  envelope      jsonb NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  published_at  timestamptz
);
CREATE INDEX IF NOT EXISTS outbox_unpublished ON outbox (created_at) WHERE published_at IS NULL;

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['replay_jobs', 'outbox']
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
