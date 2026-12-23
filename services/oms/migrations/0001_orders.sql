-- Order manager (WP-13): orders, fills, the follow-up queue and the event outbox.
-- Every table carries tenant_id and row-level security. Money and quantities are numeric.

CREATE TABLE orders (
  tenant_id            text NOT NULL,
  order_id             text PRIMARY KEY,
  account_id           text NOT NULL,
  client_order_id      text NOT NULL,
  request_hash         text NOT NULL,
  state                text NOT NULL,
  state_sequence       integer NOT NULL DEFAULT 0,
  intent               jsonb NOT NULL,
  intent_hash          text NOT NULL,
  decision_id          text NOT NULL,
  risk_decision_id     text,
  reservation_id       text,
  reason_codes         jsonb NOT NULL DEFAULT '[]',
  quantity             numeric NOT NULL CHECK (quantity > 0),
  filled_quantity      numeric NOT NULL DEFAULT 0 CHECK (filled_quantity >= 0),
  filled_value         numeric NOT NULL DEFAULT 0,
  currency             text,
  venue                text NOT NULL,
  venue_order_id       text,
  replaces_order_id    text,
  replaced_by_order_id text,
  cancel_requested     boolean NOT NULL DEFAULT false,
  created_at           timestamptz NOT NULL,
  updated_at           timestamptz NOT NULL,
  CHECK (filled_quantity <= quantity),
  UNIQUE (tenant_id, account_id, client_order_id)
);
CREATE INDEX orders_by_account ON orders (tenant_id, account_id, order_id DESC);
CREATE INDEX orders_open ON orders (tenant_id, state)
  WHERE state NOT IN ('FILLED', 'CANCELED', 'REJECTED', 'EXPIRED', 'RISK_REJECTED');

-- One row per execution. The unique key is what makes a fill delivered twice count once.
CREATE TABLE fills (
  tenant_id           text NOT NULL,
  fill_id             text PRIMARY KEY,
  order_id            text NOT NULL REFERENCES orders (order_id),
  account_id          text NOT NULL,
  venue               text NOT NULL,
  venue_execution_id  text NOT NULL,
  quantity            numeric NOT NULL CHECK (quantity > 0),
  price               numeric NOT NULL CHECK (price > 0),
  fill                jsonb NOT NULL,
  executed_at         timestamptz NOT NULL,
  UNIQUE (tenant_id, venue, account_id, venue_execution_id)
);
CREATE INDEX fills_by_order ON fills (order_id, executed_at, venue_execution_id);

-- Things that must still be told to the risk service or the Passport, written in the same
-- transaction as the change they report and worked off in order, per order.
CREATE TABLE follow_ups (
  follow_up_id  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id     text NOT NULL,
  order_id      text NOT NULL REFERENCES orders (order_id),
  kind          text NOT NULL CHECK (kind IN ('RISK', 'PASSPORT')),
  action        text NOT NULL,
  payload       jsonb NOT NULL,
  attempts      integer NOT NULL DEFAULT 0,
  last_error    text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  done_at       timestamptz
);
CREATE INDEX follow_ups_pending ON follow_ups (tenant_id, order_id, follow_up_id) WHERE done_at IS NULL;

CREATE TABLE outbox (
  outbox_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  event_id      text NOT NULL UNIQUE,
  tenant_id     text NOT NULL,
  topic         text NOT NULL,
  envelope      jsonb NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  published_at  timestamptz
);
CREATE INDEX outbox_unpublished ON outbox (outbox_id) WHERE published_at IS NULL;

DO $$
DECLARE
  tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['orders', 'fills', 'follow_ups', 'outbox']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', tbl);
  END LOOP;
END
$$;

-- The background worker has to find which tenants have work waiting. With the transaction
-- setting app.oms_worker on it may read orders and follow-ups across tenants, and nothing
-- else: it cannot write, and every change it makes is made in a tenant's own transaction.
CREATE POLICY worker_read ON orders FOR SELECT
  USING (current_setting('app.oms_worker', true) = 'on');
CREATE POLICY worker_read ON follow_ups FOR SELECT
  USING (current_setting('app.oms_worker', true) = 'on');

-- The outbox relay may read undelivered rows across tenants and mark rows published, and
-- nothing else. The block below is aadhi_sdk.outbox.RELAY_ACCESS_SQL.
DROP POLICY IF EXISTS outbox_relay_read ON outbox;
CREATE POLICY outbox_relay_read ON outbox FOR SELECT
  USING (current_setting('app.outbox_relay', true) = 'on');
DROP POLICY IF EXISTS outbox_relay_mark ON outbox;
CREATE POLICY outbox_relay_mark ON outbox FOR UPDATE
  USING (current_setting('app.outbox_relay', true) = 'on')
  WITH CHECK (current_setting('app.outbox_relay', true) = 'on');

CREATE OR REPLACE FUNCTION outbox_only_mark_published() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.published_at IS NOT NULL
     OR NEW.published_at IS NULL
     OR (to_jsonb(NEW) - 'published_at') IS DISTINCT FROM (to_jsonb(OLD) - 'published_at') THEN
    RAISE EXCEPTION 'an outbox row changes once, and only to be marked published';
  END IF;
  RETURN NEW;
END
$$;
DROP TRIGGER IF EXISTS outbox_only_mark_published ON outbox;
CREATE TRIGGER outbox_only_mark_published
  BEFORE UPDATE ON outbox FOR EACH ROW EXECUTE FUNCTION outbox_only_mark_published();
