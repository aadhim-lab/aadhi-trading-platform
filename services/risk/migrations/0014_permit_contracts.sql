-- Simulated futures and options at generated prices (ADR 0078). No lawyer has confirmed the
-- rule (ADR 0033), and real prices of these markets have no row, so they stay refused.
-- The register takes a row only from its operator, for this transaction the migration.
SELECT set_config('app.risk_operator', 'on', true);
INSERT INTO permits (permit_id, kind, subject, version, suspended, reason, decided_by, decided_at)
VALUES
  ('prt_00000000000000000000000008', 'LEGAL_RULE', 'FUTURE:GENERATED', 1, false, 'Simulation, not confirmed by a lawyer (ADR 0078).', 'migration 0014', now()),
  ('prt_00000000000000000000000009', 'LEGAL_RULE', 'OPTION:GENERATED', 1, false, 'Simulation, not confirmed by a lawyer (ADR 0078).', 'migration 0014', now());
