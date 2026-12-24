-- Governed changes of the cost model VORO prices with (Version 3.0 section 31.2). Runs as
-- svc_research.
--
-- model_changes: one row per proposed change of a venue's cost schedule version. Its
-- status moves only by a person's signed step: PROPOSED, CANARY, ACTIVE, or REJECTED or
-- ROLLED_BACK. A venue has at most one change that is proposed or in its canary.

CREATE TABLE IF NOT EXISTS model_changes (
  tenant_id        text        NOT NULL,
  model_change_id  text        NOT NULL,
  venue_id         text        NOT NULL,
  status           text        NOT NULL
    CHECK (status IN ('PROPOSED', 'CANARY', 'ACTIVE', 'REJECTED', 'ROLLED_BACK')),
  record           text        NOT NULL,
  created_at       timestamptz NOT NULL,
  promoted_at      timestamptz,
  PRIMARY KEY (tenant_id, model_change_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS model_changes_one_open
  ON model_changes (tenant_id, venue_id) WHERE status IN ('PROPOSED', 'CANARY');
CREATE INDEX IF NOT EXISTS model_changes_in_force
  ON model_changes (tenant_id, venue_id, promoted_at DESC) WHERE status IN ('CANARY', 'ACTIVE');

ALTER TABLE model_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE model_changes FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON model_changes;
CREATE POLICY tenant_isolation ON model_changes
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
