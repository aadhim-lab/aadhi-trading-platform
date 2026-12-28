-- One order manager acts at a time (V3-16.04, ADR 0068). It holds the one row below, with a
-- number (the epoch) that goes up each time another process takes over. A write to trading
-- state names the epoch it was made under, and the database refuses one that is no longer
-- the current epoch. A process that was cut off therefore changes nothing when it comes back.
--
-- The row belongs to the platform, not to a tenant, and holds nothing of any tenant.
CREATE TABLE execution_leader (
  scope       text PRIMARY KEY CHECK (scope = 'orders'),
  epoch       bigint NOT NULL,
  holder      text NOT NULL,
  held_since  timestamptz NOT NULL,
  held_until  timestamptz NOT NULL
);
INSERT INTO execution_leader VALUES ('orders', 0, 'nobody', now(), now());

CREATE FUNCTION only_forward() RETURNS trigger
  LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.epoch < OLD.epoch OR (NEW.holder <> OLD.holder AND NEW.epoch <= OLD.epoch) THEN
    RAISE EXCEPTION 'a new leader has a higher epoch';
  END IF;
  RETURN NEW;
END
$$;
CREATE TRIGGER only_forward BEFORE UPDATE ON execution_leader
  FOR EACH ROW EXECUTE FUNCTION only_forward();

-- The shared lock is held until the transaction ends. A takeover takes the same lock alone, so
-- it waits for writes that are under way and no write can pass the check and commit after it.
-- 6820016 is only this lock's name; aadhi_oms.orders.leader uses the same number.
--
-- A transaction that names no epoch is one of a release from before this file. It is let
-- through, so that going back to that release works. The present release always names one.
CREATE FUNCTION require_leader() RETURNS trigger
  LANGUAGE plpgsql AS $$
DECLARE
  claimed text := coalesce(current_setting('app.oms_epoch', true), '');
  present bigint;
BEGIN
  IF claimed = '' THEN
    RETURN NULL;
  END IF;
  PERFORM pg_advisory_xact_lock_shared(6820016);
  SELECT epoch INTO present FROM execution_leader WHERE scope = 'orders';
  IF claimed::bigint IS DISTINCT FROM present THEN
    RAISE EXCEPTION 'this order manager is not the one that may act (epoch %, now %)', claimed, present
      USING ERRCODE = 'object_not_in_prerequisite_state';
  END IF;
  RETURN NULL;
END
$$;
DO $$
DECLARE
  tbl text;
BEGIN
  FOREACH tbl IN ARRAY ARRAY['orders', 'fills', 'follow_ups', 'bots', 'bot_runs'] LOOP
    EXECUTE format(
      'CREATE TRIGGER require_leader BEFORE INSERT OR UPDATE OR DELETE ON %I '
      'FOR EACH STATEMENT EXECUTE FUNCTION require_leader()', tbl);
  END LOOP;
END
$$;
