#!/usr/bin/env bash
# Back up the database and the server's secrets, encrypted.
#
#   sudo platform/backup/backup.sh
#
# Runs every hour from a timer and before every deployment. Each run makes, in
# /var/backups/aadhi/<UTC time>/ :
#   database.dump.age   the whole database (pg_dump, custom format)
#   roles.sql.age       the database roles
#   secrets.tar.age     /etc/aadhi/secrets, so a lost server can be rebuilt
#   rows.txt            how many rows each table had (not secret; used by the restore test)
#   SHA256SUMS
# Everything is encrypted with age for two readers: the owner's key, which is never on this
# server, and the server's restore-test key. Nothing unencrypted touches the disk: the dump
# is piped straight into age. Then the folder is copied to the second location, if one is
# set up, and old backups are removed.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/../server/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/lib.sh"
umask 077

# During a load test the database that runs is a throwaway one (load-window.sh).
[ ! -e "$AADHI_STATE/load-window" ] || die "a load test is running: this is not the real database"
KEEP_DAYS="${AADHI_BACKUP_KEEP_DAYS:-14}"
[ -s "$RECIPIENTS" ] || die "$RECIPIENTS is missing: it must hold the owner's age public key (docs/runbooks/backups.md)"
# Two readers: the server's restore-test key alone would leave the owner unable to open a
# backup once the server is lost.
[ "$(grep -c '^age1' "$RECIPIENTS")" -ge 2 ] \
  || die "$RECIPIENTS must hold the owner's age public key as well as this server's"

mkdir -p "$BACKUP_DIR"
exec 8> "$BACKUP_DIR/.lock"
flock -n 8 || die "another backup is running"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
work="$BACKUP_DIR/.partial-$stamp"
final="$BACKUP_DIR/$stamp"
mkdir "$work"
trap 'rm -rf "$work"' EXIT

seal() { age --encrypt -R "$RECIPIENTS" -o "$1"; }

say "Dumping the database"
row_counts > "$work/rows.txt"
pg_tool pg_dump --format=custom --compress=6 | seal "$work/database.dump.age"
if [ -n "${AADHI_BACKUP_SOURCE_DSN:-}" ]; then
  pg_dumpall -d "$AADHI_BACKUP_SOURCE_DSN" --roles-only | seal "$work/roles.sql.age"
else
  docker exec -i -u postgres "$(postgres_container)" pg_dumpall -U aadhi_admin --roles-only | seal "$work/roles.sql.age"
fi
if [ -d "$AADHI_SECRETS_DIR" ]; then
  tar -C "$AADHI_ETC" -cf - "$(basename "$AADHI_SECRETS_DIR")" | seal "$work/secrets.tar.age"
fi

[ -s "$work/database.dump.age" ] || die "the database dump is empty"
(cd "$work" && sha256sum -- ./*.age rows.txt > SHA256SUMS)
mv "$work" "$final"
trap - EXIT
write_metric backup aadhi_backup_last_success_timestamp_seconds "When the last backup finished"
say "Backup $stamp is complete ($(du -sh "$final" | cut -f1))"

# Second location: any storage rclone can reach. Set AADHI_BACKUP_REMOTE in
# /etc/aadhi/server.env (for example "offsite:aadhi-quant-backups") after configuring
# /etc/aadhi/rclone.conf. Only encrypted files are sent.
if [ -n "${AADHI_BACKUP_REMOTE:-}" ]; then
  say "Copying to the second location"
  rclone --config "$AADHI_ETC/rclone.conf" copy "$final" "$AADHI_BACKUP_REMOTE/$stamp"
  rclone --config "$AADHI_ETC/rclone.conf" check "$final" "$AADHI_BACKUP_REMOTE/$stamp" --one-way
  write_metric backup_offsite aadhi_backup_last_offsite_timestamp_seconds "When a backup last reached the second location"
  rclone --config "$AADHI_ETC/rclone.conf" delete "$AADHI_BACKUP_REMOTE" --min-age "${AADHI_BACKUP_REMOTE_KEEP_DAYS:-35}d" --rmdirs || true
else
  say "No second location is set up yet: this backup exists on this server only."
fi

# Keep every backup of the last two days and one a day before that, for KEEP_DAYS days.
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*Z' -mtime "+$KEEP_DAYS" -exec rm -rf {} +
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*Z' -mtime +1 ! -name '*T00*Z' -exec rm -rf {} +
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '.partial-*' -mmin +120 -exec rm -rf {} +
