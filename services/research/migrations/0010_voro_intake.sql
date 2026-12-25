-- What came in for VORO and what became of it (Version 3.0 section 27.1, COMP-27.1). Runs as
-- svc_research.
--
-- One count per tenant, day (UTC), outcome and reason. RECEIVED is counted when an input
-- arrives, before anything can refuse it; ADMITTED in the transaction that stores the
-- candidate. RECEIVED is therefore the sum of the others plus what was cut off midway.

CREATE TABLE IF NOT EXISTS voro_intake (
  tenant_id  text   NOT NULL,
  day        date   NOT NULL,
  outcome    text   NOT NULL
             CHECK (outcome IN ('RECEIVED', 'ADMITTED', 'REPEATED', 'DUPLICATE', 'REFUSED')),
  reason     text   NOT NULL DEFAULT '',
  inputs     bigint NOT NULL CHECK (inputs > 0),
  PRIMARY KEY (tenant_id, day, outcome, reason),
  CHECK ((outcome = 'REFUSED') = (reason <> ''))
);

-- Whether a candidate is in the counts. Candidates from before there were counts are not, nor is
-- one that an older release stores beside this table while a new one is deployed or after a
-- rollback. They are added when the counts are read (voro/pgstore.py).
ALTER TABLE voro_candidates ADD COLUMN IF NOT EXISTS counted boolean NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS voro_candidates_uncounted ON voro_candidates (tenant_id) WHERE NOT counted;

ALTER TABLE voro_intake ENABLE ROW LEVEL SECURITY;
ALTER TABLE voro_intake FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON voro_intake;
CREATE POLICY tenant_isolation ON voro_intake
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
