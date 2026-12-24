-- The daily check of a bot started from a guided start. watch_due_at is set while the
-- suggestion of a plan is being watched and empty otherwise.

ALTER TABLE guided_starts ADD COLUMN IF NOT EXISTS watch_due_at timestamptz;
CREATE INDEX IF NOT EXISTS guided_starts_watch_due ON guided_starts (watch_due_at)
  WHERE watch_due_at IS NOT NULL;

-- The checker has no tenant. It may see which plans are due, and nothing else; every check
-- then runs inside the plan's own tenant.
DROP POLICY IF EXISTS worker_read ON guided_starts;
CREATE POLICY worker_read ON guided_starts FOR SELECT
  USING (current_setting('app.research_guided_worker', true) = 'on' AND watch_due_at IS NOT NULL);
