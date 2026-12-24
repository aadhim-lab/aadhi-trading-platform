-- What the platform operator allowed one workspace beyond the default, such as prices that a
-- provider licenses for one person's own use (ADR 0044). No row means no permission.
-- A withdrawn row stays: what was made with the prices is still in the workspace, so it goes on
-- having one person.
CREATE TABLE workspace_permissions (
  tenant_id   text NOT NULL REFERENCES tenants (tenant_id),
  scope       text NOT NULL CHECK (scope IN ('marketdata:exchange-internal')),
  granted_at    timestamptz NOT NULL DEFAULT now(),
  withdrawn_at  timestamptz,
  PRIMARY KEY (tenant_id, scope)
);
ALTER TABLE workspace_permissions ENABLE ROW LEVEL SECURITY;
ALTER TABLE workspace_permissions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON workspace_permissions USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
