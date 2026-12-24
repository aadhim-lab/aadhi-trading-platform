#!/usr/bin/env bash
# Move the whole platform to another server: every account, order, record, key and setting.
#
# On the NEW server, prepared with bootstrap.sh and still empty, as root:
#
#   platform/server/move.sh from <address of the old server>[:<ssh port>]
#
# It prints one line to paste on the OLD server, and then does the rest: it fetches the
# images, stops the old platform, brings its data over, compares the rows of every table,
# and starts the same release here. If anything goes wrong before that release runs, this
# server is emptied again and the old one carries on. Afterwards two DNS records change.
#
# On the old server, as root:
#
#   platform/server/move.sh allow '<ssh key>' <age key>   the line that "from" prints
#   platform/server/move.sh stay                          change of mind: carry on here
#
# Nothing depends on a provider, and no server keeps a key to the other. For the move alone
# the new server may ask the old one for its data, for 24 hours, with a key that can do
# nothing else; what it gets is encrypted for a key that was made for this move. The old
# server keeps its data and stays stopped, so that two copies never run side by side.
# docs/runbooks/move-to-another-server.md
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=platform/server/lib.sh
. "$HERE/lib.sh"
# shellcheck source=platform/backup/lib.sh
. "$HERE/../backup/lib.sh"
umask 077

SELF=/opt/aadhi/repo/platform/server/move.sh
MOVE="$AADHI_STATE/move"            # exists only during a move
AWAY="$AADHI_STATE/moved-away"      # this server handed its data over: nothing starts here
COMING="$AADHI_STATE/moving-in"     # this server is receiving: no release starts by itself
OPERATOR_KEYS=/home/aadhi/.ssh/authorized_keys
SUDO_RULE=/etc/sudoers.d/aadhi-move
PGDATA=/var/lib/postgresql/data
CERTIFICATES=aadhi-quant_edge-data

usage() { die "usage: move.sh from <address>[:<port>]   |   allow '<ssh key>' <age key>   |   stay"; }

containers() { docker ps "$@" --filter label=com.docker.compose.project=aadhi-quant; }
service_container() { containers -aq --filter "label=com.docker.compose.service=$1" | head -n 1; }
database_image() {
  grep -oE 'timescale/timescaledb:[A-Za-z0-9._-]+' "$AADHI_REPO/platform/compose/docker-compose.server.yml" | head -n 1
}
timers() { # timers <start|stop>
  local unit
  for unit in /etc/systemd/system/aadhi-*.timer; do
    [ -e "$unit" ] || continue
    case "$1" in
      start) systemctl enable --now "$(basename "$unit")" ;;
      stop) systemctl disable --now "$(basename "$unit")" ;;
    esac >/dev/null 2>&1
  done
}

# -- the old server ---------------------------------------------------------------------

forget_the_key() {
  rm -f "$SUDO_RULE"
  # As the operator, not as root: the file is theirs, and may point anywhere.
  runuser -u aadhi -- sed -i '/ aadhi-move$/d' "$OPERATOR_KEYS" || true
  rm -rf "$MOVE"
}

allow() {
  local ssh_key="${1:-}" age_key="${2:-}" until
  [[ "$ssh_key" =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ && "$age_key" =~ ^age1[a-z0-9]+$ ]] || usage
  need_root
  [ -s "$AADHI_STATE/releases.log" ] || die "the platform does not run on this server"
  [ -f "$OPERATOR_KEYS" ] || die "$OPERATOR_KEYS is missing: the operator cannot sign in over SSH"
  forget_the_key
  install -d -m 0700 "$MOVE"
  printf '%s\n' "$age_key" > "$MOVE/reader"
  # This one command and nothing else, and not longer than a day.
  until="$(date -u -d '+24 hours' +%Y%m%d%H%MZ)"
  printf 'aadhi ALL=(root) NOPASSWD: %s hand-over\n' "$SELF" > "$SUDO_RULE.new"
  chmod 0440 "$SUDO_RULE.new"
  visudo -cf "$SUDO_RULE.new" >/dev/null
  mv "$SUDO_RULE.new" "$SUDO_RULE"
  printf 'restrict,expiry-time="%s",command="sudo -n %s hand-over" %s aadhi-move\n' "$until" "$SELF" "$ssh_key" \
    | runuser -u aadhi -- tee -a "$OPERATOR_KEYS" >/dev/null
  say "Ready. The platform still runs here. Go back to the new server and paste this code there:"
  ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub | cut -d' ' -f2
}

freeze() {
  date -u +%Y-%m-%dT%H:%M:%SZ > "$AWAY"
  timers stop
  exec 9> "$AADHI_STATE/deploy.lock"
  flock -w 900 9 || die "a deployment does not finish"
  if [ -d "$BACKUP_DIR" ]; then
    exec 8> "$BACKUP_DIR/.lock"
    flock -w 900 8 || die "a backup does not finish"
  fi
  # Everything but the database, so nothing is written any more.
  containers --format '{{.ID}} {{.Label "com.docker.compose.service"}}' \
    | awk '$2 != "postgres" { print $1 }' | xargs -r docker stop -t 60 >/dev/null
  say "The platform is stopped here. The database still answers, for the copy."
}

