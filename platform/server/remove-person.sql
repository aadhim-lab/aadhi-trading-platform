-- Delete one person and their personal workspace from every service (ADR 0045). Run by
-- remove-person.sh as the database administrator, with the variable tenant. The person is
-- whoever belongs to that workspace at this moment. It may run again: what is gone already is simply not found.
--
-- Every table that holds a workspace's rows has a tenant_id (rule 6), so the list of tables
-- comes from the database itself and a new service is covered without a change here. The
-- append-only triggers protect records from the services; this is the one deliberate exception,
-- and only for a whole workspace of one person, whose trading was simulated.
\set ON_ERROR_STOP on
\pset format unaligned
\pset tuples_only on
BEGIN;
SELECT set_config('aadhi.tenant', :'tenant', true) \g /dev/null
SET LOCAL session_replication_role = replica;
CREATE TEMPORARY TABLE removed (rows bigint NOT NULL) ON COMMIT DROP;
DO $$
DECLARE
  tenant text := current_setting('aadhi.tenant');
  people text[];
  t record;
  n bigint;
  total bigint := 0;
BEGIN
  IF tenant = '' THEN
    RAISE EXCEPTION 'no workspace was named';
  END IF;
  IF (SELECT count(*) FROM control.memberships m WHERE m.tenant_id = tenant AND m.status = 'ACTIVE') > 1
     OR EXISTS (SELECT 1 FROM control.tenants x WHERE x.tenant_id = tenant AND x.kind <> 'INDIVIDUAL') THEN
    RAISE EXCEPTION 'this is not a personal workspace';
  END IF;
  people := ARRAY(SELECT m.user_id FROM control.memberships m
                  WHERE m.tenant_id = tenant AND m.status = 'ACTIVE');
  FOR t IN
    SELECT n.nspname, c.relname FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
    WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition
      AND EXISTS (SELECT 1 FROM pg_roles o WHERE o.rolname = 'svc_' || n.nspname)
  LOOP
    EXECUTE format('DELETE FROM %I.%I WHERE tenant_id = $1', t.nspname, t.relname) USING tenant;
    GET DIAGNOSTICS n = ROW_COUNT;
    total := total + n;
  END LOOP;
  DELETE FROM control.recovery_codes WHERE user_id = ANY (people);
  DELETE FROM control.mfa_totp WHERE user_id = ANY (people);
  DELETE FROM control.users WHERE user_id = ANY (people);
  GET DIAGNOSTICS n = ROW_COUNT;
  total := total + n;
  INSERT INTO removed VALUES (total);
END $$;
SELECT rows FROM removed;
COMMIT;
