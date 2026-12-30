-- Every event that arrives asks whether earlier ones of its account wait for something. Almost
-- never one does, and without this the question read every event ever received.
CREATE INDEX IF NOT EXISTS inbox_parked ON ledger.inbox (account_id) WHERE status = 'PARKED';
