#!/usr/bin/env bash
# Prove that the newest backup can be restored.
#
#   sudo platform/backup/restore-test.sh              test the newest backup
#   sudo platform/backup/restore-test.sh <folder>     test that backup
#
# Runs every night from a timer. It checks the checksums, decrypts the backup with the
# server's restore-test key, restores it into a throwaway database that has no network and
# is deleted afterwards, and compares the number of rows of every table with what was
# recorded when the backup was made. The running database is never touched.
#
# A real recovery uses the same steps with the real database as the target:
# docs/runbooks/backups.md.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/../server/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/lib.sh"
umask 077

IDENTITY="${AADHI_RESTORE_IDENTITY:-$AADHI_ETC/restore-test.agekey}"
IMAGE="${AADHI_POSTGRES_IMAGE:-timescale/timescaledb:2.17.2-pg16}"
[ -s "$IDENTITY" ] || die "$IDENTITY is missing"

backup="${1:-}"
if [ -z "$backup" ]; then
  backup="$(find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*Z' | sort | tail -n 1)"
fi
if [ -z "$backup" ] || [ ! -d "$backup" ]; then die "there is no backup to test"; fi
say "Testing $backup"

(cd "$backup" && sha256sum --quiet -c SHA256SUMS) || die "a file of this backup is damaged"

container=""
cleanup() { [ -z "$container" ] || docker rm -f -v "$container" >/dev/null 2>&1 || true; }
trap cleanup EXIT

if [ -n "${AADHI_RESTORE_TARGET_DSN:-}" ]; then
  # The automated test of this script supplies an empty throwaway database.
  target_psql() { psql -X -q -v ON_ERROR_STOP=1 -d "$AADHI_RESTORE_TARGET_DSN" "$@"; }
  target_restore() { pg_restore --exit-on-error -d "$AADHI_RESTORE_TARGET_DSN"; }
else
  container="aadhi-restore-test-$$"
  docker run -d --name "$container" --network none --tmpfs /var/lib/postgresql/data \
    -e POSTGRES_USER=aadhi_admin -e POSTGRES_DB=aadhi_quant -e POSTGRES_HOST_AUTH_METHOD=trust \
    "$IMAGE" >/dev/null
  # The image first starts a server for its own set-up, reachable only through the local
  # socket, and then restarts. Asking over TCP waits for the real one.
  started=0
  for _ in $(seq 1 120); do
    if docker exec "$container" pg_isready -q -h 127.0.0.1 -U aadhi_admin -d aadhi_quant; then started=1; break; fi
    sleep 1
  done
  [ "$started" -eq 1 ] || die "the throwaway database did not start"
  target_psql() { docker exec -i "$container" psql -X -q -v ON_ERROR_STOP=1 -U aadhi_admin -d aadhi_quant "$@"; }
  target_restore() { docker exec -i "$container" pg_restore --exit-on-error -U aadhi_admin -d aadhi_quant; }
fi

open() { age --decrypt -i "$IDENTITY" "$1"; }

say "Restoring into a throwaway database"
# Roles first, because tables and policies name them. Roles that exist already are kept.
open "$backup/roles.sql.age" | grep -E '^(CREATE|ALTER) ROLE svc_|^(CREATE|ALTER) ROLE aadhi_monitor' \
  | sed -E 's/^CREATE ROLE ([a-z_]+);$/DO $$ BEGIN CREATE ROLE \1; EXCEPTION WHEN duplicate_object THEN NULL; END $$;/' \
  | target_psql
timescale="$(target_psql -A -t -c "SELECT count(*) FROM pg_extension WHERE extname = 'timescaledb'")"
[ "$timescale" = 0 ] || target_psql -c "SELECT timescaledb_pre_restore()" >/dev/null
open "$backup/database.dump.age" | target_restore
[ "$timescale" = 0 ] || target_psql -c "SELECT timescaledb_post_restore()" >/dev/null

say "Comparing every table with the backup's record"
restored="$(mktemp)"
printf '%s' "$ROW_COUNT_SQL" | target_psql -A -t > "$restored"
if ! diff -u "$backup/rows.txt" "$restored"; then
  rm -f "$restored"
  die "the restored database does not match the backup's record"
fi
tables="$(wc -l < "$restored")"
rm -f "$restored"

write_metric restore_test aadhi_restore_test_last_success_timestamp_seconds "When a backup was last proven restorable"
say "Backup $(basename "$backup") restores correctly: $tables tables match."
