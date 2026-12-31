-- The watch on real price gaps between crypto markets (ADR 0095). One row holds its whole
-- memory: daily counts and the combinations it picked. It belongs to no tenant and holds nothing
-- about one, so there is no tenant_id. Who may see it is decided for each request by the scope
-- for exchange prices.
CREATE TABLE price_gap_watch (
  name       text        PRIMARY KEY CHECK (name = 'crypto'),
  state      jsonb       NOT NULL,
  updated_at timestamptz NOT NULL
);
INSERT INTO price_gap_watch (name, state, updated_at) VALUES ('crypto', '{}', now());
