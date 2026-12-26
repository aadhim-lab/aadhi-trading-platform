-- Sign-in through an organization's own identity provider (OpenID Connect, ADR 0065).

-- At most one provider a workspace, connected by the operator. The client secret is sealed.
CREATE TABLE identity_providers (
  provider_id        text PRIMARY KEY,
  tenant_id          text NOT NULL UNIQUE REFERENCES tenants (tenant_id),
  issuer             text NOT NULL,
  client_id          text NOT NULL,
  client_secret_enc  bytea NOT NULL,
  -- For a provider that leaves email_verified out and lets only administrators set addresses.
  emails_verified    boolean NOT NULL DEFAULT false,
  created_at         timestamptz NOT NULL DEFAULT now()
);

-- Who a person is at that provider. Set at their first sign-in and never changed after.
CREATE TABLE provider_identities (
  tenant_id    text NOT NULL REFERENCES tenants (tenant_id),
  provider_id  text NOT NULL REFERENCES identity_providers (provider_id) ON DELETE CASCADE,
  subject      text NOT NULL,
  user_id      text NOT NULL REFERENCES users (user_id),
  linked_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (provider_id, subject),
  UNIQUE (provider_id, user_id)
);

-- Sign-ins between the two halves. A row is removed when it is used or, later, when it ended.
CREATE TABLE organization_sign_ins (
  sign_in_id    text PRIMARY KEY,
  tenant_id     text NOT NULL REFERENCES tenants (tenant_id),
  provider_id   text NOT NULL REFERENCES identity_providers (provider_id) ON DELETE CASCADE,
  token_hash    text NOT NULL,
  state_hash    text NOT NULL,
  nonce         text NOT NULL,
  verifier_enc  bytea NOT NULL,
  device_name   text,
  expires_at    timestamptz NOT NULL
);

DO $$
DECLARE name text;
BEGIN
  FOREACH name IN ARRAY ARRAY['identity_providers', 'provider_identities', 'organization_sign_ins'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', name);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', name);
    EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
                   'WITH CHECK (tenant_id = shared.current_tenant_id())', name);
  END LOOP;
END $$;
