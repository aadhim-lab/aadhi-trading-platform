-- Activity outside the platform (V3-12.02): trades, cash movements and holding changes
-- that a venue statement shows and the books do not have.
--
-- One row per activity. activity_key recognises the same activity in a later statement, so
-- that it is reported once. Only the status changes, from OPEN to RESOLVED, when a later
-- statement shows that the books and the venue agree on it.

CREATE TABLE ledger.external_activity (
  tenant_id             text  NOT NULL,
  external_activity_id  text  NOT NULL,
  account_id            text  NOT NULL,
  activity_key          text  NOT NULL,
  status                text  NOT NULL CHECK (status IN ('OPEN', 'RESOLVED')),
  record                jsonb NOT NULL,
  PRIMARY KEY (tenant_id, external_activity_id),
  UNIQUE (tenant_id, account_id, activity_key)
);
CREATE INDEX external_activity_account
  ON ledger.external_activity (tenant_id, account_id, external_activity_id DESC);

ALTER TABLE ledger.external_activity ENABLE ROW LEVEL SECURITY;
ALTER TABLE ledger.external_activity FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON ledger.external_activity
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
