-- VORO (WP-10) in the research service's schema. Runs as svc_research (ADR 0005).
--
-- voro_requests remembers the draft of a submission by its idempotency key, so a retry
-- after a failure continues the same decision. voro_candidates holds the finished evidence.
-- outbox has the platform's usual shape: events written with the change they describe.

CREATE TABLE IF NOT EXISTS voro_requests (
  tenant_id        text        NOT NULL,
  idempotency_key  text        NOT NULL,
  request_hash     text        NOT NULL,
  draft            text        NOT NULL,
  completed        boolean     NOT NULL DEFAULT false,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS voro_candidates (
  tenant_id      text        NOT NULL,
  candidate_id   text        NOT NULL,
  decision_id    text        NOT NULL,
  account_scope  text        NOT NULL,
  decision_code  text        NOT NULL,
  record         text        NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, candidate_id),
  UNIQUE (tenant_id, decision_id)
);
CREATE INDEX IF NOT EXISTS voro_candidates_by_account
  ON voro_candidates (tenant_id, account_scope, candidate_id DESC);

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
  FOREACH t IN ARRAY ARRAY['voro_requests', 'voro_candidates', 'outbox']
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
