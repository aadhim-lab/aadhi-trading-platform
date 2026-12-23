-- Lets the outbox relay (aadhi_sdk.outbox) read this service's outbox across tenants and
-- mark rows published, and nothing else. The block below is aadhi_sdk.outbox.RELAY_ACCESS_SQL.

-- The order in which events were written, for the relay.
ALTER TABLE outbox ADD COLUMN IF NOT EXISTS position bigint GENERATED ALWAYS AS IDENTITY;
CREATE INDEX IF NOT EXISTS outbox_relay_order ON outbox (position) WHERE published_at IS NULL;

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
