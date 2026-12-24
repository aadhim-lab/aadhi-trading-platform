-- Reached price alerts, the personal half of the bell (ADR 0026, 0028). user_id names the only
-- person who may see one, whatever role anyone else holds.
CREATE TABLE price_notices (
  notice_id        text PRIMARY KEY,
  tenant_id        text NOT NULL REFERENCES tenants (tenant_id),
  user_id          text NOT NULL,
  price_alert_id   text NOT NULL,
  instrument_id    text NOT NULL,
  title            text NOT NULL,
  detail           text NOT NULL,
  occurrences      integer NOT NULL DEFAULT 1 CHECK (occurrences > 0),
  first_at         timestamptz NOT NULL,
  last_at          timestamptz NOT NULL,
  acknowledged_at  timestamptz
);
CREATE UNIQUE INDEX price_notices_one_open ON price_notices (tenant_id, price_alert_id)
  WHERE acknowledged_at IS NULL;
CREATE INDEX price_notices_newest ON price_notices (tenant_id, user_id, notice_id DESC);
ALTER TABLE price_notices ENABLE ROW LEVEL SECURITY;
ALTER TABLE price_notices FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON price_notices USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
