-- What each VORO decision was based on, frozen (V3-06.18, decision record 0054). Runs as
-- svc_research.
--
-- One row per distinct content: the inputs of a candidate, and the tested trades its forecast
-- was worked out from (shared by every signal that used the same trades). The key is the
-- SHA-256 of the content, and the database itself refuses a content that does not have it. The
-- table is append-only, for its owner too.

CREATE TABLE IF NOT EXISTS voro_frozen (
  tenant_id     text        NOT NULL,
  content_hash  text        NOT NULL,
  content       text        NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, content_hash),
  CHECK (content_hash = encode(sha256(convert_to(content, 'UTF8')), 'hex'))
);

CREATE OR REPLACE FUNCTION voro_frozen_never_changes() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'voro_frozen is append-only: what a decision was based on is never changed or removed';
END
$$;
DROP TRIGGER IF EXISTS voro_frozen_append_only ON voro_frozen;
CREATE TRIGGER voro_frozen_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON voro_frozen
  FOR EACH STATEMENT EXECUTE FUNCTION voro_frozen_never_changes();

ALTER TABLE voro_frozen ENABLE ROW LEVEL SECURITY;
ALTER TABLE voro_frozen FORCE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant_isolation ON voro_frozen;
CREATE POLICY tenant_isolation ON voro_frozen
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
