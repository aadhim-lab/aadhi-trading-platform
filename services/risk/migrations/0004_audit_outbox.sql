-- Audit records waiting to reach the audit trail of the control service (V3-15.02,
-- V3-06.15). A record is written in the transaction of the change it describes, so the two
-- are stored together or not at all, and delivered afterwards. An outage of the audit
-- store delays a record; it never loses one and never holds up the change.
CREATE TABLE audit_outbox (
  audit_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id     text NOT NULL,
  draft         jsonb NOT NULL,
  created_at    timestamptz NOT NULL,
  delivered_at  timestamptz,
  attempts      integer NOT NULL DEFAULT 0,
  next_try_at   timestamptz,
  last_error    text
);
CREATE INDEX audit_outbox_waiting ON audit_outbox (audit_id) WHERE delivered_at IS NULL;

ALTER TABLE audit_outbox ENABLE ROW LEVEL SECURITY;
ALTER TABLE audit_outbox FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON audit_outbox
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
-- The deliverer has no tenant. It may see which records wait, and nothing else; each is
-- then delivered and marked inside its own tenant.
CREATE POLICY audit_deliverer_read ON audit_outbox FOR SELECT
  USING (current_setting('app.risk_audit', true) = 'on');
