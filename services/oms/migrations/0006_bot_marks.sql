-- The track record of a bot (V3-08.09, ADR 0097): what it was worth once a day, next to what
-- the same money would be worth if it had been held in what the bot trades.
--
-- The row of a day is brought up to date while that day lasts and stands from then on. The
-- database refuses to change an earlier day, to take a day back or to delete one, so that a
-- bad day cannot be made to disappear.
CREATE TABLE bot_marks (
  tenant_id      text        NOT NULL,
  bot_id         text        NOT NULL REFERENCES bots (bot_id),
  day            date        NOT NULL,
  marked_at      timestamptz NOT NULL,
  -- NULL when it cannot be worked out. problem then says why.
  value          numeric,
  holding_value  numeric,
  problem        text,
  real_prices    boolean     NOT NULL,
  -- Per instrument, the price at the bot's start and the corporate actions it is restated for.
  start_prices   jsonb       NOT NULL,
  PRIMARY KEY (bot_id, day),
  CHECK (day = (marked_at AT TIME ZONE 'UTC')::date)
);

CREATE FUNCTION marks_stand() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'a day of a track record is never deleted';
  END IF;
  IF NEW.tenant_id <> OLD.tenant_id OR NEW.bot_id <> OLD.bot_id OR NEW.day <> OLD.day
     OR NEW.marked_at < OLD.marked_at
     OR EXISTS (SELECT 1 FROM bot_marks WHERE bot_id = OLD.bot_id AND day > OLD.day) THEN
    RAISE EXCEPTION 'a past day of a track record is never changed';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER marks_stand BEFORE UPDATE OR DELETE ON bot_marks
  FOR EACH ROW EXECUTE FUNCTION marks_stand();
CREATE FUNCTION marks_are_kept() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'a track record is never emptied';
END
$$;
CREATE TRIGGER marks_are_kept BEFORE TRUNCATE ON bot_marks
  FOR EACH STATEMENT EXECUTE FUNCTION marks_are_kept();
CREATE TRIGGER require_leader BEFORE INSERT OR UPDATE OR DELETE ON bot_marks
  FOR EACH STATEMENT EXECUTE FUNCTION require_leader();

ALTER TABLE bot_marks ENABLE ROW LEVEL SECURITY;
ALTER TABLE bot_marks FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON bot_marks USING (tenant_id = shared.current_tenant_id())
  WITH CHECK (tenant_id = shared.current_tenant_id());
