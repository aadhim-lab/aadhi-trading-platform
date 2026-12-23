-- How much each workspace uses, per day (ADR 0030). Counted from events, each event once.
CREATE TABLE usage_daily (
  tenant_id  text NOT NULL REFERENCES tenants (tenant_id),
  day        date NOT NULL,
  meter      text NOT NULL,
  quantity   bigint NOT NULL CHECK (quantity > 0),
  PRIMARY KEY (tenant_id, day, meter)
);
-- Kept for seven days, longer than any repeated delivery takes.
CREATE TABLE usage_events_seen (
  tenant_id  text NOT NULL,
  event_id   text NOT NULL,
  seen_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, event_id)
);
CREATE INDEX usage_events_seen_age ON usage_events_seen (tenant_id, seen_at);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['usage_daily', 'usage_events_seen']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
END
$$;
