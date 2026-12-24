-- What needs attention about an account: a loss limit that was reached (ADR 0026, V3-06.10).
CREATE TABLE account_notices (
  notice_id        text PRIMARY KEY,
  tenant_id        text NOT NULL REFERENCES tenants (tenant_id),
  account_id       text NOT NULL,
  -- What the notice is about: the ID of the breach.
  subject_id       text NOT NULL,
  -- Sequence of the last event applied, so a late or repeated one changes nothing.
  source_sequence  bigint NOT NULL,
  kind             text NOT NULL,
  title            text NOT NULL,
  detail           text NOT NULL,
  first_at         timestamptz NOT NULL,
  resolved_at      timestamptz,
  acknowledged_at  timestamptz,
  acknowledged_by  text,
  UNIQUE (tenant_id, subject_id),
  CHECK ((acknowledged_at IS NULL) = (acknowledged_by IS NULL))
);
CREATE INDEX account_notices_newest ON account_notices (tenant_id, notice_id DESC);
ALTER TABLE account_notices ENABLE ROW LEVEL SECURITY;
ALTER TABLE account_notices FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON account_notices USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
