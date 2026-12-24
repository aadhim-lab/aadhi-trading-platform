-- Which screens are used, only of people who said yes (ADR 0038). Nothing about trading.
-- Every answer a person gave. The newest one counts; no answer means no.
CREATE TABLE product_consents (
  tenant_id       text NOT NULL REFERENCES tenants (tenant_id),
  user_id         text NOT NULL REFERENCES users (user_id),
  answer          bigint GENERATED ALWAYS AS IDENTITY,
  allowed         boolean NOT NULL,
  notice_version  integer NOT NULL CHECK (notice_version >= 1),
  decided_at      timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, user_id, answer)
);
CREATE TABLE product_use (
  tenant_id  text NOT NULL REFERENCES tenants (tenant_id),
  user_id    text NOT NULL REFERENCES users (user_id),
  day        date NOT NULL,
  client     text NOT NULL,
  screen     text NOT NULL,
  opened     integer NOT NULL CHECK (opened > 0),
  PRIMARY KEY (tenant_id, user_id, day, client, screen)
);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['product_consents', 'product_use']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
END
$$;
