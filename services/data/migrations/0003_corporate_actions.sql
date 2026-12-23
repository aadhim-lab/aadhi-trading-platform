-- Data service: corporate actions that people recorded from their own statements. They
-- belong to the tenant (holdings are the tenant's), with tenant_id on every row and forced
-- row-level security (ADR 0005). recorded_by is the only person who may remove one.

CREATE TABLE corporate_actions (
  tenant_id           text        NOT NULL,
  corporate_action_id text        NOT NULL,
  instrument_id       text        NOT NULL,
  type                text        NOT NULL CHECK (type IN ('SPLIT', 'BONUS', 'DIVIDEND')),
  ex_date             date        NOT NULL,
  action              jsonb       NOT NULL,
  recorded_by         text        NOT NULL,
  idempotency_key     text        NOT NULL,
  recorded_at         timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, corporate_action_id),
  UNIQUE (tenant_id, instrument_id, type, ex_date),
  UNIQUE (tenant_id, recorded_by, idempotency_key)
);

-- Numbers the events of one partition key, so a consumer can tell their order.
CREATE TABLE event_sequences (
  tenant_id     text   NOT NULL,
  partition_key text   NOT NULL,
  last          bigint NOT NULL,
  PRIMARY KEY (tenant_id, partition_key)
);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['corporate_actions','event_sequences']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
END
$$;
