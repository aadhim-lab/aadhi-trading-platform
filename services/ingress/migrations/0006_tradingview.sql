-- Alerts from TradingView (V3-28.03, ADR 0092). It cannot sign, so a source of this kind is known by
-- a secret address. Only the fingerprint of the secret is kept: nothing here could send an alert.
ALTER TABLE signal_sources
  ADD COLUMN kind text NOT NULL DEFAULT 'SIGNED_PROGRAM'
  CHECK (kind IN ('SIGNED_PROGRAM', 'TRADINGVIEW'));

CREATE TABLE signal_addresses (
  tenant_id    text        NOT NULL,
  source_id    text        NOT NULL,
  token_sha256 text        NOT NULL UNIQUE,
  created_at   timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, source_id),
  FOREIGN KEY (tenant_id, source_id) REFERENCES signal_sources (tenant_id, source_id)
);
ALTER TABLE signal_addresses ENABLE ROW LEVEL SECURITY;
ALTER TABLE signal_addresses FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON signal_addresses USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());

-- An alert has no workspace yet. The gateway may read the one row whose secret the sender knows;
-- everything after runs inside that row's own workspace.
CREATE POLICY address_check ON signal_addresses FOR SELECT
  USING (token_sha256 = nullif(current_setting('app.signal_address', true), ''));
