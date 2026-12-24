-- Loss limits watched after the trade (V3-06.10). A breach is one account reaching one
-- limit. It is stored when it is first seen and cleared when it ends; each is published
-- once as risk.limit/v1. At most one breach of a limit is open for an account.
CREATE TABLE limit_breaches (
  tenant_id       text NOT NULL,
  breach_id       text PRIMARY KEY,
  account_id      text NOT NULL,
  limit_name      text NOT NULL CHECK (limit_name IN ('MAX_DAILY_LOSS', 'MAX_DRAWDOWN_PCT')),
  state           text NOT NULL CHECK (state IN ('REACHED', 'CLEARED')),
  sequence        integer NOT NULL CHECK (sequence IN (1, 2)),
  limit_value     numeric NOT NULL,
  observed        numeric NOT NULL,
  currency        text,
  reached_at      timestamptz NOT NULL,
  cleared_at      timestamptz,
  cleared_reason  text CHECK (cleared_reason IN ('NEW_DAY', 'RECOVERED', 'LIMIT_CHANGED')),
  policy_version  integer NOT NULL,
  CHECK ((state = 'CLEARED') = (cleared_at IS NOT NULL))
);
CREATE UNIQUE INDEX limit_breaches_open ON limit_breaches (tenant_id, account_id, limit_name)
  WHERE state = 'REACHED';
CREATE INDEX limit_breaches_account ON limit_breaches (tenant_id, account_id, reached_at);

ALTER TABLE limit_breaches ENABLE ROW LEVEL SECURITY;
ALTER TABLE limit_breaches FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON limit_breaches
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());

-- The timer has no tenant. It may see which tenants have accounts to watch, and nothing
-- else; each tenant is then checked inside its own tenant.
CREATE POLICY monitor_read ON account_books FOR SELECT
  USING (current_setting('app.risk_monitor', true) = 'on');
