-- Whose price an order was made on, when that price may not be shared with third parties
-- (V3-14.05). The market data service's own statement, copied when the order is stored.
-- Empty for an order on generated prices or on a person's own imported history.
ALTER TABLE orders ADD COLUMN price_sources jsonb NOT NULL DEFAULT '[]'::jsonb;

-- A bot's value and result are worked out from the prices it decides on. It keeps every
-- restricted source it has ever used; the list only grows.
ALTER TABLE bots ADD COLUMN price_sources jsonb NOT NULL DEFAULT '[]'::jsonb;
