-- Budgets for parts of an account's exposure (V3-11.04): one venue, one kind of market, one
-- currency, one strategy, and the positions that move together.

-- Where a position belongs, as the data service said when risk last decided on the
-- instrument. NULL is "not known", and such a position counts in every venue and every kind
-- of market until an order in it says otherwise.
ALTER TABLE positions ADD COLUMN venue text, ADD COLUMN asset_class text;
ALTER TABLE reservations ADD COLUMN asset_class text;

-- What each strategy version holds of an account's position, from the fills of its own
-- orders. An order placed by hand belongs to no strategy. When it is read it is never taken
-- as more than the account holds on the same side.
CREATE TABLE strategy_positions (
  tenant_id            text NOT NULL,
  account_id           text NOT NULL,
  strategy_version_id  text NOT NULL,
  instrument_id        text NOT NULL,
  quantity             numeric NOT NULL DEFAULT 0,
  updated_at           timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, account_id, strategy_version_id, instrument_id)
);
ALTER TABLE strategy_positions ENABLE ROW LEVEL SECURITY;
ALTER TABLE strategy_positions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON strategy_positions
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
