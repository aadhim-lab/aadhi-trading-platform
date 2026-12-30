-- An event whose topic has no subscriber stays in the outbox for good: every audit record does.
-- The relay looks for work twice a second. With this it finds the topics it sends without
-- reading the others.
CREATE INDEX IF NOT EXISTS outbox_relay_topic ON outbox (topic, position) WHERE published_at IS NULL;
-- With the order alone the database may still choose to walk past all of them.
DROP INDEX IF EXISTS outbox_relay_order;
