-- Duplicate-signal removal (Version 3.0 sections 6.18 and 9.16). Runs as svc_research.
--
-- A signal is named by its account, strategy version, instrument, side and the strategy's
-- own signal ID. The first submission of a signal owns it; a later submission of the same
-- signal is answered with the first one's candidate and starts no second decision.

CREATE TABLE IF NOT EXISTS voro_signals (
  tenant_id        text        NOT NULL,
  signal_key       text        NOT NULL,
  idempotency_key  text        NOT NULL,
  created_at       timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, signal_key),
  FOREIGN KEY (tenant_id, idempotency_key) REFERENCES voro_requests
);

ALTER TABLE voro_signals ENABLE ROW LEVEL SECURITY;
ALTER TABLE voro_signals FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON voro_signals;
CREATE POLICY tenant_isolation ON voro_signals
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
