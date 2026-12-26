-- Files of any broker (ADR 0058).

-- A corrected reading can be taken back, and then a trade returns to what it said before. The
-- unique key forbade that. The newest row of a business key is the trade as it stands, and
-- changes to one account are made one at a time, under a lock.
DO $$
DECLARE
  c text;
BEGIN
  FOR c IN SELECT conname FROM pg_constraint
           WHERE conrelid = 'trades'::regclass AND contype = 'u'
  LOOP
    EXECUTE format('ALTER TABLE trades DROP CONSTRAINT %I', c);
  END LOOP;
END
$$;

-- Which trade a row of a file stands for, where that trade was first added from another file.
-- Without it, the row would be a new trade as soon as its trade number is no longer read.
CREATE TABLE row_trades (
  tenant_id    text NOT NULL,
  account_id   text NOT NULL,
  row_key      text NOT NULL,
  business_key text NOT NULL,
  PRIMARY KEY (tenant_id, account_id, row_key)
);
ALTER TABLE row_trades ENABLE ROW LEVEL SECURITY;
ALTER TABLE row_trades FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON row_trades
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
