-- What the monitoring reads out of the database, every minute (V3-17.01, ADR 0037).
--
-- Counts, ages and ratios over the whole platform. No line names a workspace, an account or a
-- person. Read-only: write-monitors.sh runs this in a read-only transaction. The variable
-- topics is the list of topics that have a subscriber (AADHI_EVENT_ROUTES).
\pset format unaligned
\pset tuples_only on

-- Passport signer ------------------------------------------------------------------------------
SELECT 'aadhi_passport_unsigned_approvals ' || count(*)
FROM risk.risk_decisions d
WHERE d.outcome = 'APPROVED' AND d.decided_at > now() - interval '1 day'
  AND NOT EXISTS (
    SELECT 1 FROM passport.passport_events e
    WHERE e.tenant_id = d.tenant_id AND e.event_hash = d.decision->>'passport_event_hash');

-- Intake lag: the age of the oldest event a subscriber has not taken yet, per sending service.
SELECT format('aadhi_event_oldest_waiting_seconds{service="%s"} %s', waiting.service,
              coalesce(round(extract(epoch FROM now() - waiting.since)), 0))
FROM (
  SELECT s.service, min(o.since) AS since
  FROM unnest(ARRAY['control','data','ingress','ledger','oms','passport','replay','research','risk','risk_audit','tca']) AS s (service)
  LEFT JOIN (
    SELECT 'control' AS service, (envelope::jsonb->>'ingest_time')::timestamptz AS since, topic FROM control.outbox WHERE published_at IS NULL
    UNION ALL SELECT 'data', (envelope::jsonb->>'ingest_time')::timestamptz, envelope::jsonb->>'event_type' FROM data.outbox WHERE published_at IS NULL
    UNION ALL SELECT 'ingress', (envelope::jsonb->>'ingest_time')::timestamptz, envelope::jsonb->>'event_type' FROM ingress.outbox WHERE published_at IS NULL
    UNION ALL SELECT 'ledger', (envelope::jsonb->>'ingest_time')::timestamptz, envelope::jsonb->>'event_type' FROM ledger.outbox WHERE published_at IS NULL
    UNION ALL SELECT 'oms', (envelope::jsonb->>'ingest_time')::timestamptz, topic FROM oms.outbox WHERE published_at IS NULL
    UNION ALL SELECT 'passport', (envelope::jsonb->>'ingest_time')::timestamptz, envelope::jsonb->>'event_type' FROM passport.outbox WHERE published_at IS NULL
      -- Every decision record waits here for good while its topics have no subscriber. Then none is read.
      AND EXISTS (SELECT 1 FROM unnest(string_to_array(:'topics', ',')) AS t (topic) WHERE t.topic LIKE 'passport.%')
    UNION ALL SELECT 'replay', (envelope::jsonb->>'ingest_time')::timestamptz, topic FROM replay.outbox WHERE published_at IS NULL
    UNION ALL SELECT 'research', (envelope::jsonb->>'ingest_time')::timestamptz, topic FROM research.outbox WHERE published_at IS NULL
    UNION ALL SELECT 'risk', (envelope::jsonb->>'ingest_time')::timestamptz, topic FROM risk.outbox WHERE published_at IS NULL
    -- Risk's own entries for the audit trail go another way and always have a reader.
    UNION ALL SELECT 'risk_audit', created_at, NULL FROM risk.audit_outbox WHERE delivered_at IS NULL
    UNION ALL SELECT 'tca', (envelope::jsonb->>'ingest_time')::timestamptz, envelope::jsonb->>'event_type' FROM tca.outbox WHERE published_at IS NULL
  ) o ON o.service = s.service AND (o.topic = ANY (string_to_array(:'topics', ',')) OR o.topic IS NULL)
  GROUP BY s.service
) AS waiting;

-- Trading availability (V3-17.04): the orders of the last 30 days, and those that ended because
-- a service did not answer: no record could be started, risk gave no decision, the decision could
-- not be signed, risk did not get the instrument or the account from their services, or risk did not
-- confirm before sending. Refusing them was safe and still counts
-- against the target. A refusal by a rule is an answer, also when the rule misses something that
-- only the person can add.
SELECT 'aadhi_orders_asked ' || count(*) || E'\n' ||
       'aadhi_orders_unanswered ' || count(*) FILTER (WHERE o.reason_codes @> '["INCOMPLETE_EVIDENCE"]'
         AND (o.state = 'REJECTED' OR o.risk_decision_id IS NULL
              OR d.decision->'checks' @> '[{"check": "decision_recorded", "passed": false}]'
              OR d.decision->'checks' @> '[{"check": "instrument_active", "passed": false}]'
              OR d.decision->'checks' @> '[{"check": "account_state", "passed": false}]'))
FROM oms.orders o
LEFT JOIN risk.risk_decisions d ON d.tenant_id = o.tenant_id AND d.risk_decision_id = o.risk_decision_id
WHERE o.created_at > now() - interval '30 days';

-- Replay isolation, and the same for every other service: what a service's database role could
-- reach beyond its own schema. More than 0 means that somebody widened a role.
SELECT format('aadhi_role_reaches_too_far{service="%s"} %s', substr(r.rolname, 5),
              (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole)::int
              + (SELECT count(*) FROM pg_auth_members m WHERE m.member = r.oid)
              + (SELECT count(*) FROM pg_namespace n
                 WHERE EXISTS (SELECT 1 FROM pg_roles o WHERE o.rolname = 'svc_' || n.nspname)
                   AND n.nspname <> substr(r.rolname, 5)
                   AND has_schema_privilege(r.oid, n.oid, 'USAGE, CREATE')))
