-- What each permission (mandate) holds in futures and options, from the fills of its own
-- orders (ADR 0080). A contract ends without an order, so what it realised then has to be
-- found from here and counted against the permission's largest loss. A person's order names
-- no permission and is not in here. Nothing is filled in for the past: until now no order
-- under a permission could be in a contract.
CREATE TABLE mandate_contracts (
  tenant_id      text NOT NULL,
  account_id     text NOT NULL,
  mandate_id     text NOT NULL REFERENCES mandates (mandate_id),
  instrument_id  text NOT NULL,
  asset_class    text NOT NULL CHECK (asset_class IN ('FUTURE', 'OPTION')),
  expiry         timestamptz NOT NULL,
  currency       text NOT NULL,
  multiplier     numeric NOT NULL,
  quantity       numeric NOT NULL DEFAULT 0,
  average_cost   numeric NOT NULL DEFAULT 0,
  updated_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, mandate_id, instrument_id)
);
ALTER TABLE mandate_contracts ENABLE ROW LEVEL SECURITY;
ALTER TABLE mandate_contracts FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON mandate_contracts
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
