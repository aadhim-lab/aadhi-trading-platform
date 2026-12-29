-- Alerts and a daily summary by email, only for people who asked for them (ADR 0087).
CREATE TABLE email_choices (
  tenant_id        text NOT NULL REFERENCES tenants (tenant_id),
  user_id          text NOT NULL REFERENCES users (user_id),
  bot_stopped      boolean NOT NULL DEFAULT false,
  loss_limit       boolean NOT NULL DEFAULT false,
  price_reached    boolean NOT NULL DEFAULT false,
  daily_summary    boolean NOT NULL DEFAULT false,
  time_zone        text NOT NULL DEFAULT 'UTC',
  -- The address the person proved to read, and when. Nothing but a code is sent before that.
  confirmed_email  text,
  confirmed_at     timestamptz,
  code_hash        text,
  code_expires_at  timestamptz,
  code_tries       integer NOT NULL DEFAULT 0,
  summary_due_at   timestamptz,
  PRIMARY KEY (tenant_id, user_id),
  CHECK ((confirmed_email IS NULL) = (confirmed_at IS NULL))
);
CREATE INDEX email_choices_due ON email_choices (summary_due_at) WHERE summary_due_at IS NOT NULL;

-- What a person is to be told. Items that come close together go into one email.
CREATE TABLE email_items (
  item        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id   text NOT NULL REFERENCES tenants (tenant_id),
  user_id     text NOT NULL REFERENCES users (user_id),
  kind        text NOT NULL CHECK (kind IN ('BOT_STOPPED', 'LOSS_LIMIT', 'PRICE_REACHED')),
  dedupe_key  text NOT NULL,
  -- Whose alert it is: checked again when the email leaves. A price alert has none.
  account_id  text,
  -- Emptied as soon as the email has left or was given up.
  title       text NOT NULL,
  detail      text NOT NULL,
  happened_at timestamptz NOT NULL,
  created_at  timestamptz NOT NULL DEFAULT now(),
  gathered_at timestamptz,
  email_id    text,
  UNIQUE (tenant_id, user_id, dedupe_key)
);
CREATE INDEX email_items_waiting ON email_items (created_at) WHERE gathered_at IS NULL;
CREATE INDEX email_items_by_email ON email_items (email_id) WHERE email_id IS NOT NULL;

CREATE TABLE emails (
  email_id     text PRIMARY KEY,
  tenant_id    text NOT NULL REFERENCES tenants (tenant_id),
  user_id      text NOT NULL REFERENCES users (user_id),
  kind         text NOT NULL CHECK (kind IN ('CODE', 'ALERTS', 'SUMMARY')),
  -- Alerts have neither: they are written from their items as they leave.
  subject      text,
  -- Emptied as soon as the email has left or was given up.
  body         text,
  -- The accounts a summary tells about.
  account_ids  text[] NOT NULL DEFAULT '{}',
  -- The code that a code email holds, as in email_choices.
  code_hash    text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  next_try_at  timestamptz NOT NULL DEFAULT now(),
  tries        integer NOT NULL DEFAULT 0,
  sent_at      timestamptz,
  given_up_at  timestamptz,
  CHECK (sent_at IS NULL OR given_up_at IS NULL)
);
CREATE INDEX emails_waiting ON emails (next_try_at) WHERE sent_at IS NULL AND given_up_at IS NULL;
CREATE INDEX emails_by_person ON emails (tenant_id, user_id, created_at DESC);

-- What an account was worth in a person's last summary, to say how it changed.
CREATE TABLE summary_values (
  tenant_id   text NOT NULL REFERENCES tenants (tenant_id),
  user_id     text NOT NULL REFERENCES users (user_id),
  account_id  text NOT NULL,
  amount      numeric NOT NULL,
  currency    text NOT NULL,
  taken_at    timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, user_id, account_id)
);

-- Fills per account and quarter of an hour: every time zone's day is made of whole quarters.
CREATE TABLE account_fills (
  tenant_id   text NOT NULL REFERENCES tenants (tenant_id),
  account_id  text NOT NULL,
  quarter     timestamptz NOT NULL,
  fills       integer NOT NULL CHECK (fills > 0),
  PRIMARY KEY (tenant_id, account_id, quarter)
);

DO $$
DECLARE
  t text;
BEGIN
  FOREACH t IN ARRAY ARRAY['email_choices', 'email_items', 'emails', 'summary_values', 'account_fills']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', t);
  END LOOP;
  -- The sender has no tenant. With this setting on it may read what is due in every
  -- workspace, and nothing else; it changes a row only inside that row's own workspace.
  FOREACH t IN ARRAY ARRAY['email_choices', 'email_items', 'emails']
  LOOP
    EXECUTE format(
      'CREATE POLICY mailer_read ON %I FOR SELECT USING (current_setting(''app.mailer'', true) = ''on'')', t);
  END LOOP;
END
$$;
