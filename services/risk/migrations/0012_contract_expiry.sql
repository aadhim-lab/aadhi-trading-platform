-- Futures and options end. Risk keeps each contract's end with its position and closes the
-- position at the market data service's final settlement price (ADR 0071).
ALTER TABLE positions ADD COLUMN expiry timestamptz;
ALTER TABLE reservations ADD COLUMN expiry timestamptz, ADD COLUMN underlying_instrument_id text;

-- One row for each position that was closed at its contract's end: what was held, the
-- price it was settled at and what that realised. A position is settled once.
CREATE TABLE contract_settlements (
  tenant_id      text NOT NULL,
  account_id     text NOT NULL,
  instrument_id  text NOT NULL,
  settled_at     timestamptz NOT NULL,
  quantity       numeric NOT NULL,
  price          numeric NOT NULL CHECK (price >= 0),
  currency       text NOT NULL,
  realized       numeric NOT NULL,
  data_source    text NOT NULL,
  applied_at     timestamptz NOT NULL,
  simulated      boolean NOT NULL DEFAULT true,
  PRIMARY KEY (tenant_id, account_id, instrument_id, settled_at)
);
ALTER TABLE contract_settlements ENABLE ROW LEVEL SECURITY;
ALTER TABLE contract_settlements FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON contract_settlements
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
