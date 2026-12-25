-- Connectors and legal rules, and until when each may be relied on (ADR 0049). A record is
-- about one connector (its venue) or one legal rule (a kind of market at generated or real
-- prices). It is the platform's, not a tenant's. A change is a new version and no version is
-- ever changed, so the history is the table itself. What is not on record permits nothing.
CREATE TABLE permits (
  permit_id     text PRIMARY KEY,
  kind          text NOT NULL CHECK (kind IN ('CONNECTOR', 'LEGAL_RULE')),
  subject       text NOT NULL,
  version       integer NOT NULL CHECK (version >= 1),
  suspended     boolean NOT NULL,
  valid_until   timestamptz,
  reason        text NOT NULL CHECK (reason <> ''),
  evidence_ref  text,
  decided_by    text NOT NULL CHECK (decided_by <> ''),
  decided_at    timestamptz NOT NULL,
  UNIQUE (kind, subject, version)
);

-- What the platform already relies on. Nobody has given an end date for any of it, and no
-- lawyer has confirmed the legal rules (ADR 0033): these rows change nothing by themselves.
INSERT INTO permits (permit_id, kind, subject, version, suspended, reason, decided_by, decided_at)
VALUES
  ('prt_00000000000000000000000001', 'CONNECTOR', 'PAPER', 1, false, 'The simulated venue.', 'migration 0009', now()),
  ('prt_00000000000000000000000002', 'CONNECTOR', 'SIM', 1, false, 'The generated market.', 'migration 0009', now()),
  ('prt_00000000000000000000000003', 'CONNECTOR', 'COINDCX', 1, false, 'Prices for our own testers only.', 'migration 0009', now()),
  ('prt_00000000000000000000000004', 'LEGAL_RULE', 'EQUITY:GENERATED', 1, false, 'Simulation, not confirmed by a lawyer (ADR 0033).', 'migration 0009', now()),
  ('prt_00000000000000000000000005', 'LEGAL_RULE', 'ETF:GENERATED', 1, false, 'Simulation, not confirmed by a lawyer (ADR 0033).', 'migration 0009', now()),
  ('prt_00000000000000000000000006', 'LEGAL_RULE', 'CRYPTO_SPOT:GENERATED', 1, false, 'Simulation, not confirmed by a lawyer (ADR 0033).', 'migration 0009', now()),
  ('prt_00000000000000000000000007', 'LEGAL_RULE', 'CRYPTO_SPOT:REAL', 1, false, 'Simulation for our own testers, not confirmed by a lawyer (ADR 0033).', 'migration 0009', now());

-- Every tenant's decisions read the register. Only the operator's command may add to it, and
-- with no policy for them, nothing can change or delete a row.
ALTER TABLE permits ENABLE ROW LEVEL SECURITY;
ALTER TABLE permits FORCE ROW LEVEL SECURITY;
CREATE POLICY anyone_reads ON permits FOR SELECT USING (true);
CREATE POLICY operator_adds ON permits FOR INSERT
  WITH CHECK (current_setting('app.risk_operator', true) = 'on');
CREATE FUNCTION permits_are_kept() RETURNS trigger LANGUAGE plpgsql AS
  $$ BEGIN RAISE EXCEPTION 'the history of permits is never emptied'; END $$;
CREATE TRIGGER permits_are_kept BEFORE TRUNCATE ON permits
  FOR EACH STATEMENT EXECUTE FUNCTION permits_are_kept();

-- Where an approved order trades and which legal rule it relies on, so that both can be
-- looked at again before it is sent and while it rests. NULL for orders approved earlier.
ALTER TABLE reservations ADD COLUMN venue text, ADD COLUMN legal_subject text;