# One request on each connection, on standard input. The answer goes to standard output,
# encrypted unless it is harmless; what is said goes to the error output.
hand_over() {
  local request reader
  need_root
  exec 3>&1 1>&2
  IFS= read -r request
  [ -s "$MOVE/reader" ] || die "this server was not told to hand anything over (move.sh allow)"
  reader="$(cat "$MOVE/reader")"
  seal() { age --encrypt -r "$reader" >&3; }
  case "$request" in
    release) tail -n 1 "$AADHI_STATE/releases.log" | cut -d' ' -f2 >&3 ;;
    settings) tar --numeric-owner -C "$AADHI_ETC" -cf - . | seal ;;
    freeze) freeze ;;
    certificates | rows | database)
      [ -e "$AWAY" ] || die "the platform still runs here"
      case "$request" in
        certificates)
          docker run --rm --network none -v "$CERTIFICATES:/from:ro" --entrypoint tar "$(database_image)" \
            --numeric-owner -C /from -cf - . | seal
          ;;
        rows) row_counts | seal ;;
        database)
          docker exec -u postgres "$(postgres_container)" \
            pg_basebackup -U aadhi_admin -D - --format=tar --wal-method=fetch --checkpoint=fast | gzip -1 | seal
          ;;
      esac
      ;;
    finished)
      containers -q | xargs -r docker stop -t 60 >/dev/null
      forget_the_key
      say "The platform runs on the new server now. Everything here is kept, and stopped."
      ;;
    carry-on) carry_on ;;
    *) die "unknown request" ;;
  esac
}

healthy() { # healthy <service>...
  local service id
  for service in "$@"; do
    id="$(service_container "$service")"
    [ -n "$id" ] || die "there is no container of $service on this server"
    docker start "$id" >/dev/null
    for _ in $(seq 1 90); do
      [ "$(docker inspect -f '{{.State.Health.Status}}' "$id")" != healthy ] || continue 2
      sleep 2
    done
    die "$service did not become healthy"
  done
}

carry_on() {
  need_root
  if [ -e "$AWAY" ]; then
    healthy postgres redis redpanda control
    containers -aq | xargs -r docker start >/dev/null
    rm -f "$AWAY"
    timers start
  fi
  forget_the_key
  say "The platform runs on this server."
}

# -- the new server ---------------------------------------------------------------------

ask() { # ask <request>: the answer of the old server, as it comes
  printf '%s\n' "$1" | ssh -T -i "$MOVE/ssh" -p "$PORT" -o IdentitiesOnly=yes -o BatchMode=yes \
    -o UserKnownHostsFile="$MOVE/known_hosts" -o StrictHostKeyChecking=yes -o ConnectTimeout=20 \
    -o ServerAliveInterval=15 -o ServerAliveCountMax=8 "aadhi@$OLD"
}
opened() { ask "$1" | age --decrypt -i "$MOVE/age"; }

MET=0 # the old server answered, and gave us its permission
VOLUME=""
# shellcheck disable=SC2317  # the trap in receive calls it
give_up() {
  local status=$?
  trap - EXIT
  if [ "$status" -ne 0 ]; then
    say "THE MOVE DID NOT WORK. Emptying this server again."
    containers -aq | xargs -r docker rm -f >/dev/null || true
    [ -z "$VOLUME" ] || docker volume rm -f "$VOLUME" "$CERTIFICATES" >/dev/null || true
    rm -f "$AADHI_STATE/release-started" "$AADHI_STATE/releases.log"
    if [ -d "$MOVE/before" ]; then
      find "$AADHI_ETC" -mindepth 1 -delete
      cp -a "$MOVE/before/." "$AADHI_ETC/"
    fi
    if [ "$MET" = 1 ]; then
      if ask carry-on; then
        say "The old server carries on as before. Nothing was lost."
      else
        say "THE OLD SERVER COULD NOT BE REACHED AND MAY BE STOPPED. Run there:  $SELF stay"
      fi
    fi
  fi
  rm -rf "$MOVE" "$COMING"
  exit "$status"
}

