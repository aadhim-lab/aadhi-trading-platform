-- Price alerts on the bell (ADR 0026, 0028). They belong to one person: user_id names the
-- only one who may see them, whatever role anyone else holds.
ALTER TABLE alerts ADD COLUMN user_id text;
ALTER TABLE alerts DROP CONSTRAINT alerts_kind_check;
ALTER TABLE alerts ADD CONSTRAINT alerts_kind_check
  CHECK (kind IN ('HALT', 'UNKNOWN_ORDER', 'RISK_REJECTED', 'STALE_DATA', 'PRICE_ALERT'));
ALTER TABLE alerts DROP CONSTRAINT alerts_severity_check;
ALTER TABLE alerts ADD CONSTRAINT alerts_severity_check
  CHECK (severity IN ('INFO', 'WARNING', 'CRITICAL'));
ALTER TABLE alerts DROP CONSTRAINT alerts_subject_type_check;
ALTER TABLE alerts ADD CONSTRAINT alerts_subject_type_check
  CHECK (subject_type IN ('HALT', 'ORDER', 'RISK_DECISION', 'INSTRUMENT'));
-- A price alert without its owner would be shown to everybody.
ALTER TABLE alerts ADD CONSTRAINT alerts_price_alert_has_owner
  CHECK ((kind = 'PRICE_ALERT') = (user_id IS NOT NULL));
