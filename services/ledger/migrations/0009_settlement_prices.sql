-- What a future or option was settled at, day by day and at expiry, as the data service
-- stated it. The ledger books a future's daily difference and every contract's end against
-- these rows and never against a quote. A row is written once and never changed.

CREATE TABLE ledger.settlement_prices (
  tenant_id      text   NOT NULL,
  instrument_id  text   NOT NULL,
  trading_date   date   NOT NULL,
  kind           text   NOT NULL CHECK (kind IN ('DAILY', 'FINAL')),
  record         jsonb  NOT NULL,
  PRIMARY KEY (tenant_id, instrument_id, trading_date)
);

CREATE TRIGGER settlement_prices_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger.settlement_prices
  FOR EACH STATEMENT EXECUTE FUNCTION ledger.refuse_change();

ALTER TABLE ledger.settlement_prices ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledger.settlement_prices FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON ledger.settlement_prices
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
