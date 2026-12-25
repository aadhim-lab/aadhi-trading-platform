# Shared by backup.sh and restore-test.sh. Sourced, never run.
# shellcheck shell=bash
#
# On the server the database is reached inside its container. For the automated test of
# these scripts (platform/platform_tests) AADHI_BACKUP_SOURCE_DSN points at a throwaway database and
# the PostgreSQL tools on the machine are used instead.

# shellcheck disable=SC2034
BACKUP_DIR="${AADHI_BACKUP_DIR:-/var/backups/aadhi}"
METRICS_DIR="${AADHI_METRICS_DIR:-$AADHI_STATE/metrics}"
# shellcheck disable=SC2034
RECIPIENTS="${AADHI_BACKUP_RECIPIENTS:-$AADHI_ETC/backup-recipients.txt}"

pg_tool() {
  local tool="$1"
  shift
  if [ -n "${AADHI_BACKUP_SOURCE_DSN:-}" ]; then
    "$tool" -d "$AADHI_BACKUP_SOURCE_DSN" "$@"
  else
    docker exec -i -u postgres "$(postgres_container)" "$tool" -U aadhi_admin -d aadhi_quant "$@"
  fi
}

postgres_container() {
  local id
  id="$(docker ps -q --filter label=com.docker.compose.project=aadhi-quant \
    --filter label=com.docker.compose.service=postgres | head -n 1)"
  [ -n "$id" ] || die "the database container is not running"
  printf '%s' "$id"
}

# One line per table: "<schema>.<table> <exact row count>". Written next to a backup and
# compared after a test restore, so "the backup restores" means "the same rows came back".
ROW_COUNT_SQL="
SELECT format('%I.%I %s', schemaname, tablename,
              (xpath('/row/n/text()', query_to_xml(
                 format('SELECT count(*) AS n FROM %I.%I', schemaname, tablename), false, true, '')))[1]::text)
FROM pg_tables
WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
  AND schemaname NOT LIKE '\_timescaledb%' AND schemaname NOT LIKE 'timescaledb%'
ORDER BY 1;
"
row_counts() { printf '%s' "$ROW_COUNT_SQL" | pg_tool psql -X -A -t -q -v ON_ERROR_STOP=1; }

# write_metric <file> <name> <help>: set a timestamp the monitoring reads.
write_metric() {
  install -d -m 0755 "$METRICS_DIR"
  printf '# HELP %s %s\n# TYPE %s gauge\n%s %s\n' "$2" "$3" "$2" "$2" "$(date +%s)" > "$METRICS_DIR/$1.prom.tmp"
  # The callers keep what they write to themselves (umask 077). The monitoring reads these files
  # as another user, and what it cannot read counts as never done. They hold times only.
  chmod 0644 "$METRICS_DIR/$1.prom.tmp"
  mv "$METRICS_DIR/$1.prom.tmp" "$METRICS_DIR/$1.prom"
  chmod 0644 "$METRICS_DIR"/*.prom # those from before this rule
}
