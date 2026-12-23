#!/usr/bin/env bash
# Bring the database back to its last shipped minute.
#
#   sudo platform/backup/recover-to-latest.sh --test            prove it in a throwaway database
#   sudo platform/backup/recover-to-latest.sh --into <volume>   fill an empty Docker volume
#
# Takes the newest full copy and every later piece of the change log (ship-log.sh), and lets
# PostgreSQL replay them. The running database is never touched. --test deletes the result.
# --into leaves a volume that the database container can start on: docs/runbooks/backups.md.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/../server/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/lib.sh"
umask 077

IDENTITY="${AADHI_RESTORE_IDENTITY:-$AADHI_ETC/restore-test.agekey}"
IMAGE="${AADHI_POSTGRES_IMAGE:-timescale/timescaledb:2.17.2-pg16}"
LOG_DIR="$BACKUP_DIR/log"
PGDATA=/var/lib/postgresql/data
started_at="$(date +%s)"
[ -s "$IDENTITY" ] || die "$IDENTITY is missing"

volume=""
case "${1:-}" in
  --test) ;;
  --into)
    volume="${2:-}"
    [ -n "$volume" ] || die "name the volume to fill"
    ;;
  *) die "usage: recover-to-latest.sh --test | --into <volume>" ;;
esac

base="$(find "$LOG_DIR/base" -mindepth 1 -maxdepth 1 -type d -name '20*Z' 2>/dev/null | sort | tail -n 1)"
[ -n "$base" ] || die "there is no full copy in $LOG_DIR/base"
(cd "$base" && sha256sum --quiet -c SHA256SUMS) || die "the full copy $base is damaged"

container="aadhi-recovery-$$"
# Not in /tmp: under systemd that folder is private and Docker could not see it.
pieces="$(mktemp -d -p "$AADHI_STATE" .recovery-XXXXXX)"
temporary=""
if [ -z "$volume" ]; then
  temporary="aadhi-recovery-test-$$"
  volume="$temporary"
fi
cleanup() {
  docker rm -f "$container" >/dev/null 2>&1 || true
  [ -z "$temporary" ] || docker volume rm -f "$temporary" >/dev/null 2>&1 || true
  rm -rf "$pieces"
}
trap cleanup EXIT
docker volume create --label com.docker.compose.project=aadhi-quant \
  --label com.docker.compose.volume=pgdata "$volume" >/dev/null
inside() { docker run --rm -i --network none -v "$volume:$PGDATA" --entrypoint sh "$IMAGE" -c "$1"; }
[ "$(inside "ls -A $PGDATA | wc -l")" = 0 ] || die "the volume $volume is not empty"

say "Unpacking the full copy $(basename "$base")"
age --decrypt -i "$IDENTITY" "$base/base.tar.gz.age" \
  | inside "gzip -d | tar -x -C $PGDATA -f - && touch $PGDATA/recovery.signal && chown -R postgres:postgres $PGDATA && chmod 0700 $PGDATA"

say "Reading the change log"
count=0
for piece in "$LOG_DIR"/wal/*.gz.age; do
  [ -e "$piece" ] || break
  # Older pieces than the copy needs are harmless: PostgreSQL asks for the ones it wants.
  age --decrypt -i "$IDENTITY" "$piece" | gzip -d > "$pieces/$(basename "$piece" .gz.age)"
  count=$((count + 1))
done
chmod -R a+rX "$pieces"

say "Replaying up to the last of $count pieces"
docker run -d --name "$container" --network none -v "$volume:$PGDATA" -v "$pieces:/pieces:ro" "$IMAGE" \
  postgres -c listen_addresses= -c archive_mode=off -c "restore_command=cp /pieces/%f %p" >/dev/null
ask() { docker exec -u postgres "$container" psql -X -A -t -q -U aadhi_admin -d aadhi_quant -c "$1" 2>/dev/null; }
done_replaying=0
for _ in $(seq 1 1800); do
  if [ "$(ask 'SELECT pg_is_in_recovery()' || true)" = f ]; then done_replaying=1; break; fi
  [ "$(docker inspect -f '{{.State.Running}}' "$container")" = true ] \
    || { docker logs --tail 30 "$container"; die "the database stopped while replaying"; }
  sleep 1
done
[ "$done_replaying" -eq 1 ] || die "replaying did not finish within 30 minutes"
[ -z "${AADHI_RECOVERY_CHECK_SQL:-}" ] || say "Check: $(ask "$AADHI_RECOVERY_CHECK_SQL")"
docker stop -t 60 "$container" >/dev/null
seconds=$(($(date +%s) - started_at))

if [ -n "$temporary" ]; then
  write_metric recovery_test aadhi_recovery_test_last_success_timestamp_seconds "When recovery to the last shipped minute was last proven"
  say "Recovery works. It took $seconds seconds."
else
  say "The volume $volume holds the recovered database. It took $seconds seconds."
fi