receive() {
  local code commit image database container ready
  [ -n "${1:-}" ] || usage
  OLD="${1%%:*}" PORT=22
  [ "$1" = "$OLD" ] || PORT="${1##*:}"
  [[ "$OLD" =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ && "$PORT" =~ ^[0-9]+$ ]] || usage
  need_root
  [ -f "$AADHI_STATE/bootstrapped" ] || die "this server was not prepared with bootstrap.sh"
  if [ -e "$AADHI_STATE/releases.log" ] || [ -n "$(containers -aq)" ]; then
    die "the platform already runs on this server, or did. A move needs an empty one. Nothing was changed."
  fi
  exec 6> "$AADHI_STATE/move.lock"
  flock -n 6 || die "another move is running"
  trap give_up EXIT
  : > "$COMING"
  rm -rf "$MOVE"
  install -d -m 0700 "$MOVE"
  ssh-keygen -q -t ed25519 -N '' -C '' -f "$MOVE/ssh"
  age-keygen -o "$MOVE/age" 2>/dev/null

  printf '\nPaste this one line on the OLD server, as root:\n\n%s allow %s %s\n\n' "$SELF" \
    "'$(cut -d' ' -f1,2 "$MOVE/ssh.pub")'" "$(age-keygen -y "$MOVE/age")"
  printf 'Then paste here the code it shows (SHA256:...) and press Enter: '
  IFS= read -r code
  ssh-keyscan -T 20 -t ed25519 -p "$PORT" "$OLD" > "$MOVE/known_hosts" 2>/dev/null \
    || die "$OLD does not answer on port $PORT"
  [ "$(ssh-keygen -lf "$MOVE/known_hosts" | cut -d' ' -f2)" = "${code//[[:space:]]/}" ] \
    || die "that is not the code of the server that answers at $OLD"

  commit="$(ask release)"
  MET=1
  [[ "$commit" =~ ^[0-9a-f]{40}$ ]] || die "the old server did not say which release it runs"
  say "The old server runs $commit. Fetching it. The platform stays online meanwhile."
  git -C "$AADHI_REPO" fetch --quiet origin main
  git -C "$AADHI_REPO" checkout --quiet --detach "$commit"
  install -d -m 0750 "$MOVE/etc"
  opened settings | tar --numeric-owner -xpf - -C "$MOVE/etc"
  VOLUME="aadhi-quant_pgdata_$(date -u +%Y%m%dT%H%M%SZ)"
  sed -i '/^AADHI_PGDATA_VOLUME=/d' "$MOVE/etc/server.env"
  printf 'AADHI_PGDATA_VOLUME=%s\n' "$VOLUME" >> "$MOVE/etc/server.env"
  cp -a "$AADHI_ETC" "$MOVE/before"
  find "$AADHI_ETC" -mindepth 1 -delete
  cp -a "$MOVE/etc/." "$AADHI_ETC/"
  load_server_env
  AADHI_DOMAIN="$(brand_domain)"
  export AADHI_DOMAIN AADHI_RELEASE="$commit"
  compose pull --quiet
  image="$(database_image)"

  say "STOPPING THE PLATFORM on the old server. It is offline from here on."
  ask freeze
  docker volume create --label com.docker.compose.project=aadhi-quant \
    --label com.docker.compose.volume=edge-data "$CERTIFICATES" >/dev/null
  opened certificates | docker run --rm -i --network none -v "$CERTIFICATES:/to" --entrypoint tar "$image" \
    --numeric-owner -C /to -xpf -
  say "Bringing the database over"
  docker volume create --label com.docker.compose.project=aadhi-quant \
    --label com.docker.compose.volume=pgdata "$VOLUME" >/dev/null
  opened rows > "$MOVE/rows"
  opened database | docker run --rm -i --network none -v "$VOLUME:$PGDATA" --entrypoint sh "$image" -c \
    "gzip -d | tar -x -C $PGDATA -f - && chown -R postgres:postgres $PGDATA && chmod 0700 $PGDATA"

  say "Comparing every table with the old server"
  container="aadhi-move-check"
  docker run -d --name "$container" --label com.docker.compose.project=aadhi-quant --network none \
    -v "$VOLUME:$PGDATA" "$image" postgres -c listen_addresses= -c archive_mode=off >/dev/null
  ready=0
  for _ in $(seq 1 300); do
    if docker exec "$container" pg_isready -q -U aadhi_admin -d aadhi_quant; then ready=1; break; fi
    sleep 1
  done
  [ "$ready" = 1 ] || { docker logs --tail 30 "$container"; die "the database does not start here"; }
  database="$(printf '%s' "$ROW_COUNT_SQL" \
    | docker exec -i -u postgres "$container" psql -X -A -t -q -v ON_ERROR_STOP=1 -U aadhi_admin -d aadhi_quant)"
  [ -s "$MOVE/rows" ] || die "the old server did not list its tables"
  [ "$database" = "$(cat "$MOVE/rows")" ] || die "a table is not the same as on the old server"
  docker stop -t 60 "$container" >/dev/null
  docker rm "$container" >/dev/null
  say "$(wc -l < "$MOVE/rows") tables are the same."

  "$AADHI_REPO/platform/server/deploy.sh" "$commit" --rollback # no backup and no migrations: nothing changes

  # From here on this server is the platform.
  ask finished || say "WARNING: the old server did not confirm. It is stopped; do not start it."
  trap - EXIT
  rm -rf "$MOVE" "$COMING"
  timers start
  "$AADHI_REPO/platform/backup/backup.sh" || say "WARNING: the first backup here failed. Run backup.sh."
  say "MOVED. Now point the DNS records of $AADHI_DOMAIN and api.$AADHI_DOMAIN at this server."
  say "To go back before you do: run  $SELF stay  on the old server, and stop this one."
}

command="${1:-}"
[ $# -eq 0 ] || shift
case "$command" in
  from) receive "$@" ;;
  allow) allow "$@" ;;
  hand-over) hand_over ;;
  stay) carry_on ;;
  *) usage ;;
esac
exit 0
