-- Differences the ledger found between its books and what happened (V3-12.02). The ledger
-- announces each as `reconcile.exception/v1`. While an account has an OPEN case the engine
-- refuses new exposure in it; orders that only reduce a position still pass. A case only
-- ever moves from OPEN to RESOLVED: a late OPEN never reopens a resolved case.
CREATE TABLE reconciliation_cases (
  tenant_id    text NOT NULL,
  case_id      text NOT NULL,
  account_id   text NOT NULL,
  kind         text NOT NULL,
  status       text NOT NULL CHECK (status IN ('OPEN', 'RESOLVED')),
  event_id     text NOT NULL,
  opened_at    timestamptz NOT NULL,
  received_at  timestamptz NOT NULL,
  resolved_at  timestamptz,
  PRIMARY KEY (tenant_id, case_id),
  CHECK ((status = 'RESOLVED') = (resolved_at IS NOT NULL))
);
CREATE INDEX reconciliation_cases_open ON reconciliation_cases (tenant_id, account_id)
  WHERE status = 'OPEN';

ALTER TABLE reconciliation_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE reconciliation_cases FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON reconciliation_cases
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
