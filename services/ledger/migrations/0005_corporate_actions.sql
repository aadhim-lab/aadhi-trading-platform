-- Corporate actions the data service announced for a workspace (splits, bonus issues,
-- dividends). The ledger applies them when it books the instrument's trades. A removed
-- action stays, marked, so that a late copy of its recording does not bring it back.

CREATE TABLE ledger.corporate_actions (
  tenant_id            text     NOT NULL,
  corporate_action_id  text     NOT NULL,
  instrument_id        text     NOT NULL,
  removed              boolean  NOT NULL DEFAULT false,
  record               jsonb    NOT NULL,
  PRIMARY KEY (tenant_id, corporate_action_id)
);
CREATE INDEX corporate_actions_instrument
  ON ledger.corporate_actions (tenant_id, instrument_id) WHERE NOT removed;

ALTER TABLE ledger.corporate_actions ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledger.corporate_actions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON ledger.corporate_actions
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
