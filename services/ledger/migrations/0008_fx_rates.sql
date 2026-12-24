-- Currency conversion rates (V3-12.04), recorded per account by a person with the account.
--
-- The platform has no licensed currency feed. A rate says where it came from (SIMULATED or
-- USER_PROVIDED) and is used only to value its own account. A row is never changed: a later
-- record for the same time takes its place when rates are looked up.

CREATE TABLE ledger.fx_rates (
  tenant_id        text        NOT NULL,
  fx_rate_id       text        NOT NULL,
  account_id       text        NOT NULL,
  from_currency    text        NOT NULL,
  to_currency      text        NOT NULL,
  as_of            timestamptz NOT NULL,
  idempotency_key  text        NOT NULL,
  record           jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, fx_rate_id),
  UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX fx_rates_account ON ledger.fx_rates (tenant_id, account_id, fx_rate_id DESC);
CREATE TRIGGER fx_rates_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger.fx_rates
  FOR EACH STATEMENT EXECUTE FUNCTION ledger.refuse_change();

ALTER TABLE ledger.fx_rates ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledger.fx_rates FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON ledger.fx_rates
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
