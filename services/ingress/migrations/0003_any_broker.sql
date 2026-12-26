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

-- Which trade a row of a file stands for, which may have been added from another file, and the
-- name the row gave it: instrument, day in India and trade number. Without it, the row would be
-- a new trade as soon as its number is no longer read. When the trade goes by another name
-- since, a row of another file made another trade of it, and this row stands for none.
CREATE TABLE row_trades (
  tenant_id     text NOT NULL,
  account_id    text NOT NULL,
  row_key       text NOT NULL,
  business_key  text NOT NULL,
  instrument_id text NOT NULL,
  trade_day     text NOT NULL,
  trade_number  text,
  PRIMARY KEY (tenant_id, account_id, row_key)
);
CREATE INDEX row_trades_by_trade ON row_trades (tenant_id, account_id, business_key);
ALTER TABLE row_trades ENABLE ROW LEVEL SECURITY;
ALTER TABLE row_trades FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON row_trades
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
