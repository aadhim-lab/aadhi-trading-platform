#!/usr/bin/env bash
# Ship the database's change log, so that a lost server loses minutes and not an hour.
#
#   sudo platform/backup/ship-log.sh          every minute, from a timer
#   sudo platform/backup/ship-log.sh --base   once a day: a full copy the log builds on
#
# PostgreSQL closes a piece of its log at least once a minute while something changes, and
# puts it in /var/lib/aadhi/wal. This script encrypts each piece for the same two readers as
# a backup, copies it to the second location and then removes the original. Together with
# the newest full copy, the pieces bring the database back to its last shipped minute:
# recover-to-latest.sh.
#
# In /var/backups/aadhi/log/ :   base/<UTC time>/base.tar.gz.age, SHA256SUMS
#                                wal/<name>.gz.age
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/../server/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/lib.sh"
umask 077

# During a load test the database that runs is a throwaway one (load-window.sh).
[ ! -e "$AADHI_STATE/load-window" ] || die "a load test is running: this is not the real database"
KEEP_DAYS="${AADHI_LOG_KEEP_DAYS:-3}"
WAL_IN="$AADHI_STATE/wal"
LOG_DIR="$BACKUP_DIR/log"
[ "$(grep -c '^age1' "$RECIPIENTS" 2>/dev/null)" -ge 2 ] \
  || die "$RECIPIENTS must hold the owner's age public key as well as this server's"
mkdir -p "$LOG_DIR/base" "$LOG_DIR/wal"

remote() { rclone --config "$AADHI_ETC/rclone.conf" "$@"; }
seal() { gzip -1 | age --encrypt -R "$RECIPIENTS" -o "$1"; }

full_copy() {
  local stamp work
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  work="$LOG_DIR/base/.partial-$stamp"
  mkdir "$work"
  say "Making a full copy of the database"
  docker exec -u postgres "$(postgres_container)" \
    pg_basebackup -U aadhi_admin -D - --format=tar --wal-method=fetch --checkpoint=fast \
    | seal "$work/base.tar.gz.age" || { rm -rf "$work"; die "the full copy failed"; }
  (cd "$work" && sha256sum base.tar.gz.age > SHA256SUMS)
  mv "$work" "$LOG_DIR/base/$stamp"
  [ -z "${AADHI_BACKUP_REMOTE:-}" ] || remote copy "$LOG_DIR/base/$stamp" "$AADHI_BACKUP_REMOTE/log/base/$stamp"
  write_metric log_base aadhi_log_base_last_success_timestamp_seconds "When the full copy that the change log builds on was made"
  say "Full copy $stamp is complete ($(du -sh "$LOG_DIR/base/$stamp" | cut -f1))"

  # Keep the copies of the last days and the log since the oldest of them. The newest copy
  # is always kept, however old it is.
  local newest oldest since
  newest="$(find "$LOG_DIR/base" -mindepth 1 -maxdepth 1 -name '20*Z' | sort | tail -n 1)"
  find "$LOG_DIR/base" -mindepth 1 -maxdepth 1 -name '20*Z' -mtime "+$KEEP_DAYS" ! -path "$newest" -exec rm -rf {} +
  oldest="$(find "$LOG_DIR/base" -mindepth 1 -maxdepth 1 -name '20*Z' | sort | head -n 1)"
  since="$(($(stat -c %Y "$oldest/base.tar.gz.age") - 3600))" # a copy holds the log of its own making
  find "$LOG_DIR/wal" -type f ! -newermt "@$since" -delete
  if [ -n "${AADHI_BACKUP_REMOTE:-}" ]; then
    remote delete "$AADHI_BACKUP_REMOTE/log" --min-age "$((KEEP_DAYS + 2))d" --rmdirs || true
  fi
}

# hand_on: ship what PostgreSQL has handed over, and add it to SHIPPED.
hand_on() {
  local piece name
  for piece in "$WAL_IN"/*; do
    name="$(basename "$piece")"
    # Finished pieces only. PostgreSQL gives a piece its real name when it is complete.
    [[ "$name" =~ ^[0-9A-F]{8}(\.history|[0-9A-F]{16}(\.[0-9A-F]{8}\.backup)?)$ ]] || continue
    seal "$LOG_DIR/wal/.partial-$name" < "$piece"
    mv "$LOG_DIR/wal/.partial-$name" "$LOG_DIR/wal/$name.gz.age"
    if [ -n "${AADHI_BACKUP_REMOTE:-}" ]; then
      remote copyto "$LOG_DIR/wal/$name.gz.age" "$AADHI_BACKUP_REMOTE/log/wal/$name.gz.age"
    fi
    rm -f "$piece"
    SHIPPED=$((SHIPPED + 1))
  done
}

ship() {
  local waiting attempt
  SHIPPED=0
  # Two or more finished pieces inside the database mean that it cannot hand them over. But it
  # hands them over one after another, and a full copy finishes several at once. So they get a
  # while, and what comes out in that time is shipped too.
  for attempt in $(seq 1 15); do
    hand_on
    waiting="$(printf "SELECT count(*) FROM pg_ls_archive_statusdir() WHERE name LIKE '%%.ready'" \
      | pg_tool psql -X -A -t -q -v ON_ERROR_STOP=1)"
    [[ "$waiting" =~ ^[0-9]+$ ]] || die "the database does not say how many pieces of the change log wait"
    [ "$waiting" -gt 1 ] || break
    [ "$attempt" -lt 15 ] || die "$waiting pieces of the change log are waiting inside the database"
    sleep 1
  done
  hand_on # what came out between the last look and the count
  write_metric log_shipped aadhi_log_shipped_timestamp_seconds "When every finished piece of the change log was last known to be safe"
  [ "$SHIPPED" -eq 0 ] || say "Shipped $SHIPPED piece(s) of the change log"
}

exec 7> "$LOG_DIR/.lock"
if [ "${1:-}" = "--base" ]; then
  flock -w 300 7 || die "another run does not finish"
  full_copy
else
  flock -n 7 || exit 0
fi
ship
