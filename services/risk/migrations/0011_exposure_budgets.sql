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

-- What strategies hold already, from the fills of their orders so far. A migration belongs to
-- no tenant, so row-level security would show it no rows and this would silently do nothing.
-- For these statements alone, inside the migration's transaction, the owner of the tables is
-- let past it; every row keeps the tenant it had.
ALTER TABLE reservations NO FORCE ROW LEVEL SECURITY;
ALTER TABLE reservation_fills NO FORCE ROW LEVEL SECURITY;
ALTER TABLE positions NO FORCE ROW LEVEL SECURITY;
ALTER TABLE share_changes NO FORCE ROW LEVEL SECURITY;
ALTER TABLE strategy_positions NO FORCE ROW LEVEL SECURITY;

-- After a split or bonus issue the old fills are in old shares and their sum means nothing.
-- There the strategy is taken to hold all the account does: too much, never too little.
INSERT INTO strategy_positions (tenant_id, account_id, strategy_version_id, instrument_id, quantity)
SELECT f.tenant_id, r.account_id, r.strategy_version_id, r.instrument_id,
       CASE WHEN EXISTS (
              SELECT 1 FROM share_changes c
               WHERE c.tenant_id = f.tenant_id AND c.instrument_id = r.instrument_id
                 AND NOT c.removed AND c.effective_at <= now())
            THEN coalesce(max(p.quantity), 0)
            ELSE sum(CASE WHEN r.side = 'BUY' THEN f.quantity ELSE -f.quantity END)
       END
  FROM reservation_fills f
  JOIN reservations r ON r.tenant_id = f.tenant_id AND r.reservation_id = f.reservation_id
  LEFT JOIN positions p ON p.tenant_id = f.tenant_id AND p.account_id = r.account_id
                       AND p.instrument_id = r.instrument_id
 WHERE r.strategy_version_id IS NOT NULL
 GROUP BY f.tenant_id, r.account_id, r.strategy_version_id, r.instrument_id;

ALTER TABLE reservations FORCE ROW LEVEL SECURITY;
ALTER TABLE reservation_fills FORCE ROW LEVEL SECURITY;
ALTER TABLE positions FORCE ROW LEVEL SECURITY;
ALTER TABLE share_changes FORCE ROW LEVEL SECURITY;
ALTER TABLE strategy_positions FORCE ROW LEVEL SECURITY;
