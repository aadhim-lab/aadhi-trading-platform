-- Comparing the books with a venue or broker statement (V3-12.02).
--
-- One row per comparison: the result with every difference found, and the statement as it
-- was given, so that a finding can be checked later. A row is never changed; a new
-- statement makes a new row.

CREATE TABLE ledger.statement_reconciliations (
  tenant_id                    text  NOT NULL,
  statement_reconciliation_id  text  NOT NULL,
  account_id                   text  NOT NULL,
  idempotency_key              text  NOT NULL,
  status                       text  NOT NULL CHECK (status IN ('RECONCILED', 'EXCEPTION')),
  record                       jsonb NOT NULL,
  PRIMARY KEY (tenant_id, statement_reconciliation_id),
  UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX statement_reconciliations_account
  ON ledger.statement_reconciliations (tenant_id, account_id, statement_reconciliation_id DESC);
CREATE TRIGGER statement_reconciliations_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger.statement_reconciliations
  FOR EACH STATEMENT EXECUTE FUNCTION ledger.refuse_change();

ALTER TABLE ledger.statement_reconciliations ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledger.statement_reconciliations FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON ledger.statement_reconciliations
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
