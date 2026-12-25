-- Bots of a guided start's autopilot (ADR 0051). The autopilot names the one strategy version
-- that may buy; stand_by_reason says why a bot of the plan may only sell now.
ALTER TABLE bots ADD COLUMN guided_start_id text;
ALTER TABLE bots ADD COLUMN stand_by_reason text;

-- One bot for each strategy of a plan.
CREATE UNIQUE INDEX bots_one_per_guided_version ON bots (tenant_id, guided_start_id, strategy_version_id)
  WHERE guided_start_id IS NOT NULL;
