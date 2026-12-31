-- The second simulated exchange, SIM2 (ADR 0094). Its prices are generated like those of SIM,
-- and orders in what it lists fill at the same simulated venue.
-- The register takes a row only from its operator, for this transaction the migration.
SELECT set_config('app.risk_operator', 'on', true);
INSERT INTO permits (permit_id, kind, subject, version, suspended, reason, decided_by, decided_at)
VALUES
  ('prt_00000000000000000000000010', 'CONNECTOR', 'SIM2', 1, false, 'The second generated market (ADR 0094).', 'migration 0017', now());
