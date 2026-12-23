-- Cost analysis schema (WP-08). Runs as svc_tca in schema "tca" (ADR 0005).
--
-- Every table is tenant-owned: tenant_id on every row and forced row-level security that
-- compares it with the tenant of the current transaction. With no tenant set, a query sees
-- nothing.
--
-- analyses is a history. A calculation that differs from the current one is a new row; the
-- earlier row only stops being current. A trigger refuses any other change and any delete.

CREATE TABLE tca.inbox (
  tenant_id    text        NOT NULL,
  event_id     text        NOT NULL,
  event_type   text        NOT NULL,
  account_id   text        NOT NULL,
  received_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, event_id)
);

-- Events that could not be analysed yet (for example an instrument the list does not have).
-- Tried again with the next events of the account, and removed once applied.
CREATE TABLE tca.waiting (
  tenant_id    text        NOT NULL,
  event_id     text        NOT NULL,
  account_id   text        NOT NULL,
  seq          bigint      GENERATED ALWAYS AS IDENTITY,
  envelope     jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, event_id)
);
CREATE INDEX waiting_account ON tca.waiting (tenant_id, account_id, seq);

CREATE TABLE tca.executions (
  tenant_id      text        NOT NULL,
  trade_id       text        NOT NULL,
  account_id     text        NOT NULL,
  instrument_id  text        NOT NULL,
  trade_day      date        NOT NULL,
  imported       boolean     NOT NULL,
  order_id       text,
  record         jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, trade_id)
);
CREATE INDEX executions_day ON tca.executions (tenant_id, account_id, instrument_id, trade_day)
  WHERE imported;
CREATE INDEX executions_order ON tca.executions (tenant_id, order_id) WHERE order_id IS NOT NULL;

CREATE TABLE tca.orders (
  tenant_id  text   NOT NULL,
  order_id   text   NOT NULL,
  record     jsonb  NOT NULL,
  PRIMARY KEY (tenant_id, order_id)
);

CREATE TABLE tca.analyses (
  tenant_id    text        NOT NULL,
  tca_id       text        NOT NULL,
  subject_id   text        NOT NULL,
  account_id   text        NOT NULL,
  sort_at      timestamptz NOT NULL,
  is_current   boolean     NOT NULL DEFAULT true,
  record       jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, tca_id)
);
CREATE UNIQUE INDEX analyses_one_current ON tca.analyses (tenant_id, subject_id) WHERE is_current;
CREATE INDEX analyses_account ON tca.analyses (tenant_id, account_id, sort_at DESC) WHERE is_current;

CREATE FUNCTION tca.analyses_only_retire() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP <> 'UPDATE' THEN
    RAISE EXCEPTION 'cost analyses are never deleted';
  END IF;
  IF NOT OLD.is_current OR NEW.is_current
     OR (to_jsonb(NEW) - 'is_current') IS DISTINCT FROM (to_jsonb(OLD) - 'is_current') THEN
    RAISE EXCEPTION 'a cost analysis changes once, and only to stop being current';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER analyses_only_retire BEFORE UPDATE OR DELETE ON tca.analyses
  FOR EACH ROW EXECUTE FUNCTION tca.analyses_only_retire();
CREATE TRIGGER analyses_no_truncate BEFORE TRUNCATE ON tca.analyses
  FOR EACH STATEMENT EXECUTE FUNCTION tca.analyses_only_retire();

CREATE TABLE tca.event_sequences (
  tenant_id      text   NOT NULL,
  partition_key  text   NOT NULL,
  last           bigint NOT NULL,
  PRIMARY KEY (tenant_id, partition_key)
);

-- Written in the same transaction as the analysis (ADR 0007); a relay publishes and marks it.
CREATE TABLE tca.outbox (
  tenant_id     text        NOT NULL,
  event_id      text        NOT NULL,
  seq           bigint      GENERATED ALWAYS AS IDENTITY,
  envelope      jsonb       NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  published_at  timestamptz,
  PRIMARY KEY (tenant_id, event_id)
);
CREATE INDEX outbox_unpublished ON tca.outbox (seq) WHERE published_at IS NULL;

DO $$
DECLARE tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['inbox','waiting','executions','orders','analyses','event_sequences','outbox']
  LOOP
    EXECUTE format('ALTER TABLE tca.%I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE tca.%I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON tca.%I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', tbl);
  END LOOP;
END
$$;
