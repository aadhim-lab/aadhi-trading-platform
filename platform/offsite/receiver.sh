#!/usr/bin/env bash
# The other end of the nightly backup copy: runs on a server that has its own work to do, and
# must never notice this. One file, because it is all that goes there.
#
#   receiver.sh setup '<ssh key>' <address of the sender>   as root; copy-offsite.sh prints it
#   receiver.sh remove                                      as root; the copies are kept
#
# What setup adds: an account that can do nothing but hand one backup a night to this script,
# and limits for that account. It changes no SSH setting, restarts nothing, opens no port
# and touches no other account and no other key.
#
# How it stays out of the way: at most half a processor core's worth of lowest-priority work
# and 512 MB; nothing is taken while less than 4 GB of memory is free, also not half way; at
# most about 16 MB a second; at most 20 GB of disk. If memory runs out all the same, the
# system ends this first.
#
# How the copies stay safe: they arrive encrypted and no key to them is here. The sender
# cannot read, change, replace or delete one, and can add only one a night. Copies older than
# 14 days are removed here, but never the newest three.
set -euo pipefail
umask 077

ACCOUNT=aadhi-copies
HOME_DIR=/var/lib/aadhi-copies
PROGRAM=/usr/local/lib/aadhi-copies/receiver.sh
STORE="${AADHI_COPIES_DIR:-$HOME_DIR/copies}"
MEMINFO="${AADHI_COPIES_MEMINFO:-/proc/meminfo}"
FREE_MEMORY_MB=4096
MOST_MB=20480
KEEP_DAYS=14
KEEP_AT_LEAST=3
HOURS_BETWEEN=18
CHUNK_MB=8

say() { printf '%s\n' "$*"; }
# 75 means: not now, try again later. The sender knows it.
later() { say "LATER: $*"; exit 75; }
die() { say "ERROR: $*" >&2; exit 1; }

free_mb() { awk '/^MemAvailable:/ { print int($2 / 1024) }' "$MEMINFO"; }
copies() { find "$STORE" -mindepth 1 -maxdepth 1 -type f -name '20*Z.tar' | sort; }

receive() {
  local request sha size left partial newest used name
  mkdir -p "$STORE"
  renice -n 19 $$ >/dev/null 2>&1 || true
  ionice -c 3 -p $$ 2>/dev/null || true
  echo 1000 > /proc/self/oom_score_adj 2>/dev/null || true

  IFS= read -r -n 200 request || die "no request"
  if [ "$request" = check ]; then
    say "OK: $(free_mb) MB of memory free, $(copies | wc -l) copies kept"
    return 0
  fi
  [[ "$request" =~ ^copy\ ([0-9a-f]{64})\ ([1-9][0-9]{0,11})$ ]] || die "unknown request"
  sha="${BASH_REMATCH[1]}" size="${BASH_REMATCH[2]}"

  exec 9> "$STORE/.lock"
  flock -n 9 || later "another copy is arriving"
  rm -f "$STORE"/.partial-*
  newest="$(copies | tail -n 1)"
  if [ -n "$newest" ] && [ -n "$(find "$newest" -mmin "-$((HOURS_BETWEEN * 60))")" ]; then
    die "there is a copy from the last $HOURS_BETWEEN hours already"
  fi
  used="$(du -sm "$STORE" | cut -f1)"
  [ "$((used + size / 1048576 + 1))" -le "$MOST_MB" ] || die "the copies would take more than $MOST_MB MB"
  [ "$(free_mb)" -ge "$FREE_MEMORY_MB" ] || later "this server needs its memory"
  say READY

  name="$(date -u +%Y%m%dT%H%M%SZ).tar"
  partial="$STORE/.partial-$name"
  # shellcheck disable=SC2064
  trap "rm -f '$partial'" EXIT
  : > "$partial"
  left="$size"
  while [ "$left" -gt 0 ]; do
    [ "$(free_mb)" -ge "$FREE_MEMORY_MB" ] || later "this server needs its memory"
    head -c "$((left < CHUNK_MB * 1048576 ? left : CHUNK_MB * 1048576))" >> "$partial"
    [ "$(stat -c %s "$partial")" -gt "$((size - left))" ] || die "the copy ended too early"
    left="$((size - $(stat -c %s "$partial")))"
    sleep 0.5
  done
  [ "$(sha256sum < "$partial" | cut -d' ' -f1)" = "$sha" ] || die "the copy was damaged on the way"
  chmod 0400 "$partial"
  mv "$partial" "$STORE/$name"
  copies | head -n "-$KEEP_AT_LEAST" | while IFS= read -r old; do
    find "$old" -mtime "+$KEEP_DAYS" -delete
  done
  say "STORED $sha"
}

