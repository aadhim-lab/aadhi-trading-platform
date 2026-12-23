-- Data service (coverage for imports). Runs as svc_data in schema "data".
-- Instruments a tenant registered from its own records. Tenant-owned: tenant_id on every
-- row and forced row-level security (ADR 0005), so one tenant's holdings never show up in
-- another tenant's instrument search.

CREATE TABLE provisional_instruments (
  tenant_id     text        NOT NULL,
  instrument_id text        NOT NULL,
  venue         text        NOT NULL,
  isin          text        NOT NULL,
  symbol        text        NOT NULL,
  instrument    jsonb       NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, instrument_id),
  UNIQUE (tenant_id, venue, isin)
);

ALTER TABLE provisional_instruments ENABLE ROW LEVEL SECURITY;
ALTER TABLE provisional_instruments FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON provisional_instruments
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
