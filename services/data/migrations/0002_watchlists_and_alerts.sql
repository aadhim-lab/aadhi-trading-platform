-- Data service: watchlists and price alerts. Both belong to one person inside one tenant.
-- tenant_id on every row and forced row-level security (ADR 0005); the owner is checked in
-- every query as well.

CREATE TABLE watchlists (
  tenant_id       text        NOT NULL,
  user_id         text        NOT NULL,
  watchlist_id    text        NOT NULL,
  name            text        NOT NULL,
  instrument_ids  jsonb       NOT NULL,
  version         integer     NOT NULL,
  idempotency_key text        NOT NULL,
  created_at      timestamptz NOT NULL,
  updated_at      timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, watchlist_id),
  UNIQUE (tenant_id, user_id, idempotency_key)
);
CREATE INDEX watchlists_owner ON watchlists (tenant_id, user_id, created_at);

-- "alert" holds the PriceAlert as it goes on the wire, so prices stay decimal strings.
-- "arming" counts how often the alert was made active; it numbers the alert's events.
CREATE TABLE price_alerts (
  tenant_id       text        NOT NULL,
  user_id         text        NOT NULL,
  price_alert_id        text        NOT NULL,
  status          text        NOT NULL CHECK (status IN ('ACTIVE', 'TRIGGERED', 'EXPIRED')),
  created_at      timestamptz NOT NULL,
  alert           jsonb       NOT NULL,
  arming          integer     NOT NULL DEFAULT 1,
  idempotency_key text        NOT NULL,
  PRIMARY KEY (tenant_id, price_alert_id),
  UNIQUE (tenant_id, user_id, idempotency_key)
);
CREATE INDEX price_alerts_owner ON price_alerts (tenant_id, user_id, created_at DESC, price_alert_id DESC);
CREATE INDEX price_alerts_active ON price_alerts (created_at) WHERE status = 'ACTIVE';

-- Events are written here in the same transaction as the change they describe and are
-- published from here (ADR 0007).
CREATE TABLE outbox (
  tenant_id    text        NOT NULL,
  event_id     text        NOT NULL,
  position     bigint      GENERATED ALWAYS AS IDENTITY,
  envelope     jsonb       NOT NULL,
  published_at timestamptz,
  PRIMARY KEY (tenant_id, event_id)
);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['watchlists','price_alerts','outbox']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
END
$$;

-- The alert checker has no tenant. With the transaction setting app.alert_evaluator on, a
-- transaction may read active alerts of every tenant, and nothing else: it cannot change
-- them, and it sees no alert that is not active. Firing happens in a second transaction
-- scoped to the alert's own tenant.
CREATE POLICY alert_evaluator_read ON price_alerts FOR SELECT
  USING (current_setting('app.alert_evaluator', true) = 'on' AND status = 'ACTIVE');

-- Lets the outbox relay (aadhi_sdk.outbox, ADR 0023) read this service's outbox across
-- tenants and mark rows published, and nothing else. The block below is
-- aadhi_sdk.outbox.RELAY_ACCESS_SQL. Rows are relayed in position order.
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
