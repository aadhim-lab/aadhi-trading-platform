-- Trades placed outside the platform and imported from a broker's file (V3-01.12). Risk
-- counts them in the positions its limits are checked on. A trade is applied once, by its
-- trade ID and by the ID of the event that carried it.
--   COUNTED   in the position
--   PARKED    not counted yet: the instrument's terms are not known. New exposure in the
--             account is refused until it is counted.
--   REVERSED  was counted, then corrected by a later trade and taken out again
--   VOID      corrected before it was ever counted, or corrected before it arrived
CREATE TABLE external_trades (
  tenant_id      text NOT NULL,
  trade_id       text NOT NULL,
  event_id       text,
  account_id     text NOT NULL,
  instrument_id  text,
  side           text CHECK (side IN ('BUY', 'SELL')),
  quantity       numeric CHECK (quantity > 0),
  price          numeric CHECK (price > 0),
  currency       text,
  multiplier     numeric,
  executed_at    timestamptz,
  supersedes     text,
  status         text NOT NULL CHECK (status IN ('COUNTED', 'PARKED', 'REVERSED', 'VOID')),
  park_reason    text,
  received_at    timestamptz NOT NULL,
  updated_at     timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, trade_id)
);
CREATE UNIQUE INDEX external_trades_event ON external_trades (tenant_id, event_id);
CREATE INDEX external_trades_parked ON external_trades (tenant_id, account_id) WHERE status = 'PARKED';

ALTER TABLE external_trades ENABLE ROW LEVEL SECURITY;
ALTER TABLE external_trades FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON external_trades
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
-- The retry of parked trades has no tenant. It may see which tenants have parked trades,
-- and nothing else; each is then retried inside its own tenant.
CREATE POLICY parked_retry_read ON external_trades FOR SELECT
  USING (current_setting('app.risk_parked', true) = 'on' AND status = 'PARKED');
