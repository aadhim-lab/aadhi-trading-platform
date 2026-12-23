-- Post-trade cost learning and the calibration registry (Version 3.0 sections 9.21 and
-- 28.11). Runs as svc_research.
--
-- cost_observations: one row per cost analysis of an executed order, holding what the
-- trade cost beside what VORO's cost model expects for it. It carries no account, order
-- or person. A revised analysis replaces the one it supersedes.
--
-- cost_calibrations: the registry. One immutable, versioned summary per venue, instrument
-- class, currency and window. Only its decision can be set, once.

CREATE TABLE IF NOT EXISTS cost_observations (
  tenant_id           text        NOT NULL,
  tca_id              text        NOT NULL,
  superseded          boolean     NOT NULL DEFAULT false,
  venue_id            text        NOT NULL,
  asset_class         text        NOT NULL,
  currency            text        NOT NULL,
  side                text        NOT NULL,
  turnover            numeric     NOT NULL,
  executed_at         timestamptz NOT NULL,
  cost_model_version  text,
  expected_explicit   numeric,
  actual_explicit     numeric,
  expected_slippage   numeric,
  actual_slippage     numeric,
  intended_quantity   numeric,
  executed_quantity   numeric     NOT NULL,
  simulated           boolean     NOT NULL,
  PRIMARY KEY (tenant_id, tca_id)
);
CREATE INDEX IF NOT EXISTS cost_observations_by_cohort
  ON cost_observations (tenant_id, venue_id, asset_class, currency, executed_at)
  WHERE NOT superseded;

CREATE TABLE IF NOT EXISTS cost_calibrations (
  tenant_id       text        NOT NULL,
  calibration_id  text        NOT NULL,
  venue_id        text        NOT NULL,
  asset_class     text        NOT NULL,
  currency        text        NOT NULL,
  version         integer     NOT NULL CHECK (version >= 1),
  status          text        NOT NULL CHECK (status IN ('PROPOSED', 'APPROVED', 'REJECTED')),
  record          text        NOT NULL,
  created_at      timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, calibration_id),
  UNIQUE (tenant_id, venue_id, asset_class, currency, version)
);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['cost_observations', 'cost_calibrations']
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
