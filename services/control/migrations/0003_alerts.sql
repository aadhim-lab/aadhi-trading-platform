-- Alerts inside the product: what needs a person's attention (ADR 0026).
CREATE TABLE alerts (
  alert_id         text PRIMARY KEY,
  tenant_id        text NOT NULL REFERENCES tenants (tenant_id),
  -- What makes two events the same alert: a halt, an order, or an account with the same
  -- reasons for a refusal.
  dedupe_key       text NOT NULL,
  kind             text NOT NULL CHECK (kind IN ('HALT', 'UNKNOWN_ORDER', 'RISK_REJECTED', 'STALE_DATA')),
  severity         text NOT NULL CHECK (severity IN ('WARNING', 'CRITICAL')),
  status           text NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'RESOLVED')),
  title            text NOT NULL,
  detail           text NOT NULL,
  reason_codes     text[] NOT NULL DEFAULT '{}',
  account_id       text,
  subject_type     text NOT NULL CHECK (subject_type IN ('HALT', 'ORDER', 'RISK_DECISION')),
  subject_id       text NOT NULL,
  -- Sequence of the last event applied, so a late or repeated one changes nothing.
  source_sequence  bigint NOT NULL,
  occurrences      integer NOT NULL DEFAULT 1 CHECK (occurrences > 0),
  first_at         timestamptz NOT NULL,
  last_at          timestamptz NOT NULL,
  resolved_at      timestamptz,
  acknowledged_at  timestamptz,
  acknowledged_by  text,
  CHECK ((status = 'RESOLVED') = (resolved_at IS NOT NULL)),
  CHECK ((acknowledged_at IS NULL) = (acknowledged_by IS NULL))
);
CREATE UNIQUE INDEX alerts_one_open ON alerts (tenant_id, dedupe_key) WHERE status = 'OPEN';
CREATE INDEX alerts_by_key ON alerts (tenant_id, dedupe_key, alert_id DESC);
CREATE INDEX alerts_newest ON alerts (tenant_id, alert_id DESC);

-- Refusals are counted, so a repeated delivery must be recognised. Kept for seven days.
CREATE TABLE alert_events_seen (
  tenant_id  text NOT NULL,
  event_id   text NOT NULL,
  seen_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, event_id)
);
CREATE INDEX alert_events_seen_age ON alert_events_seen (tenant_id, seen_at);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['alerts', 'alert_events_seen']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
END
$$;
