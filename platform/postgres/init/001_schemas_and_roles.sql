-- One schema and one role per service (ADR 0005).
-- A service can use only its own schema, so no service can read or change another's data.
-- Roles are created without a password here; local development and the server setup
-- (WP-03) set credentials from their own secret store, never from this file.
--
-- Tenant isolation (ADR 0005): every tenant-owned table has a tenant_id column and row-level
-- security comparing it with the session setting app.tenant_id, which the service sets from
-- the verified token at the start of each transaction. The helper below is what policies use.

CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE SCHEMA IF NOT EXISTS shared;

CREATE OR REPLACE FUNCTION shared.current_tenant_id() RETURNS text
  LANGUAGE sql STABLE
  AS $$ SELECT nullif(current_setting('app.tenant_id', true), '') $$;

COMMENT ON FUNCTION shared.current_tenant_id() IS
  'Tenant of the current transaction. NULL when unset, so a policy comparing against it matches no rows (fail closed).';

DO $$
DECLARE
  svc text;
BEGIN
  FOREACH svc IN ARRAY ARRAY['control','data','ingress','ledger','tca','passport','research','replay','risk','oms','assistant']
  LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'svc_' || svc) THEN
      EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS', 'svc_' || svc);
    END IF;
    EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I AUTHORIZATION %I', svc, 'svc_' || svc);
    EXECUTE format('REVOKE ALL ON SCHEMA %I FROM PUBLIC', svc);
    EXECUTE format('ALTER ROLE %I SET search_path = %I, shared', 'svc_' || svc, svc);
    EXECUTE format('GRANT USAGE ON SCHEMA shared TO %I', 'svc_' || svc);
    EXECUTE format('GRANT EXECUTE ON FUNCTION shared.current_tenant_id() TO %I', 'svc_' || svc);
  END LOOP;
END
$$;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;
