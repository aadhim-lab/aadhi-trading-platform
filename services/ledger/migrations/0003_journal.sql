-- Journal notes (V3-29.06): what a person writes about an account or one of its trades.
--
-- journal_notes holds the current version of each note; a removed note stays, marked.
-- journal_note_revisions is the history: what the note said after every change and who
-- changed it. It is append-only, for the table owner too.

CREATE TABLE ledger.journal_notes (
  tenant_id        text     NOT NULL,
  note_id          text     NOT NULL,
  account_id       text     NOT NULL,
  idempotency_key  text     NOT NULL,
  trade_id         text,
  order_id         text,
  instrument_id    text,
  tags             text[]   NOT NULL DEFAULT '{}',
  version          integer  NOT NULL CHECK (version >= 1),
  deleted          boolean  NOT NULL DEFAULT false,
  record           jsonb    NOT NULL,
  PRIMARY KEY (tenant_id, note_id),
  UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX journal_notes_account ON ledger.journal_notes (tenant_id, account_id, note_id DESC)
  WHERE NOT deleted;
CREATE INDEX journal_notes_trade ON ledger.journal_notes (tenant_id, trade_id)
  WHERE trade_id IS NOT NULL AND NOT deleted;

CREATE TABLE ledger.journal_note_revisions (
  tenant_id  text        NOT NULL,
  note_id    text        NOT NULL,
  version    integer     NOT NULL,
  action     text        NOT NULL CHECK (action IN ('created', 'updated', 'deleted')),
  actor_id   text        NOT NULL,
  at         timestamptz NOT NULL,
  record     jsonb       NOT NULL,
  PRIMARY KEY (tenant_id, note_id, version)
);
CREATE TRIGGER journal_note_revisions_append_only
  BEFORE UPDATE OR DELETE OR TRUNCATE ON ledger.journal_note_revisions
  FOR EACH STATEMENT EXECUTE FUNCTION ledger.refuse_change();

DO $$
DECLARE tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['journal_notes','journal_note_revisions']
  LOOP
    EXECUTE format('ALTER TABLE ledger.%I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE ledger.%I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON ledger.%I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', tbl);
  END LOOP;
END
$$;
