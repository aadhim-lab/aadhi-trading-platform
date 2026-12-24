-- Splits and bonus issues someone recorded for their workspace (V3-01.12). The data service
-- announces each as `market.corporate_action.recorded/v1` and its removal as
-- `market.corporate_action.removed/v1`. From the start of the ex-date (UTC) risk counts the
-- position in the new shares, as the ledger does, so limits are checked on the number of
-- shares actually held. A removed action stays here, marked, so that a recording arriving
-- after its own removal changes nothing.
CREATE TABLE share_changes (
  tenant_id            text NOT NULL,
  corporate_action_id  text NOT NULL,
  instrument_id        text NOT NULL,
  effective_at         timestamptz NOT NULL,
  numerator            numeric NOT NULL CHECK (numerator >= 1),
  denominator          numeric NOT NULL CHECK (denominator >= 1),
  removed              boolean NOT NULL DEFAULT false,
  received_at          timestamptz NOT NULL,
  updated_at           timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, corporate_action_id)
);
CREATE INDEX share_changes_instrument ON share_changes (tenant_id, instrument_id, effective_at);

-- Every delivery is taken once, by the ID of its event.
CREATE TABLE share_change_events (
  tenant_id    text NOT NULL,
  event_id     text NOT NULL,
  received_at  timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, event_id)
);

ALTER TABLE share_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE share_changes FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON share_changes
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
ALTER TABLE share_change_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE share_change_events FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON share_change_events
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
