-- Risk service schema (WP-12). Runs as svc_risk with search_path = risk, shared.
-- Every tenant table has tenant_id and row-level security (ADR 0005). Amounts are numeric,
-- never floating point (ADR 0003).

CREATE TABLE risk_policies (
  tenant_id       text NOT NULL,
  account_id      text NOT NULL,
  version         integer NOT NULL CHECK (version >= 1),
  policy_id       text NOT NULL UNIQUE,
  limits          jsonb NOT NULL,
  effective_from  timestamptz NOT NULL,
  created_by      text NOT NULL,
  PRIMARY KEY (tenant_id, account_id, version)
);

CREATE TABLE mandates (
  tenant_id     text NOT NULL,
  mandate_id    text PRIMARY KEY,
  account_id    text NOT NULL,
  version       integer NOT NULL DEFAULT 1,
  status        text NOT NULL CHECK (status IN ('PROPOSED', 'APPROVED', 'REVOKED')),
  terms         jsonb NOT NULL,
  terms_hash    text NOT NULL,
  currency      text NOT NULL,
  max_capital   numeric NOT NULL,
  max_loss      numeric NOT NULL,
  expires_at    timestamptz NOT NULL,
  realized_pnl  numeric NOT NULL DEFAULT 0,
  proposed_by   text NOT NULL,
  approved_by   text,
  revoked_by    text,
  created_at    timestamptz NOT NULL,
  approved_at   timestamptz,
  revoked_at    timestamptz
);
CREATE INDEX mandates_by_account ON mandates (tenant_id, account_id, mandate_id);

-- One row per account: the lock every decision takes, and the equity marks the loss and
-- drawdown limits are measured from.
CREATE TABLE account_books (
  tenant_id         text NOT NULL,
  account_id        text NOT NULL,
  currency          text,
  risk_day          date,
  day_start_equity  numeric,
  peak_equity       numeric,
  last_equity       numeric,
  event_sequence    bigint NOT NULL DEFAULT 0,
  updated_at        timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, account_id)
);

-- The risk engine's own view of what an account holds, built from the fills the order
-- manager reports. The ledger stays the book of record; this is what limits are checked on.
CREATE TABLE positions (
  tenant_id      text NOT NULL,
  account_id     text NOT NULL,
  instrument_id  text NOT NULL,
  currency       text NOT NULL,
  quantity       numeric NOT NULL DEFAULT 0,
  average_cost   numeric NOT NULL DEFAULT 0,
  multiplier     numeric NOT NULL DEFAULT 1,
  mark_price     numeric NOT NULL,
  realized_pnl   numeric NOT NULL DEFAULT 0,
  updated_at     timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, account_id, instrument_id)
);

CREATE TABLE reservations (
  tenant_id            text NOT NULL,
  reservation_id       text PRIMARY KEY,
  account_id           text NOT NULL,
  instrument_id        text NOT NULL,
  intent_id            text NOT NULL,
  intent_hash          text NOT NULL,
  side                 text NOT NULL CHECK (side IN ('BUY', 'SELL')),
  currency             text NOT NULL,
  unit_price           numeric NOT NULL CHECK (unit_price > 0),
  multiplier           numeric NOT NULL CHECK (multiplier > 0),
  reserved_quantity    numeric NOT NULL CHECK (reserved_quantity > 0),
  remaining_quantity   numeric NOT NULL CHECK (remaining_quantity >= 0),
  reserved_notional    numeric NOT NULL CHECK (reserved_notional >= 0),
  remaining_notional   numeric NOT NULL CHECK (remaining_notional >= 0),
  status               text NOT NULL CHECK (status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN', 'RELEASED', 'CONSUMED', 'EXPIRED')),
  mandate_id           text,
  strategy_version_id  text,
  bot_id               text,
  evidence_ref         text,
  expires_at           timestamptz NOT NULL,
  created_at           timestamptz NOT NULL,
  updated_at           timestamptz NOT NULL,
  UNIQUE (tenant_id, intent_id),
  CHECK (remaining_quantity <= reserved_quantity)
);
CREATE INDEX reservations_live ON reservations (tenant_id, account_id)
  WHERE status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN');

-- A fill is applied once, whatever the number of times it is reported.
CREATE TABLE reservation_fills (
  tenant_id           text NOT NULL,
  reservation_id      text NOT NULL REFERENCES reservations (reservation_id),
  venue_execution_id  text NOT NULL,
  quantity            numeric NOT NULL CHECK (quantity > 0),
  price               numeric NOT NULL CHECK (price > 0),
  applied_at          timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, reservation_id, venue_execution_id)
);

