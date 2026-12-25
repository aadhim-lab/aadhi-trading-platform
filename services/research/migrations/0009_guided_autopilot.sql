-- The autopilot of a guided start (ADR 0049). autopilot_due_at is when the plan's tests are
-- to be repeated next, and empty while no autopilot is on.

ALTER TABLE guided_starts ADD COLUMN IF NOT EXISTS autopilot_due_at timestamptz;
CREATE INDEX IF NOT EXISTS guided_starts_autopilot_due ON guided_starts (autopilot_due_at)
  WHERE autopilot_due_at IS NOT NULL;

-- The daily checker has no tenant. It may see which plans are due, and nothing else; every
-- check then runs inside the plan's own tenant.
DROP POLICY IF EXISTS worker_read ON guided_starts;
CREATE POLICY worker_read ON guided_starts FOR SELECT
  USING (current_setting('app.research_guided_worker', true) = 'on' AND autopilot_due_at IS NOT NULL);
