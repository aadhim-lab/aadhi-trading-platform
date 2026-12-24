#!/usr/bin/env bash
# Send the newest backup to another server, once a night.
#
#   platform/offsite/copy-offsite.sh setup <address>[:<ssh port>]   once, as root
#   platform/offsite/copy-offsite.sh                                from the timer
#
# For a second location that is a server with its own work to do. (A storage bucket needs
# none of this: set AADHI_BACKUP_REMOTE, docs/runbooks/backups.md.) The other server decides:
# it can say "not now" when it needs its memory, and then the next hour of the night is tried.
# The files were encrypted when the backup was made. See receiver.sh for the other end.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/../server/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/../backup/lib.sh"
umask 077

KEYS="$AADHI_ETC/offsite"
DONE="$AADHI_STATE/offsite-last"
HOURS_BETWEEN=18

connect() { # what the other end reads is on standard input, what it says on standard output
  ssh -T -i "$KEYS/ssh" -p "${AADHI_OFFSITE##*:}" -o IdentitiesOnly=yes -o BatchMode=yes \
    -o UserKnownHostsFile="$KEYS/known_hosts" -o StrictHostKeyChecking=yes -o ConnectTimeout=20 \
    -o ServerAliveInterval=30 -o ServerAliveCountMax=10 "aadhi-copies@${AADHI_OFFSITE%:*}"
}

setup() {
  local address="${1:-}" port=22 code commit from
  [ "$address" = "${address%%:*}" ] || { port="${address##*:}"; address="${address%%:*}"; }
  [[ "$address" =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ && "$port" =~ ^[0-9]+$ ]] \
    || die "usage: copy-offsite.sh setup <address>[:<ssh port>]"
  need_root
  load_server_env
  install -d -m 0700 "$KEYS"
  [ -s "$KEYS/ssh" ] || ssh-keygen -q -t ed25519 -N '' -C '' -f "$KEYS/ssh"
  commit="$(git -C "$AADHI_REPO" rev-parse HEAD)"
  # The address that the other server will see.
  from="$(ip -o route get "$(getent ahostsv4 "$address" | awk 'NR == 1 { print $1 }')" | grep -oP 'src \K\S+')"
  printf '\nPaste these two lines on the OTHER server, as root:\n\n'
  printf 'curl -fsSo /root/receiver.sh %s/%s/platform/offsite/receiver.sh\n' \
    "${AADHI_RAW:-https://raw.githubusercontent.com/$(printf '%s' "$AADHI_REGISTRY" | cut -d/ -f2-3)}" "$commit"
  printf "bash /root/receiver.sh setup '%s' %s\n\n" "$(cut -d' ' -f1,2 "$KEYS/ssh.pub")" "$from"
  printf 'Then paste here the code it shows (SHA256:...) and press Enter: '
  IFS= read -r code
  ssh-keyscan -T 20 -t ed25519 -p "$port" "$address" > "$KEYS/known_hosts.new" 2>/dev/null \
    || die "$address does not answer on port $port"
  [ "$(ssh-keygen -lf "$KEYS/known_hosts.new" | cut -d' ' -f2)" = "${code//[[:space:]]/}" ] \
    || die "that is not the code of the server that answers at $address"
  mv "$KEYS/known_hosts.new" "$KEYS/known_hosts"
  AADHI_OFFSITE="$address:$port"
  say "The other server says: $(printf 'check\n' | connect)"
  sed -i '/^AADHI_OFFSITE=/d' "$AADHI_ETC/server.env"
  printf 'AADHI_OFFSITE=%s\n' "$AADHI_OFFSITE" >> "$AADHI_ETC/server.env"
  if [ -d /run/systemd/system ]; then
    install -m 0644 "$HERE/aadhi-offsite.service" "$HERE/aadhi-offsite.timer" /etc/systemd/system/
    systemctl daemon-reload
    systemctl enable --now aadhi-offsite.timer >/dev/null 2>&1
  fi
  say "Done. The first copy is made tonight, after 22:00 UTC."
}

copy() {
  local newest sha size answer result=0
  load_server_env
  : "${AADHI_OFFSITE:?run copy-offsite.sh setup first}"
  if [ -n "$(find "$DONE" -mmin "-$((HOURS_BETWEEN * 60))" 2>/dev/null)" ]; then
    say "Tonight's copy was made already."
    return 0
  fi
  newest="$(find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d -name '20*Z' | sort | tail -n 1)"
  [ -n "$newest" ] || die "there is no backup to copy"
  (cd "$newest" && sha256sum --quiet -c SHA256SUMS) || die "a file of $newest is damaged"
  pack() { tar --sort=name --owner=0 --group=0 --numeric-owner -C "$BACKUP_DIR" -cf - "$(basename "$newest")"; }
  sha="$(pack | sha256sum | cut -d' ' -f1)"
  size="$(pack | wc -c)"
  say "Copying $(basename "$newest") ($((size / 1048576 + 1)) MB)"
  answer="$({ printf 'copy %s %s\n' "$sha" "$size"; pack 2>/dev/null; } | connect)" || result=$?
  case "$answer" in
    *"STORED $sha"*)
      touch "$DONE"
      write_metric backup_offsite aadhi_backup_last_offsite_timestamp_seconds "When a backup last reached the second location"
      say "The copy arrived whole."
      ;;
    *LATER:*) say "The other server has no room for this now. It is tried again in an hour. (${answer##*LATER: })" ;;
    *) die "the copy did not arrive (${answer:-no answer}, $result)" ;;
  esac
}

case "${1:-}" in
  setup) shift; setup "$@" ;;
  '') copy ;;
  *) die "usage: copy-offsite.sh [setup <address>]" ;;
esac
exit 0