-- Every decision, approved or rejected, exactly as it was answered.
CREATE TABLE risk_decisions (
  tenant_id         text NOT NULL,
  risk_decision_id  text PRIMARY KEY,
  account_id        text NOT NULL,
  intent_id         text NOT NULL,
  client_order_id   text NOT NULL,
  intent_hash       text NOT NULL,
  outcome           text NOT NULL CHECK (outcome IN ('APPROVED', 'REJECTED')),
  decided_at        timestamptz NOT NULL,
  decision          jsonb NOT NULL,
  intent            jsonb NOT NULL,
  UNIQUE (tenant_id, intent_id)
);
CREATE INDEX risk_decisions_by_account ON risk_decisions (tenant_id, account_id, risk_decision_id DESC);
CREATE UNIQUE INDEX risk_decisions_one_approval_per_client_order
  ON risk_decisions (tenant_id, account_id, client_order_id) WHERE outcome = 'APPROVED';

-- Halts. A PLATFORM halt has no tenant and applies to everyone.
CREATE SEQUENCE kill_epoch_seq AS bigint START 1;
CREATE TABLE halts (
  halt_id              text PRIMARY KEY,
  tenant_id            text,
  scope                text NOT NULL CHECK (scope IN ('PLATFORM', 'TENANT', 'ACCOUNT', 'STRATEGY', 'BOT')),
  scope_id             text,
  status               text NOT NULL CHECK (status IN ('ACTIVE', 'RESUMED')),
  reason               text NOT NULL,
  kill_epoch           bigint NOT NULL UNIQUE,
  cancel_open_orders   boolean NOT NULL DEFAULT true,
  open_orders_at_halt  integer NOT NULL DEFAULT 0,
  created_by           text NOT NULL,
  created_at           timestamptz NOT NULL,
  resumed_by           text,
  resumed_at           timestamptz,
  resume_note          text,
  signing_key_id       text,
  signature            text,
  CHECK ((scope = 'PLATFORM') = (tenant_id IS NULL)),
  CHECK ((scope IN ('PLATFORM', 'TENANT')) = (scope_id IS NULL))
);
CREATE UNIQUE INDEX halts_one_active_per_scope
  ON halts (coalesce(tenant_id, ''), scope, coalesce(scope_id, '')) WHERE status = 'ACTIVE';
CREATE INDEX halts_by_tenant ON halts (tenant_id, halt_id DESC);

CREATE TABLE outbox (
  outbox_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  event_id      text NOT NULL UNIQUE,
  tenant_id     text,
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
  FOREACH tbl IN ARRAY ARRAY['risk_policies', 'mandates', 'account_books', 'positions',
                             'reservations', 'reservation_fills', 'risk_decisions']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I USING (tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id = shared.current_tenant_id())', tbl);
  END LOOP;
  -- A row without a tenant is a platform halt or its event: every tenant must see it.
  FOREACH tbl IN ARRAY ARRAY['halts', 'outbox']
  LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
    EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
    EXECUTE format(
      'CREATE POLICY tenant_isolation ON %I '
      'USING (tenant_id IS NULL OR tenant_id = shared.current_tenant_id()) '
      'WITH CHECK (tenant_id IS NULL OR tenant_id = shared.current_tenant_id())', tbl);
  END LOOP;
END
$$;
