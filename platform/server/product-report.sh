#!/usr/bin/env bash
# Which screens are used, by the people who allowed counting it (ADR 0038).
#
#   sudo platform/server/product-report.sh
#
# Totals over all workspaces. A group of fewer than 5 people is never shown with its number.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/../backup/lib.sh"

pg_tool psql -X -q -v ON_ERROR_STOP=1 -P pager=off <<'SQL'
BEGIN TRANSACTION READ ONLY;
\pset footer off
\echo Screens of the last 30 days
SELECT screen,
       CASE WHEN count(DISTINCT user_id) < 5 THEN 'fewer than 5' ELSE count(DISTINCT user_id)::text END AS people,
       CASE WHEN count(DISTINCT user_id) < 5 THEN '' ELSE sum(opened)::text END AS opened
FROM control.product_use WHERE day > current_date - 30
GROUP BY screen ORDER BY (count(DISTINCT user_id) >= 5) DESC, count(DISTINCT user_id) * (count(DISTINCT user_id) >= 5)::int DESC, screen;

\echo People by the week they were first counted, and how many of them came back
WITH first AS (
  SELECT user_id, min(day) AS day FROM control.product_use GROUP BY user_id
), weeks AS (
  SELECT DISTINCT f.user_id, date_trunc('week', f.day)::date AS week, (u.day - f.day) / 7 AS later
  FROM first f JOIN control.product_use u USING (user_id)
), counts AS (
  SELECT week, count(DISTINCT user_id) AS people,
         count(*) FILTER (WHERE later = 1) AS w1, count(*) FILTER (WHERE later = 2) AS w2,
         count(*) FILTER (WHERE later = 3) AS w3, count(*) FILTER (WHERE later = 4) AS w4
  FROM weeks GROUP BY week
)
SELECT week AS first_week, people, shown.*
FROM counts, LATERAL (
  SELECT CASE WHEN w1 < 5 THEN 'fewer than 5' ELSE w1::text END AS a_week_later,
         CASE WHEN w2 < 5 THEN 'fewer than 5' ELSE w2::text END AS two_weeks,
         CASE WHEN w3 < 5 THEN 'fewer than 5' ELSE w3::text END AS three_weeks,
         CASE WHEN w4 < 5 THEN 'fewer than 5' ELSE w4::text END AS four_weeks) shown
WHERE people >= 5 ORDER BY week;
COMMIT;
SQL
