-- Locked evaluations: a plan registered and hashed before its single run on held-out data.
-- Every one is kept, also the ones that failed.

CREATE TABLE IF NOT EXISTS evaluations (
  tenant_id      text        NOT NULL,
  evaluation_id  text        NOT NULL,
  strategy_id    text,
  status         text        NOT NULL,
  record         text        NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, evaluation_id)
);
CREATE INDEX IF NOT EXISTS evaluations_by_strategy
  ON evaluations (tenant_id, strategy_id, evaluation_id DESC);

ALTER TABLE evaluations ENABLE ROW LEVEL SECURITY;
ALTER TABLE evaluations FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON evaluations;
CREATE POLICY tenant_isolation ON evaluations USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