setup() {
  local key="${1:-}" from="${2:-}" uid
  [ "$(id -u)" -eq 0 ] || die "run this as root"
  [[ "$key" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ && "$from" =~ ^[0-9a-fA-F.:]+$ ]] \
    || die "usage: receiver.sh setup '<ssh key>' <address of the sender>"
  if ! id "$ACCOUNT" >/dev/null 2>&1; then
    useradd --system --home-dir "$HOME_DIR" --shell /bin/sh "$ACCOUNT" # no password: the key is the only way in
  fi
  # Everything belongs to root but the folder of the copies.
  install -d -m 0755 -o root -g root "$HOME_DIR" "$HOME_DIR/.ssh" "$(dirname "$PROGRAM")"
  install -d -m 0700 -o "$ACCOUNT" -g "$ACCOUNT" "$HOME_DIR/copies"
  install -m 0755 -o root -g root "$0" "$PROGRAM"
  printf 'restrict,from="%s",command="%s receive" %s\n' "$from" "$PROGRAM" "$key" > "$HOME_DIR/.ssh/authorized_keys"
  chmod 0644 "$HOME_DIR/.ssh/authorized_keys"

  uid="$(id -u "$ACCOUNT")"
  install -d -m 0755 "/etc/systemd/system/user-$uid.slice.d"
  cat > "/etc/systemd/system/user-$uid.slice.d/aadhi-copies.conf" <<'CONF'
[Slice]
CPUQuota=50%
CPUWeight=1
IOWeight=1
MemoryHigh=384M
MemoryMax=512M
MemorySwapMax=0
TasksMax=30
CONF
  chmod 0644 "/etc/systemd/system/user-$uid.slice.d/aadhi-copies.conf"
  [ ! -d /run/systemd/system ] || systemctl daemon-reload

  # Said and not repaired: the SSH settings of this server are its owner's.
  [ -d /run/sshd ] || install -d -m 0755 /run/sshd
  if sshd -T -C "user=$ACCOUNT,host=x,addr=$from" 2>/dev/null | grep -qE '^(allowusers|allowgroups) '; then
    say "NOTE: this server lets only named accounts in. If the next step fails, that is why."
  fi
  say "Ready. Nothing was restarted. Go back to the other server and paste this code there:"
  ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | cut -d' ' -f2
}

remove() {
  [ "$(id -u)" -eq 0 ] || die "run this as root"
  id "$ACCOUNT" >/dev/null 2>&1 || die "it is not set up here"
  local uid
  uid="$(id -u "$ACCOUNT")"
  rm -rf "$HOME_DIR/.ssh" "/etc/systemd/system/user-$uid.slice.d/aadhi-copies.conf" "$(dirname "$PROGRAM")"
  rmdir "/etc/systemd/system/user-$uid.slice.d" 2>/dev/null || true
  [ ! -d /run/systemd/system ] || systemctl daemon-reload
  chown -R root:root "$HOME_DIR"
  userdel "$ACCOUNT"
  say "Removed. The copies are still in $HOME_DIR/copies; delete that folder if you do not need them."
}

command="${1:-}"
[ $# -eq 0 ] || shift
case "$command" in
  receive) receive ;;
  setup) setup "$@" ;;
  remove) remove ;;
  *) die "usage: receiver.sh setup '<ssh key>' <address of the sender>   |   remove" ;;
esac
