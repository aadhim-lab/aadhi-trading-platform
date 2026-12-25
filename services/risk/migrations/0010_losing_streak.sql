-- Trades that closed a position, one row for each order that closed something, for the limit
-- on losses in a row (V3-11.07, ADR 0052). An order filled in parts is one trade. What it
-- realised is before costs, as in positions and mandates.
CREATE TABLE closing_trades (
  tenant_id       text NOT NULL,
  reservation_id  text PRIMARY KEY REFERENCES reservations (reservation_id),
  account_id      text NOT NULL,
  realized        numeric NOT NULL,
  closed_at       timestamptz NOT NULL
);
CREATE INDEX closing_trades_recent
  ON closing_trades (tenant_id, account_id, closed_at DESC, reservation_id DESC);
ALTER TABLE closing_trades ENABLE ROW LEVEL SECURITY;
ALTER TABLE closing_trades FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON closing_trades
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());

ALTER TABLE limit_breaches DROP CONSTRAINT limit_breaches_limit_name_check;
ALTER TABLE limit_breaches ADD CONSTRAINT limit_breaches_limit_name_check
  CHECK (limit_name IN ('MAX_DAILY_LOSS', 'MAX_DRAWDOWN_PCT', 'MAX_LOSING_STREAK'));
