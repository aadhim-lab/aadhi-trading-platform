-- Bots (WP-15, WP-16) in the order manager's schema. Runs as svc_oms.
--
-- bots holds one row per bot: what it runs (a frozen copy of the strategy version's
-- specification with its hash), where it stands, and its own book (cash, holdings, resting
-- orders and what the strategy remembers). bot_runs holds every pass: the plan is written
-- before any order is created, so a pass cut off half way is finished from the same plan and
-- never decided twice.

CREATE TABLE bots (
  tenant_id            text        NOT NULL,
  bot_id               text        PRIMARY KEY,
  account_id           text        NOT NULL,
  name                 text        NOT NULL,
  kind                 text        NOT NULL,
  strategy_id          text        NOT NULL,
  strategy_version_id  text        NOT NULL,
  spec                 jsonb       NOT NULL,
  spec_hash            text        NOT NULL,
  mandate_id           text        NOT NULL,
  instrument_ids       jsonb       NOT NULL,
  schedule             jsonb       NOT NULL,
  parameters           jsonb       NOT NULL,
  currency             text        NOT NULL,
  capital              numeric     NOT NULL CHECK (capital > 0),
  state                text        NOT NULL,
  state_reason         text,
  state_sequence       bigint      NOT NULL DEFAULT 0,
  book                 jsonb       NOT NULL,
  failures             integer     NOT NULL DEFAULT 0,
  last_heartbeat_at    timestamptz,
  last_decision_at     timestamptz,
  last_bar_at          timestamptz,
  next_run_at          timestamptz,
  idempotency_key      text        NOT NULL,
  request_hash         text        NOT NULL,
  created_by           text        NOT NULL,
  created_at           timestamptz NOT NULL,
  updated_at           timestamptz NOT NULL,
  UNIQUE (tenant_id, idempotency_key)
);
CREATE INDEX bots_by_account ON bots (tenant_id, account_id, bot_id DESC);
CREATE INDEX bots_due ON bots (next_run_at) WHERE state = 'RUNNING';

CREATE TABLE bot_runs (
  run_id     bigint      GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id  text        NOT NULL,
  bot_id     text        NOT NULL REFERENCES bots (bot_id),
  ran_at     timestamptz NOT NULL,
  bar_at     timestamptz,
  outcome    text        NOT NULL,
  summary    text        NOT NULL,
  plan       jsonb,
  order_ids  jsonb       NOT NULL DEFAULT '[]',
  alert      boolean     NOT NULL DEFAULT false
);
CREATE INDEX bot_runs_recent ON bot_runs (bot_id, run_id DESC);
-- A bot decides once on a candle.
CREATE UNIQUE INDEX bot_runs_one_decision ON bot_runs (bot_id, bar_at) WHERE plan IS NOT NULL;

DO $$
DECLARE
  tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['bots', 'bot_runs']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', tbl);
  END LOOP;
END
$$;

-- The scheduler has no tenant. It may see which bots are due, and nothing else; every pass
-- then runs inside the bot's own tenant.
CREATE POLICY worker_read ON bots FOR SELECT
  USING (current_setting('app.oms_worker', true) = 'on');
