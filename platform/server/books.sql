-- Do the services' records agree? One row for each rule: how many places break it (0 is right),
-- and what the rule is. Counts only: no workspace, account, order or amount is shown.
--
-- Each service writes its own records and tells the others through events that are delivered
-- again until they are taken. So after a hard stop of the machine every line must come back to
-- 0 by itself. What is younger than aadhi.settle may still be on its way and is not counted.
WITH moment AS (
  SELECT now() - current_setting('aadhi.settle')::interval AS before
), finished(state) AS (
  VALUES ('FILLED'), ('CANCELED'), ('REJECTED'), ('EXPIRED'), ('RISK_REJECTED')
), chain AS (
  SELECT tenant_id, decision_id, sequence, event_hash, previous_hash,
         lag(event_hash) OVER one AS before_hash, row_number() OVER one - 1 AS place
  FROM passport.passport_events WINDOW one AS (PARTITION BY tenant_id, decision_id ORDER BY sequence)
), last_event AS (
  SELECT DISTINCT ON (tenant_id, decision_id) tenant_id, decision_id, sequence, event_hash
  FROM passport.passport_events ORDER BY tenant_id, decision_id, sequence DESC
), told AS (
  -- An event of a kind that nobody takes is never marked as delivered, so a kind counts once
  -- one of it was.
  SELECT 'oms' AS service, envelope->>'event_type' AS topic, created_at, published_at IS NOT NULL AS done FROM oms.outbox
  UNION ALL SELECT 'risk' AS service, envelope->>'event_type' AS topic, created_at, published_at IS NOT NULL AS done FROM risk.outbox
  UNION ALL SELECT 'ledger' AS service, envelope->>'event_type' AS topic, created_at, published_at IS NOT NULL AS done FROM ledger.outbox
  UNION ALL SELECT 'passport' AS service, envelope::jsonb->>'event_type' AS topic, created_at, published_at IS NOT NULL AS done FROM passport.outbox
  UNION ALL SELECT 'control' AS service, envelope->>'event_type' AS topic, created_at, published_at IS NOT NULL AS done FROM control.outbox
  UNION ALL SELECT 'research' AS service, envelope->>'event_type' AS topic, created_at, published_at IS NOT NULL AS done FROM research.outbox
), held AS (
  SELECT tenant_id, account_id, instrument_id, (record->>'quantity')::numeric AS quantity,
         (record->>'updated_at')::timestamptz AS updated_at, (record->>'expiry')::timestamptz AS expiry,
         (record->>'next_action_at')::timestamptz AS next_action_at,
         record->>'final_settlement' IS NOT NULL AS ended
  FROM ledger.positions
), rules(place, broken, rule) AS (
  SELECT 1, (SELECT count(*) FROM (
      SELECT o.order_id FROM oms.orders o LEFT JOIN oms.fills f USING (order_id)
      GROUP BY o.order_id, o.filled_quantity
      HAVING o.filled_quantity <> coalesce(sum(f.quantity), 0)) x),
    'an order counts exactly its own fills'
  UNION ALL SELECT 2, (SELECT count(*) FROM oms.fills f, moment
      WHERE f.executed_at < moment.before AND NOT EXISTS (
        SELECT 1 FROM ledger.trades t WHERE t.tenant_id = f.tenant_id AND t.account_id = f.account_id
        AND t.natural_key = concat_ws('|', f.venue, f.account_id, f.venue_execution_id)
        AND (t.record->>'quantity')::numeric = f.quantity AND (t.record->>'price')::numeric = f.price)),
    'every fill is in the ledger with its quantity and price'
  UNION ALL SELECT 3, (SELECT count(*) FROM ledger.trades t
      WHERE t.record->>'source_type' = 'FILL' AND NOT EXISTS (
        SELECT 1 FROM oms.fills f WHERE f.tenant_id = t.tenant_id AND f.account_id = t.account_id
        AND t.natural_key = concat_ws('|', f.venue, f.account_id, f.venue_execution_id))),
    'every fill in the ledger is a fill of an order'
  UNION ALL SELECT 4, (SELECT count(*) FROM ledger.trades t WHERE NOT EXISTS (
        SELECT 1 FROM ledger.trade_bookings b JOIN ledger.ledger_entries e
          ON e.tenant_id = b.tenant_id AND e.posting_group_id = b.posting_group_id
        WHERE b.tenant_id = t.tenant_id AND b.trade_id = t.trade_id)
      AND NOT EXISTS (SELECT 1 FROM ledger.trades n
        WHERE n.tenant_id = t.tenant_id AND n.record->>'supersedes' = t.trade_id)),
    'every trade is booked'
  UNION ALL SELECT 5, (SELECT count(*) FROM (
      SELECT 1 FROM ledger.ledger_entries GROUP BY tenant_id, posting_group_id, currency
      HAVING sum(CASE direction WHEN 'DEBIT' THEN amount ELSE -amount END) <> 0) x),
    'every booking adds up to nothing in each currency'
  UNION ALL SELECT 6, (SELECT count(*) FROM risk.positions r
      FULL JOIN held l USING (tenant_id, account_id, instrument_id), moment
      WHERE coalesce(r.quantity, 0) <> coalesce(l.quantity, 0)
      AND coalesce(r.updated_at, '-infinity') < moment.before
      AND coalesce(l.updated_at, '-infinity') < moment.before
      -- The ledger books the end of a contract, a split or a bonus when somebody next reads the
      -- account, and risk a split at its next decision there. Until then it is only waiting. But
      -- risk closes an ended contract by itself: once the ledger has booked the end, so must risk.
      AND NOT coalesce(l.quantity <> 0 AND l.expiry <= now() AND NOT l.ended, false)
      AND NOT coalesce(l.next_action_at <= now(), false)
      AND NOT EXISTS (SELECT 1 FROM risk.share_changes s
        WHERE s.tenant_id = r.tenant_id AND s.instrument_id = r.instrument_id AND r.quantity <> 0
        AND s.effective_at <= now() AND greatest(s.effective_at, s.updated_at) > r.updated_at)),
    'risk and the ledger hold the same quantity of everything'
  UNION ALL SELECT 7, (SELECT count(*) FROM risk.reservations r JOIN oms.orders o USING (reservation_id), moment
      WHERE r.status IN ('HELD', 'WORKING', 'LOCKED_UNKNOWN')
      AND o.state IN (SELECT state FROM finished) AND o.updated_at < moment.before),
    'risk holds nothing back for an order that has ended'
  UNION ALL SELECT 8, (SELECT count(*) FROM oms.orders o, moment
      WHERE o.state IN ('CREATED', 'APPROVED', 'SUBMITTING', 'UNKNOWN') AND o.updated_at < moment.before),
    'no order is stuck on its way or has an unknown outcome'
  UNION ALL SELECT 9, (SELECT count(*) FROM oms.orders o
      WHERE o.risk_decision_id IS NOT NULL AND o.state <> 'RISK_REJECTED' AND NOT EXISTS (
        SELECT 1 FROM risk.risk_decisions d WHERE d.risk_decision_id = o.risk_decision_id
        AND d.tenant_id = o.tenant_id AND d.outcome = 'APPROVED' AND d.intent_hash = o.intent_hash)),
    'risk approved exactly the order that was released'
  UNION ALL SELECT 10, (SELECT count(*) FROM risk.risk_decisions d
      WHERE d.outcome = 'APPROVED' AND NOT EXISTS (
        SELECT 1 FROM passport.passport_events p WHERE p.tenant_id = d.tenant_id
        AND p.decision_id = d.intent->>'decision_id'
        AND p.event_type = 'RISK_DECIDED'
        AND p.event::jsonb->'payload'->>'risk_decision_id' = d.risk_decision_id)),
    'every approval of risk is in the Passport'
  UNION ALL SELECT 11, (SELECT count(*) FROM chain
      WHERE sequence <> place OR previous_hash IS DISTINCT FROM before_hash),
    'every Passport event follows the one before it'
  UNION ALL SELECT 12, (SELECT count(*) FROM passport.decision_heads h
      FULL JOIN last_event e USING (tenant_id, decision_id)
      WHERE h.next_sequence IS DISTINCT FROM coalesce(e.sequence + 1, 0)
      OR h.head_hash IS DISTINCT FROM e.event_hash),
    'the last event of every decision is the one on record'
  UNION ALL SELECT 13, (SELECT count(*) FROM told t, moment
      WHERE NOT t.done AND t.created_at < moment.before
      AND EXISTS (SELECT 1 FROM told o WHERE o.service = t.service AND o.topic = t.topic AND o.done))
      + (SELECT count(*) FROM oms.follow_ups f, moment WHERE f.done_at IS NULL AND f.created_at < moment.before),
    'nothing that one service must tell another is waiting'
  UNION ALL SELECT 14, (SELECT count(*) FROM ledger.inbox WHERE status = 'PARKED'),
    'the ledger could use every event it was given'
  UNION ALL SELECT 15, (SELECT count(*) FROM ledger.reconciliation_cases WHERE status = 'OPEN'),
    'no account has an open difference'
)
SELECT broken, rule FROM rules ORDER BY place;
