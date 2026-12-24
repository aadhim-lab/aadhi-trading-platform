#!/usr/bin/env bash
# Write what monitors.sql counts to where the monitoring reads it. Every minute, from a timer.
#
#   sudo platform/monitoring/write-monitors.sh
#
# If a count cannot be made, the last numbers stay and the alert MonitorsNotRunning says that
# they are old.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/../server/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/../backup/lib.sh"

# Only events that somebody subscribes to can be late. The others stay where they are.
topics="$(grep -oE '"[a-z_.]+/v[0-9]+": \["http' "$HERE/../compose/docker-compose.server.yml" \
  | cut -d'"' -f2 | paste -sd, -)"
[ -n "$topics" ] || die "no event routes found"

mkdir -p "$METRICS_DIR"
new="$METRICS_DIR/monitors.prom.tmp"
trap 'rm -f "$new"' EXIT
{
  printf 'BEGIN TRANSACTION READ ONLY;\nSET LOCAL statement_timeout = %s;\n' "'20s'"
  cat "$HERE/monitors.sql"
  printf 'COMMIT;\n'
} | pg_tool psql -X -q -v ON_ERROR_STOP=1 -v "topics=$topics" > "$new"
printf 'aadhi_monitors_last_success_timestamp_seconds %s\n' "$(date +%s)" >> "$new"
chmod 0644 "$new"
mv "$new" "$METRICS_DIR/monitors.prom"
