-- A file announced before it is uploaded. The row is removed when its import is stored, and at
-- the next announcement in the workspace once it has ended. The token itself is not kept.
CREATE TABLE upload_sessions (
  tenant_id    text        NOT NULL,
  token_sha256 text        NOT NULL,
  account_id   text        NOT NULL,
  source       text        NOT NULL,
  file_sha256  text        NOT NULL,
  file_bytes   bigint      NOT NULL,
  created_by   text        NOT NULL,
  expires_at   timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, token_sha256)
);
ALTER TABLE upload_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE upload_sessions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON upload_sessions
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