FROM pg_roles r WHERE r.rolname LIKE 'svc\_%';

-- Tables that hold a workspace's rows without the database keeping workspaces apart.
SELECT 'aadhi_tenant_tables_unprotected ' || count(*)
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'tenant_id' AND NOT a.attisdropped
WHERE c.relkind IN ('r', 'p') AND NOT (c.relrowsecurity AND c.relforcerowsecurity)
  AND EXISTS (SELECT 1 FROM pg_roles o WHERE o.rolname = 'svc_' || n.nspname);

-- Cost calibration: what trades cost against what the cost model expected, over 30 days. Only
-- where at least 50 trades can be compared.
SELECT format('aadhi_cost_actual_to_expected_ratio{venue="%s",asset_class="%s",currency="%s"} %s',
              regexp_replace(venue_id, '[^A-Za-z0-9_-]', '', 'g'), regexp_replace(asset_class, '[^A-Za-z0-9_-]', '', 'g'),
              regexp_replace(currency, '[^A-Za-z0-9_-]', '', 'g'),
              round(sum(actual_explicit + actual_slippage) / sum(expected_explicit + expected_slippage), 4))
FROM research.cost_observations
WHERE NOT superseded AND executed_at > now() - interval '30 days'
  AND actual_explicit + actual_slippage + expected_explicit + expected_slippage IS NOT NULL
GROUP BY venue_id, asset_class, currency
HAVING count(*) >= 50 AND sum(expected_explicit + expected_slippage) > 0;

-- Policy expiry: orders approved on a permission that had ended (must be 0), and running bots
-- whose permission has ended or ends within three days. Past its end date, but not once it was
-- withdrawn, a permission still covers an order that risk recorded as only reducing (ADR 0055).
SELECT 'aadhi_approvals_on_ended_permission ' || count(*)
FROM risk.risk_decisions d
JOIN risk.mandates m ON m.tenant_id = d.tenant_id AND m.mandate_id = d.decision->>'mandate_id'
WHERE d.outcome = 'APPROVED' AND d.decided_at > now() - interval '1 day'
  AND d.decided_at >= least(m.expires_at, coalesce(m.revoked_at, 'infinity'))
  AND NOT (d.decided_at < coalesce(m.revoked_at, 'infinity')
           AND d.decision->'checks' @> '[{"check": "mandate_not_expired", "passed": true, "observed": "ended, only reduces the position"}]');
SELECT 'aadhi_running_bots_permission_ending ' || count(*)
FROM oms.bots b
JOIN risk.mandates m ON m.tenant_id = b.tenant_id AND m.mandate_id = b.mandate_id
WHERE b.state IN ('STARTING', 'RUNNING')
  AND (m.revoked_at IS NOT NULL OR m.expires_at < now() + interval '3 days');
-- Connectors and legal rules (ADR 0049) that ended or end within fourteen days, by their newest
-- record. One that somebody suspended is a decision, not a surprise, and is left out.
SELECT 'aadhi_permits_ending ' || count(*)
FROM (SELECT DISTINCT ON (kind, subject) suspended, valid_until
      FROM risk.permits ORDER BY kind, subject, version DESC) p
WHERE NOT p.suspended AND p.valid_until < now() + interval '14 days';

-- Customers' alerts by email (ADR 0087): the age of the oldest email that was tried and has not
-- left. An email is given up within three hours, so while the mailbox fails there is always one.
SELECT 'aadhi_email_oldest_waiting_seconds ' || coalesce(round(extract(epoch FROM now() - min(created_at))), 0)
FROM control.emails
WHERE sent_at IS NULL AND given_up_at IS NULL AND tries > 0 AND created_at > now() - interval '12 hours';

-- The daily test of every autopilot that is on (ADR 0051). Missed: it was due more than an hour
-- ago and was neither made nor tried. Failed: the last attempt could not be completed, and the
-- next one comes six hours after it. The time is that of the oldest last completed test, the
-- plan's own tests included, and is left out while no autopilot is on.
WITH pilots AS MATERIALIZED (
  SELECT g.autopilot_due_at AS due, r.plan->'autopilot' AS pilot, r.plan->>'finished_at' AS finished_at
  FROM research.guided_starts g CROSS JOIN LATERAL (SELECT g.record::jsonb AS plan) r
  WHERE g.autopilot_due_at IS NOT NULL
)
SELECT 'aadhi_autopilots_on ' || count(*) || E'\n' ||
       'aadhi_autopilot_tests_missed ' || count(*) FILTER (WHERE due < now() - interval '1 hour') || E'\n' ||
       'aadhi_autopilot_tests_failed ' || count(*) FILTER (WHERE pilot->>'last_tried_at' IS DISTINCT FROM pilot->>'last_checked_at') || E'\n' ||
       'aadhi_autopilot_choices{choice="passed"} ' || count(*) FILTER (WHERE pilot->>'selected_candidate_id' IS NOT NULL AND pilot->>'practice' = 'false') || E'\n' ||
       'aadhi_autopilot_choices{choice="practice"} ' || count(*) FILTER (WHERE pilot->>'selected_candidate_id' IS NOT NULL AND pilot->>'practice' = 'true') || E'\n' ||
       'aadhi_autopilot_choices{choice="none"} ' || count(*) FILTER (WHERE pilot->>'selected_candidate_id' IS NULL) ||
       coalesce(E'\n' || 'aadhi_autopilot_last_test_timestamp_seconds ' || round(extract(epoch FROM
         min(coalesce(pilot->>'last_checked_at', finished_at, pilot->>'turned_on_at')::timestamptz))), '')
FROM pilots;
