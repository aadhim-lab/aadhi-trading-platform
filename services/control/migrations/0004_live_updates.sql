-- Live updates (ADR 0027): one-time tickets, and notices for the processes that hold open
-- connections. A notice carries IDs only and is sent when the transaction commits.
CREATE TABLE stream_tickets (
  ticket_id    text PRIMARY KEY,
  tenant_id    text NOT NULL REFERENCES tenants (tenant_id),
  session_id   text NOT NULL REFERENCES sessions (session_id),
  secret_hash  text NOT NULL,
  expires_at   timestamptz NOT NULL
);
CREATE INDEX stream_tickets_expiry ON stream_tickets (tenant_id, expires_at);
ALTER TABLE stream_tickets ENABLE ROW LEVEL SECURITY;
ALTER TABLE stream_tickets FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON stream_tickets
  USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());

-- Whoever ends a session or changes which accounts a person has, the open connections of
-- that person hear of it at once. Triggers, so that no code path can forget it.
CREATE FUNCTION notify_access_changed() RETURNS trigger
  LANGUAGE plpgsql
  AS $$
BEGIN
  PERFORM pg_notify('aadhi_stream',
    json_build_object('tenant_id', NEW.tenant_id, 'access_of', NEW.user_id)::text);
  RETURN NULL;
END
$$;
CREATE TRIGGER sessions_notify_ended AFTER UPDATE OF revoked_at ON sessions
  FOR EACH ROW WHEN (OLD.revoked_at IS NULL AND NEW.revoked_at IS NOT NULL)
  EXECUTE FUNCTION notify_access_changed();
CREATE TRIGGER membership_accounts_notify AFTER INSERT ON membership_accounts
  FOR EACH ROW EXECUTE FUNCTION notify_access_changed();
