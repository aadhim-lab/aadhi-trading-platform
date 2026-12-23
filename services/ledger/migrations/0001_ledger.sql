-- Ledger service schema (WP-07). Runs as svc_ledger in schema "ledger" (ADR 0005).
--
-- Every table is tenant-owned: tenant_id on every row and forced row-level security that
-- compares it with the tenant of the current transaction. With no tenant set, a query sees
-- nothing.
--
-- trades and ledger_entries are facts. A trigger refuses UPDATE, DELETE and TRUNCATE on
-- them, for the table owner too: a correction is a new trade and a reversing entry.
-- positions and trade_bookings are read models rebuilt from those facts.

CREATE TABLE ledger.accounts (
  tenant_id   text        NOT NULL,
  account_id  text        NOT NULL,
  record      jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, account_id)
);

CREATE TABLE ledger.inbox (
  tenant_id    text        NOT NULL,
  event_id     text        NOT NULL,
  event_type   text        NOT NULL,
  account_id   text        NOT NULL,
  status       text        NOT NULL CHECK (status IN ('APPLIED', 'IGNORED', 'PARKED')),
  reason       text,
  envelope     jsonb       NOT NULL,
  received_at  timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, event_id)
);

CREATE TABLE ledger.trades (
  tenant_id      text        NOT NULL,
  trade_id       text        NOT NULL,
  account_id     text        NOT NULL,
  instrument_id  text        NOT NULL,
  natural_key    text,
  executed_at    timestamptz NOT NULL,
  seq            bigint      GENERATED ALWAYS AS IDENTITY,
  record         jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, trade_id)
);
CREATE INDEX trades_by_instrument ON ledger.trades (tenant_id, account_id, instrument_id, seq);
-- A fill is unique by venue, account and the venue's execution ID.
CREATE UNIQUE INDEX trades_natural_key ON ledger.trades (tenant_id, account_id, natural_key)
  WHERE natural_key IS NOT NULL;

CREATE TABLE ledger.ledger_entries (
  tenant_id         text        NOT NULL,
  entry_id          text        NOT NULL,
  posting_group_id  text        NOT NULL,
  account_id        text        NOT NULL,
  ledger_account    text        NOT NULL,
  direction         text        NOT NULL CHECK (direction IN ('DEBIT', 'CREDIT')),
  amount            numeric     NOT NULL CHECK (amount > 0),
  currency          text        NOT NULL,
  seq               bigint      GENERATED ALWAYS AS IDENTITY,
  entry             jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, entry_id)
);
CREATE INDEX ledger_entries_by_account ON ledger.ledger_entries (tenant_id, account_id, seq DESC);
CREATE INDEX ledger_entries_by_group ON ledger.ledger_entries (tenant_id, posting_group_id, seq);

-- The balance rule, enforced by the database as well as by the service: when a transaction
-- commits, every posting group it wrote has equal debits and credits in every currency.
CREATE FUNCTION ledger.check_group_balances() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (
    SELECT 1 FROM ledger.ledger_entries
    WHERE tenant_id = NEW.tenant_id AND posting_group_id = NEW.posting_group_id
    GROUP BY currency
    HAVING sum(CASE WHEN direction = 'DEBIT' THEN amount ELSE -amount END) <> 0
  ) THEN
    RAISE EXCEPTION 'posting group % does not balance', NEW.posting_group_id;
  END IF;
  RETURN NULL;
END
$$;
CREATE CONSTRAINT TRIGGER ledger_entries_balanced
  AFTER INSERT ON ledger.ledger_entries
  DEFERRABLE INITIALLY DEFERRED
  FOR EACH ROW EXECUTE FUNCTION ledger.check_group_balances();

CREATE FUNCTION ledger.refuse_change() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END
$$;
CREATE TRIGGER ledger_entries_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger.ledger_entries
  FOR EACH STATEMENT EXECUTE FUNCTION ledger.refuse_change();
CREATE TRIGGER trades_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger.trades
  FOR EACH STATEMENT EXECUTE FUNCTION ledger.refuse_change();

CREATE TABLE ledger.trade_bookings (
  tenant_id         text NOT NULL,
  account_id        text NOT NULL,
  instrument_id     text NOT NULL,
  trade_id          text NOT NULL,
  posting_group_id  text NOT NULL,
  digest            text NOT NULL,
  PRIMARY KEY (tenant_id, trade_id)
);
CREATE INDEX trade_bookings_by_instrument ON ledger.trade_bookings (tenant_id, account_id, instrument_id);

CREATE TABLE ledger.positions (
  tenant_id      text  NOT NULL,
  account_id     text  NOT NULL,
  instrument_id  text  NOT NULL,
  record         jsonb NOT NULL,
  PRIMARY KEY (tenant_id, account_id, instrument_id)
);

CREATE TABLE ledger.reconciliation_cases (
  tenant_id        text        NOT NULL,
  case_id          text        NOT NULL,
  account_id       text        NOT NULL,
  status           text        NOT NULL CHECK (status IN ('OPEN', 'RESOLVED')),
  source_event_id  text,
  opened_at        timestamptz NOT NULL,
  record           jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, case_id)
);
CREATE INDEX reconciliation_cases_open ON ledger.reconciliation_cases (tenant_id, account_id)
  WHERE status = 'OPEN';

CREATE TABLE ledger.event_sequences (
  tenant_id      text   NOT NULL,
  partition_key  text   NOT NULL,
  last           bigint NOT NULL,
  PRIMARY KEY (tenant_id, partition_key)
);

-- Written in the same transaction as the postings (ADR 0007); a relay publishes and marks it.
CREATE TABLE ledger.outbox (
  tenant_id     text        NOT NULL,
  event_id      text        NOT NULL,
  seq           bigint      GENERATED ALWAYS AS IDENTITY,
  envelope      jsonb       NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  published_at  timestamptz,
  PRIMARY KEY (tenant_id, event_id)
);
CREATE INDEX outbox_unpublished ON ledger.outbox (seq) WHERE published_at IS NULL;

CREATE TABLE ledger.reports (
  tenant_id        text        NOT NULL,
  report_id        text        NOT NULL,
  idempotency_key  text        NOT NULL,
  created_at       timestamptz NOT NULL,
  record           jsonb       NOT NULL,
  content          bytea       NOT NULL,
  PRIMARY KEY (tenant_id, report_id),
  UNIQUE (tenant_id, idempotency_key)
);

DO $$
DECLARE
  tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['accounts','inbox','trades','ledger_entries','trade_bookings','positions',
                             'reconciliation_cases','event_sequences','outbox','reports']
  LOOP
    EXECUTE format('ALTER TABLE ledger.%I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE ledger.%I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON ledger.%I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', tbl);
  END LOOP;
END
$$;
