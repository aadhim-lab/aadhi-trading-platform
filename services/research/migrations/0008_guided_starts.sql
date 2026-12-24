-- Guided starts: the amount and accepted loss a person gave, the limits derived from them,
-- every candidate that was tried and the outcome. Kept whether or not anything was named.

CREATE TABLE IF NOT EXISTS guided_starts (
  tenant_id        text        NOT NULL,
  guided_start_id  text        NOT NULL,
  created_by       text        NOT NULL,
  status           text        NOT NULL,
  record           text        NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, guided_start_id)
);

ALTER TABLE guided_starts ENABLE ROW LEVEL SECURITY;
ALTER TABLE guided_starts FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON guided_starts;
CREATE POLICY tenant_isolation ON guided_starts USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
