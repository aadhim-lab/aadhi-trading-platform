-- Comparing a finished order with the books (V3-27.05).
--
-- orders holds what the ledger needs of each order it has been told about: its decision, its
-- final state and the quantity the order manager says was filled. order_reconciliations is
-- every finding, RECONCILED or EXCEPTION; a finding is never changed, a new one is added.

CREATE TABLE ledger.orders (
  tenant_id    text     NOT NULL,
  order_id     text     NOT NULL,
  account_id   text     NOT NULL,
  decision_id  text,
  final        boolean  NOT NULL DEFAULT false,
  outcome      text     CHECK (outcome IN ('RECONCILED', 'EXCEPTION')),
  record       jsonb    NOT NULL,
  PRIMARY KEY (tenant_id, order_id)
);
CREATE INDEX orders_unreconciled ON ledger.orders (tenant_id, account_id)
  WHERE final AND decision_id IS NOT NULL AND outcome IS DISTINCT FROM 'RECONCILED';

CREATE TABLE ledger.order_reconciliations (
  tenant_id          text  NOT NULL,
  reconciliation_id  text  NOT NULL,
  account_id         text  NOT NULL,
  order_id           text  NOT NULL,
  status             text  NOT NULL CHECK (status IN ('RECONCILED', 'EXCEPTION')),
  record             jsonb NOT NULL,
  PRIMARY KEY (tenant_id, reconciliation_id)
);
CREATE INDEX order_reconciliations_account
  ON ledger.order_reconciliations (tenant_id, account_id, reconciliation_id DESC);
CREATE INDEX order_reconciliations_order
  ON ledger.order_reconciliations (tenant_id, order_id, reconciliation_id DESC);
CREATE TRIGGER order_reconciliations_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger.order_reconciliations
  FOR EACH STATEMENT EXECUTE FUNCTION ledger.refuse_change();

DO $$
DECLARE
  tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['orders', 'order_reconciliations']
  LOOP
    EXECUTE format('ALTER TABLE ledger.%I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE ledger.%I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON ledger.%I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', tbl);
  END LOOP;
END
$$;
